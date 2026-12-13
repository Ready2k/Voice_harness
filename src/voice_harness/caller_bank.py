"""The committed clip bank: scripted caller lines as synthetic speech, one file per voice and exact text.

``assets/caller/clips/<voice>/<sha256 of the text>.wav`` (PCM16 mono 24 kHz), with ``manifest.json`` naming each file's
hash. It needs no key, network or macOS tool, and every run hears the same bytes. A clip that is missing or does not match
its recorded hash raises ``ClipBankError``; nothing is ever substituted."""

from __future__ import annotations

import hashlib
import io
import json
import wave
from functools import lru_cache
from pathlib import Path

CLIPS_DIR = Path(__file__).resolve().parents[2] / "assets" / "caller" / "clips"
# The id is a label only; a speaker's first language and gender, as the source corpus records them, are in ATTRIBUTION.md.
VOICES = ("romanian", "french", "french_2", "eastern_european", "scottish_1", "scottish_2", "irish_1", "irish_2",
          "yorkshire_1", "yorkshire_2", "london_1", "london_2")
PROFILES = {f"bank_{voice}": voice for voice in VOICES}
RATE = 24000
# The manifest names every clip's hash, so it is pinned here: republishing the bank means changing this line too.
MANIFEST_SHA256 = "a6f056ff542bd71c7d62b0d9b12f34aadfaa3d1b783d93d130b9ca01d42c7656"


class ClipBankError(ValueError):
    pass


@lru_cache(maxsize=4)
def _parse(listing: bytes):
    manifest = json.loads(listing)
    hashes = {(c["voice"], c["text_sha256"]): c["sha256"] for c in manifest["clips"]}
    return manifest, hashes, {c["voice"]: c.get("licence") for c in manifest["clips"]}


def _manifest(directory=None):
    try:
        listing = (Path(directory or CLIPS_DIR) / "manifest.json").read_bytes()
        if hashlib.sha256(listing).hexdigest() != MANIFEST_SHA256:
            raise ClipBankError("CALLER_CLIP_MANIFEST_MISMATCH")
        return _parse(listing)
    except ClipBankError:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise ClipBankError("CALLER_CLIP_BANK_MISSING") from None


def load(voice: str, text: str, directory=None) -> tuple[bytes, str]:
    """(PCM16 mono 24 kHz, file sha256) of one voice saying exactly ``text``."""
    directory = Path(directory or CLIPS_DIR)
    _, hashes, _ = _manifest(directory)
    key = hashlib.sha256(text.encode()).hexdigest()
    expected = hashes.get((voice, key))
    if voice not in VOICES or expected is None:
        raise ClipBankError("CALLER_CLIP_MISSING")
    try:
        data = (directory / voice / f"{key}.wav").read_bytes()
    except OSError:
        raise ClipBankError("CALLER_CLIP_MISSING") from None
    if hashlib.sha256(data).hexdigest() != expected:
        raise ClipBankError("CALLER_CLIP_HASH_MISMATCH")
    try:
        with wave.open(io.BytesIO(data)) as clip:
            if (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) != (RATE, 1, 2):
                raise ClipBankError("CALLER_CLIP_FORMAT")
            return clip.readframes(clip.getnframes()), expected
    except (wave.Error, EOFError):
        raise ClipBankError("CALLER_CLIP_FORMAT") from None


def records(voice: str, texts, directory=None) -> list[dict]:
    """Check every line a run will speak, before anything is opened; what the run binding records about them."""
    return [{"text_sha256": hashlib.sha256(t.encode()).hexdigest(), "sha256": load(voice, t, directory)[1]} for t in texts]


def available(voice: str, directory=None) -> bool:
    _, hashes, _ = _manifest(directory)
    return any(v == voice for v, _ in hashes)


def describe(voice: str, directory=None) -> dict:
    manifest, _, licences = _manifest(directory)
    model = manifest.get("model") or {}
    return {"backend": "bank", "model_id": model.get("name"), "model_revision": model.get("revision"), "voice": voice,
            "sample_rate": RATE, "profile": f"bank_{voice}", "synthetic": True,
            "disclosure": manifest.get("synthetic_disclosure"), "licence": licences.get(voice) or manifest.get("licence"),
            "speaker_id": ((manifest.get("voices") or {}).get(voice) or {}).get("speaker_id")}
