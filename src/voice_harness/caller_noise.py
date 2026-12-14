"""Background-scene line profiles for the fixed caller: ``<scene>_<mild|loud>`` over a committed noise bed.

The level is fixed once per call: one gain (bed against the active speech of all the call's caller clips) and one
headroom scale. Caller turns sit at fixed bed positions (the call's clips laid end to end from a per-scenario offset),
so every provider receives the same bytes for a turn however long its replies were.

Between turns the bed is streamed at real time only to providers that end the turn themselves. An explicit-commit
(push-to-talk) provider is sent nothing between turns: audio outside a committed turn is never heard (OpenAI, xAI and
PolyAI would prepend it to the next commit, Gemini would reopen an activity), so there the noise is inside each turn only.
Where the bed does run on, it jumps back to the next turn's position with a 20 ms cross-fade just before that turn.

See ``noise_mix`` for the levels. A missing or altered bed raises ``NoiseBedError``: there is no clean fallback.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import time
import wave
from functools import lru_cache
from pathlib import Path

import numpy as np

from .audio_activity import RMS_THRESHOLD_PCM16, rms
from .noise_mix import SAMPLE_RATE, active_power, bed_gain, bed_segment, exact_headroom_scale, mix_at_gain

BEDS_DIR = Path(__file__).resolve().parents[2] / "assets" / "caller" / "noise"
SCENES = ("driving", "shopping_centre", "music", "children")
LEVELS = {"mild": 15, "loud": 5}  # dB SNR against active speech
NOISE_PROFILES = {f"{scene}_{level}": (scene, snr) for scene in SCENES for level, snr in LEVELS.items()}
FRAME = SAMPLE_RATE // 50  # 20 ms, in samples
STOP_TIMEOUT_S = 2.0  # a transport that will not take a frame must not hang the call
# The manifest names each bed's hash, so it is pinned here: replacing a bed means changing this line too.
MANIFEST_SHA256 = "bbc49f1f7c013d2694004d3a70a265cb12e8fba2f384122e5c23e6fbac848667"


class NoiseBedError(ValueError):
    """Stable code only, so it can be stored as a run failure."""


@lru_cache(maxsize=16)
def _decode(data: bytes) -> bytes:
    with wave.open(io.BytesIO(data), "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, SAMPLE_RATE):
            raise NoiseBedError("NOISE_BED_FORMAT")
        return source.readframes(source.getnframes())


def load_bed(scene: str, directory: Path | None = None) -> tuple[bytes, str]:
    """(PCM, file sha256) of a scene's bed, checked against ``manifest.json`` on every call."""
    directory = Path(directory or BEDS_DIR)
    try:
        listing = (directory / "manifest.json").read_bytes()
        manifest = json.loads(listing)
        entry = next(b for b in manifest["beds"] if b["scene"] == scene)
        data = (directory / f"{scene}.wav").read_bytes()
        expected = entry["sha256"]
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
        raise NoiseBedError("NOISE_BED_MISSING") from exc
    if hashlib.sha256(listing).hexdigest() != MANIFEST_SHA256:
        raise NoiseBedError("NOISE_BED_MANIFEST_MISMATCH")
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected:
        raise NoiseBedError("NOISE_BED_HASH_MISMATCH")
    return _decode(data), digest


def _onset(clip: bytes) -> int:
    """Byte offset of the first audible 20 ms of a clip (0 if none is)."""
    step = FRAME * 2
    return next((i for i in range(0, len(clip), step) if rms(clip[i : i + step]) > RMS_THRESHOLD_PCM16), 0)


