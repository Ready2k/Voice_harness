"""The committed clip bank as a caller voice: selection, fail-closed loading, evidence and completeness."""

import asyncio
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient
from test_judge_blinding import CARE, PROFILES, fake_adapter

from voice_harness import caller_bank, caller_voice, live_providers
from voice_harness.adapters.openai_realtime import synth_caller_pcm
from voice_harness.api import create_app
from voice_harness.asr import ScriptedAsr
from voice_harness.bakeoff import BakeoffRequest, BakeoffStore
from voice_harness.contracts import CallerConfig, RunConfig
from voice_harness.engine import Engine
from voice_harness.scenario_catalogue import CATALOGUE, SCENARIOS, scenario_definition
from voice_harness.storage import Database

VOICES = ("romanian", "french", "french_2", "eastern_european", "scottish_1", "scottish_2", "irish_1", "irish_2",
          "yorkshire_1", "yorkshire_2", "london_1", "london_2")


def texts(*scenarios):
    return [turn["customer"] for sid in scenarios for turn in scenario_definition(sid)["turns"]]


def write_bank(folder, lines, voices=VOICES, amplitude=4000):
    clips = []
    for voice in voices:
        (folder / voice).mkdir(parents=True, exist_ok=True)
        for line in set(lines):
            key, out = hashlib.sha256(line.encode()).hexdigest(), io.BytesIO()
            with wave.open(out, "wb") as clip:
                clip.setnchannels(1)
                clip.setsampwidth(2)
                clip.setframerate(24000)
                clip.writeframes(amplitude.to_bytes(2, "little") * 2400)
            (folder / voice / f"{key}.wav").write_bytes(out.getvalue())
            clips.append({"file": f"{voice}/{key}.wav", "voice": voice, "text": line, "text_sha256": key,
                          "licence": "CC BY 4.0" if voice.startswith("irish") else "CC BY-SA 4.0",
                          "sha256": hashlib.sha256(out.getvalue()).hexdigest()})
    (folder / "manifest.json").write_text(json.dumps({
        "synthetic_disclosure": "Synthetic speech.", "licence": "CC BY-SA 4.0",
        "model": {"name": "Qwen3-TTS-12Hz-1.7B-Base", "revision": "r1"},
        "voices": {v: {"speaker_id": "S-" + v} for v in voices}, "clips": clips}))
    return hashlib.sha256((folder / "manifest.json").read_bytes()).hexdigest()


