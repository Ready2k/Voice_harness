"""Deterministic background-noise mixing over PCM16 mono 24 kHz bytes.

SNR is active-speech power (silent padding and pauses ignored) over the mean power of the whole bed. The gain therefore
does not depend on where in the bed a turn starts, so the bed can keep playing between turns at the same level. A short
stretch of an uneven bed (music, children) can be louder or quieter than the labelled ratio.

``mix`` is the one-clip form. For a continuous call, fix one gain and one scale and use them for turns and gaps alike::

    gain = bed_gain(active_power(reference_speech), bed, snr_db)
    scale = headroom_scale(all_caller_clips, bed, gain)
    turn = mix_at_gain(clip, bed, gain, position, scale=scale)
    gap = bed_segment(bed, position + len(clip) // 2, n_samples, gain * scale)

Positions, offsets and lengths are in samples, not bytes. The bed loops end to start with no cross-fade.
"""

from __future__ import annotations

import argparse
import math
import wave

import numpy as np

from voice_harness.audio_activity import RMS_THRESHOLD_PCM16

SAMPLE_RATE = 24_000
WINDOW_SAMPLES = SAMPLE_RATE // 50  # 20 ms
ACTIVE_RANGE_DB = 30  # windows this far below the loudest one are pauses, even if above the absolute threshold
FULL_SCALE = 32767


def _samples(pcm: bytes, name: str) -> np.ndarray:
    if not isinstance(pcm, (bytes, bytearray, memoryview)):
        raise ValueError(f"{name} must be PCM16 bytes")
    if not len(pcm) or len(pcm) % 2:
        raise ValueError(f"{name} must be a non-empty whole number of PCM16 samples")
    return np.frombuffer(pcm, dtype="<i2").astype(np.int64)


def _count(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer number of samples")
    return int(value)


def _factor(value: float, name: str) -> float:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and not negative")
    return float(value)


def _pcm(values: np.ndarray) -> bytes:
    rounded = np.rint(values)
    if rounded.size and np.abs(rounded).max() > FULL_SCALE:
        raise ValueError("audio would clip at this gain and scale; use headroom_scale")
    return rounded.astype("<i2").tobytes()


def _loop(bed: np.ndarray, position: int, length: int) -> np.ndarray:
    return bed[(position % bed.size + np.arange(length)) % bed.size]


def active_power(pcm: bytes) -> float:
    """Mean-square level of the 20 ms windows that hold speech."""
    samples = _samples(pcm, "speech")
    starts = np.arange(0, samples.size, WINDOW_SAMPLES)
    energy = np.add.reduceat(samples * samples, starts)
    counts = np.diff(np.append(starts, samples.size))
    power = energy / counts
    active = (power > RMS_THRESHOLD_PCM16**2) & (power >= power.max() * 10 ** (-ACTIVE_RANGE_DB / 10))
    if not active.any():
        raise ValueError("speech has no active audio")
    return float(energy[active].sum() / counts[active].sum())


def bed_gain(speech_power: float, bed: bytes, snr_db: float) -> float:
    """Linear gain that puts the whole bed ``snr_db`` below ``speech_power`` (from ``active_power``)."""
    if not math.isfinite(snr_db):
        raise ValueError("snr_db must be finite")
    if not math.isfinite(speech_power) or speech_power <= 0:
        raise ValueError("speech_power must be positive")
    noise = _samples(bed, "bed")
    energy = int(np.dot(noise, noise))
    if not energy:
        raise ValueError("bed is silent")
    return math.sqrt(speech_power / (energy / noise.size) / 10 ** (snr_db / 10))


def headroom_scale(speeches, bed: bytes, gain: float) -> float:
    """One scale (at most 1) under which no clip can clip at any bed position, nor can the bed alone."""
    speech_peak = max((int(np.abs(_samples(s, "speech")).max()) for s in speeches), default=0)
    peak = speech_peak + _factor(gain, "gain") * int(np.abs(_samples(bed, "bed")).max())
    return min(1.0, FULL_SCALE / peak) if peak else 1.0


def exact_headroom_scale(clips, bed: bytes, gain: float, positions) -> float:
    """As ``headroom_scale`` when each clip's bed position is already fixed: the largest scale (at most 1) under which
    these mixes and the bed alone do not clip, so speech is lowered no further than the call's own peaks need."""
    noise = _samples(bed, "bed")
    peak = _factor(gain, "gain") * int(np.abs(noise).max())
    for clip, position in zip(clips, positions, strict=True):
        voice = _samples(clip, "speech")
        mixed = voice + _loop(noise, _count(position, "position"), voice.size) * gain
        peak = max(peak, float(np.abs(mixed).max()))
    return min(1.0, FULL_SCALE / peak) if peak else 1.0


def bed_segment(bed: bytes, position: int, length: int, gain: float = 1.0) -> bytes:
    """``length`` samples of the looping bed starting at stream ``position``, times ``gain``."""
    noise = _samples(bed, "bed")
    return _pcm(_loop(noise, _count(position, "position"), _count(length, "length")) * _factor(gain, "gain"))


def mix_at_gain(speech: bytes, bed: bytes, gain: float, offset_samples: int = 0, *, scale: float | None = None) -> bytes:
    """``(speech + gain * bed from offset) * scale``, the same length as ``speech``.

    With ``scale=None`` the whole mix is turned down just enough not to clip, which keeps its SNR. A given ``scale``
    that would clip is rejected.
    """
    voice = _samples(speech, "speech")
    noise = _loop(_samples(bed, "bed"), _count(offset_samples, "offset_samples"), voice.size)
    mixed = voice + noise * _factor(gain, "gain")
    if scale is None:
        peak = float(np.abs(mixed).max())
        scale = FULL_SCALE / peak if peak > FULL_SCALE else 1.0
    return _pcm(mixed * _factor(scale, "scale"))


def mix(speech: bytes, bed: bytes, snr_db: float, offset_samples: int = 0) -> bytes:
    """``speech`` over the looping bed at ``snr_db``, with the gain taken from this clip alone."""
    return mix_at_gain(speech, bed, bed_gain(active_power(speech), bed, snr_db), offset_samples)


def _read_wav(path: str) -> bytes:
    with wave.open(path, "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError(f"{path}: expected PCM16 mono {SAMPLE_RATE} Hz")
        return source.readframes(source.getnframes())


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m voice_harness.noise_mix", description="Mix a noise bed under speech.")
    parser.add_argument("speech")
    parser.add_argument("bed")
    parser.add_argument("--snr", type=float, required=True, help="dB against active speech")
    parser.add_argument("--offset", type=int, default=0, help="bed start position in samples")
    parser.add_argument("-o", "--out", required=True)
    args = parser.parse_args(argv)
    try:
        mixed = mix(_read_wav(args.speech), _read_wav(args.bed), args.snr, args.offset)
        with open(args.out, "wb") as handle, wave.open(handle, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            out.writeframes(mixed)
    except (OSError, EOFError, ValueError, wave.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