class CallNoise:
    """One call's noise: fixed level, deterministic turn positions and (optionally) the stream between turns."""

    def __init__(self, profile: str, clips: list[bytes], *, scenario_id: str, seed: int, speech: list[bytes] | None = None,
                 directory: Path | None = None):
        """``clips``: what will be mixed, one per turn. ``speech``: the clean takes the SNR is measured against."""
        self.profile = profile
        self.scene, self.snr_db = NOISE_PROFILES[profile]
        self.bed, self.bed_sha256 = load_bed(self.scene, directory)
        length = len(self.bed) // 2
        self.gain = bed_gain(active_power(b"".join(speech or clips)), self.bed, self.snr_db)
        self.offset = int.from_bytes(hashlib.sha256(f"{scenario_id}:{seed}".encode()).digest()[:4], "big") % length
        self.positions = [self.offset + sum(len(c) // 2 for c in clips[:i]) for i in range(len(clips))]
        self.scale = exact_headroom_scale(clips, self.bed, self.gain, self.positions)
        self._clips = clips
        self.onsets = [_onset(clip) for clip in speech or clips]  # byte offset where each turn's speech starts
        self._level = bed_segment(self.bed, 0, length, self.gain * self.scale)  # the whole bed at call level, once
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.position, self.gap_samples, self.failure = self.offset, 0, None

    def binding(self, *, continuous: bool) -> dict:
        return {"profile": self.profile, "scene": self.scene, "bed_sha256": self.bed_sha256, "snr_db": self.snr_db,
                "gain": self.gain, "scale": self.scale, "offset_samples": self.offset,
                "speech_attenuation_db": -20 * math.log10(self.scale) + 0.0,
                "continuity": "continuous" if continuous else "within_caller_turns"}

    def turn(self, index: int, clip: bytes) -> bytes:
        return mix_at_gain(clip, self.bed, self.gain, self.positions[index], scale=self.scale)

    def repeat(self, index: int, clip: bytes) -> bytes:
        """The same line again over a later stretch of the bed; turn ``index`` is at that position from now on."""
        self.positions[index] += sum(len(c) // 2 for c in self._clips)
        try:
            return self.turn(index, clip)
        except ValueError:  # this stretch is louder than the level allowed for: turn the whole mix down instead
            return mix_at_gain(clip, self.bed, self.gain, self.positions[index])

    def segment(self, position: int, length: int) -> bytes:
        """``length`` samples of the looping bed from ``position`` at this call's level."""
        start = position % (len(self._level) // 2)
        data = self._level[start * 2 : (start + length) * 2]
        while len(data) < length * 2:
            data += self._level[: length * 2 - len(data)]
        return data

    # ------------------------------------------------------------------ between turns
    def start(self, send, position: int, due: float) -> None:
        """Stream the bed from ``position`` in 20 ms frames at real time, the first at monotonic ``due`` seconds."""
        self.position, self._stop = position, asyncio.Event()
        self._task = asyncio.create_task(self._feed(send, due, self._stop))

    async def _feed(self, send, due, stop):
        try:
            while True:
                if (delay := due - time.monotonic()) > 0:
                    await asyncio.sleep(delay)
                elif delay < -0.1:  # a stall: restart the schedule rather than send the missed time as a burst
                    due = time.monotonic()
                if stop.is_set():
                    return
                await send(self.segment(self.position, FRAME))
                self.position += FRAME
                self.gap_samples += FRAME
                due += FRAME / SAMPLE_RATE
                await asyncio.sleep(0)
        except Exception as error:  # noqa: BLE001  # a closed session ends the feed; the failure is recorded, not hidden
            self.failure = type(error).__name__

    async def stop(self, send=None, next_position: int | None = None) -> str | None:
        """End the stream on a frame boundary; with ``next_position``, send one cross-fade frame that lands on it.
        Returns why the stream failed since the last call (None: it did not), and forgets it."""
        task, self._task = self._task, None
        if task is not None:
            self._stop.set()
            done, _ = await asyncio.wait({task}, timeout=STOP_TIMEOUT_S)
            if not done:
                task.cancel()
                self.failure = "FEED_STOP_TIMEOUT"
            elif send is not None and next_position not in (None, self.position) and not self.failure:
                await self._cross_fade(send, next_position)
        failure, self.failure = self.failure, None
        return failure

    async def _cross_fade(self, send, next_position):
        ramp = np.arange(1, FRAME + 1) / FRAME
        old = np.frombuffer(self.segment(self.position, FRAME), dtype="<i2")
        new = np.frombuffer(self.segment(next_position - FRAME, FRAME), dtype="<i2")
        try:
            await asyncio.wait_for(send(np.rint(old * (1 - ramp) + new * ramp).astype("<i2").tobytes()), STOP_TIMEOUT_S)
            self.gap_samples += FRAME
            await asyncio.sleep(FRAME / SAMPLE_RATE)
        except Exception as error:  # noqa: BLE001
            self.failure = type(error).__name__