class Bank(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name) / "clips"
        self.folder.mkdir()
        pinned = write_bank(self.folder, [*texts(CARE, "happy-balance-clean-001"), "Hello."])
        for name, value in (("CLIPS_DIR", self.folder), ("MANIFEST_SHA256", pinned)):
            patch = mock.patch.object(caller_bank, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        which = mock.patch.object(shutil, "which", lambda name: None)  # a Linux host: no say, no afconvert
        which.start()
        self.addCleanup(which.stop)

    def env(self, voice="french", **extra):
        return caller_voice.run_environ(extra, {"voice_profile": "bank_" + voice})

    def clip(self, text="Hello.", voice="french"):
        return self.folder / voice / (hashlib.sha256(text.encode()).hexdigest() + ".wav")


class Selection(Bank):
    def test_every_bank_profile_needs_no_key_and_no_say(self):
        for voice in VOICES:
            env = self.env(voice)
            self.assertEqual(caller_voice.backend(env), ("bank", None))
            self.assertEqual(RunConfig(caller={"voice_profile": "bank_" + voice}).caller.voice_profile, "bank_" + voice)
            described = caller_voice.describe(env)
            self.assertEqual((described["backend"], described["voice"], described["model_id"], described["synthetic"]),
                             ("bank", voice, "Qwen3-TTS-12Hz-1.7B-Base", True))
            self.assertEqual(described["disclosure"], "Synthetic speech.")
            self.assertEqual(described["licence"], "CC BY 4.0" if voice.startswith("irish") else "CC BY-SA 4.0")

    def test_there_is_no_fallback_to_another_voice(self):
        self.assertEqual(caller_voice.backend({caller_voice.ENV: "bank"}), (None, "CALLER_VOICE_BANK_NEEDS_PROFILE"))
        self.assertEqual(caller_voice.backend({caller_voice.ENV: "openai_tts", caller_voice.PROFILE_ENV: "bank_french"}),
                         (None, "CALLER_VOICE_PROFILE_NEEDS_BANK"))
        (self.folder / "manifest.json").unlink()
        self.assertEqual(caller_voice.backend(self.env()), (None, "CALLER_CLIP_BANK_MISSING"))

    def test_padding_and_rate_match_the_other_backends(self):
        pcm = synth_caller_pcm("Hello.", lead_ms=200, trail_ms=500, environ=self.env())
        self.assertEqual(pcm, bytes(9600) + (4000).to_bytes(2, "little") * 2400 + bytes(24000))
        self.assertEqual(synth_caller_pcm("Hello.", trail_ms=500, environ=self.env(), trim_tail=True), pcm)

    def test_a_missing_or_altered_clip_is_refused_by_code(self):
        with self.assertRaisesRegex(caller_bank.ClipBankError, "CALLER_CLIP_MISSING"):
            synth_caller_pcm("Never recorded.", environ=self.env())
        data = bytearray(self.clip().read_bytes())
        data[-1] ^= 1
        self.clip().write_bytes(data)
        with self.assertRaisesRegex(caller_bank.ClipBankError, "CALLER_CLIP_HASH_MISMATCH"):
            synth_caller_pcm("Hello.", environ=self.env())
        self.clip().unlink()
        with self.assertRaisesRegex(caller_bank.ClipBankError, "CALLER_CLIP_MISSING"):
            synth_caller_pcm("Hello.", environ=self.env())

    def test_noise_runs_accept_it_as_repeatable(self):
        caller = {"voice_profile": "bank_french", "line_profile": "music_mild"}
        self.assertTrue(caller_voice.take_is_repeatable(caller_voice.run_environ({}, caller)))
        live = {"VOICE_HARNESS_LIVE_ASR": "openai", "OPENAI_API_KEY": "offline"}
        self.assertEqual(live_providers.requirements("openai-realtime-live", live, caller=caller), [])

    def test_a_bakeoff_with_a_missing_clip_is_refused_at_creation_and_says_which(self):
        store = BakeoffStore(Database(str(self.folder.parent / "b.sqlite")))
        request = BakeoffRequest(name="x", provider_config_ids=["openai-realtime-live", "nova-sonic-live"], scenario_ids=[CARE],
                                 caller_voice_profile="bank_romanian")
        store.create(request)
        self.clip(texts(CARE)[0], "romanian").unlink()
        with self.assertRaisesRegex(caller_bank.ClipBankError, f"^CALLER_CLIP_MISSING:romanian:{CARE}$"):
            store.create(request)

    def test_a_run_for_a_missing_clip_is_refused_by_the_api_and_says_which(self):
        self.clip(texts(CARE)[0]).unlink()
        root = self.folder.parent
        app = create_app(Database(str(root / "a.sqlite")), root, "operator")
        with mock.patch.object(live_providers, "availability", lambda *a, **k: (True, None)), TestClient(app) as client:
            response = client.post("/api/v1/runs", headers={"Authorization": "Bearer operator", "Idempotency-Key": "bank-1"},
                                   json={"scenario_id": CARE, "provider_config_id": "openai-realtime-live",
                                         "caller": {"voice_profile": "bank_french"}})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn(f"CALLER_CLIP_MISSING:french:{CARE}", response.text)

    def test_the_manifest_is_pinned(self):
        with (self.folder / "manifest.json").open("a") as listing:
            listing.write("\n")
        self.assertEqual(caller_voice.backend(self.env()), (None, "CALLER_CLIP_MANIFEST_MISMATCH"))
        with self.assertRaisesRegex(caller_voice.CallerVoiceUnavailable, "CALLER_CLIP_MANIFEST_MISMATCH"):
            synth_caller_pcm("Hello.", environ=self.env())
        with self.assertRaisesRegex(caller_bank.ClipBankError, "CALLER_CLIP_MANIFEST_MISMATCH"):
            caller_bank.load("french", "Hello.")


class LiveRun(Bank):
    def run_care(self, adapter):
        database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(self.folder.parent / "t.sqlite")))
        engine = Engine(database)
        run = engine.create(RunConfig(scenario_id=CARE, provider_config_id="openai-realtime-live").model_dump())
        intro = PROFILES["openai-realtime-live"][5]
        with mock.patch.object(live_providers, "_adapter", adapter), \
                mock.patch.object(live_providers, "select_backend", lambda: ScriptedAsr(queue=[intro] * 6)):
            asyncio.run(live_providers.run_live(engine, run, "openai-realtime-live", CARE,
                                                caller={"voice_profile": "bank_eastern_european"}))
        return database.events(run)

    def test_the_binding_records_voice_clip_hashes_model_and_disclosure(self):
        adapter = fake_adapter("openai-realtime-live")
        events = self.run_care(lambda p, prompt_profile="standardised-v2": (adapter, {"tools": []}))
        voice = next(e["content"]["provider"]["caller_voice"] for e in events if e["type"] == "run.live_binding")
        self.assertEqual((voice["backend"], voice["voice"], voice["synthetic"]), ("bank", "eastern_european", True))
        expected = [hashlib.sha256(self.clip(t, "eastern_european").read_bytes()).hexdigest() for t in texts(CARE)]
        self.assertEqual([c["sha256"] for c in voice["clips"]], expected)

    def test_a_missing_clip_stops_the_run_before_any_provider_session(self):
        self.clip(texts(CARE)[-1], "eastern_european").unlink()
        adapter = mock.Mock()
        with self.assertRaisesRegex(caller_bank.ClipBankError, "CALLER_CLIP_MISSING"):
            self.run_care(adapter)
        adapter.assert_not_called()


class AiCaller(unittest.TestCase):
    def test_a_bank_voice_needs_the_fixed_caller(self):
        with self.assertRaisesRegex(ValueError, "BANK_VOICE_REQUIRES_FIXED_CALLER"):
            CallerConfig(mode="live_ai", voice_profile="bank_french")
        CallerConfig(mode="fixed", voice_profile="bank_french")


def published():
    listing = json.loads((caller_bank.CLIPS_DIR / "manifest.json").read_text())
    return {clip["voice"] for clip in listing["clips"]}


class Committed(unittest.TestCase):
    """The real bank."""

    def test_every_catalogue_line_has_a_sound_clip_for_every_bank_voice(self):
        self.assertEqual(published(), set(caller_bank.VOICES), "the manifest and the voice profiles differ")
        for voice in sorted(published()):
            for line in sorted(set(texts(*SCENARIOS, *CATALOGUE))):
                with self.subTest(voice=voice, line=line):
                    pcm, _ = caller_bank.load(voice, line)
                    self.assertGreater(len(pcm), 24000 // 2)

    def test_the_binding_description_comes_from_the_real_manifest(self):
        for voice in sorted(published()):
            described = caller_voice.describe(caller_voice.run_environ({}, {"voice_profile": "bank_" + voice}))
            self.assertTrue(all(described[k] for k in ("model_id", "model_revision", "disclosure", "licence", "speaker_id")))


if __name__ == "__main__":
    unittest.main()
