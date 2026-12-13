"""Scene noise line profiles: hash-pinned beds, one level per call, fixed turn positions and the between-turns stream."""

import asyncio
import hashlib
import json
import os
import shutil
import struct
import tempfile
import typing
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from test_turn_taking import TEXT, QueueAdapter, reply

from voice_harness import bakeoff, caller_noise, live_providers
from voice_harness.adapters import TurnEnd
from voice_harness.adapters.openai_live import OpenAILiveAdapter
from voice_harness.asr import ScriptedAsr
from voice_harness.caller_noise import NOISE_PROFILES, CallNoise, NoiseBedError, load_bed
from voice_harness.contracts import CallerConfig, LineProfile, RunConfig
from voice_harness.engine import Engine
from voice_harness.live_assessment import IndependentAssessor
from voice_harness.live_scenario import RATE, LiveScenarioRunner, apply_profile
from voice_harness.noise_mix import active_power, bed_segment, mix_at_gain
from voice_harness.storage import Database

TRAIL_MS = 100


def clip(ms=200, amplitude=8000):
    speech = struct.pack(f"<{24 * ms}h", *([amplitude, -amplitude] * (12 * ms)))
    return speech + bytes(RATE * 2 * TRAIL_MS // 1000)


class Beds(unittest.TestCase):
    def test_every_selectable_noise_profile_has_a_committed_verified_bed(self):
        self.assertEqual(set(typing.get_args(LineProfile)) - {"scenario", "clean_studio", "street_noise_10db",
                                                             "telephone_narrowband"}, set(NOISE_PROFILES))
        self.assertEqual({snr for _, snr in NOISE_PROFILES.values()}, {15, 5})
        for scene in caller_noise.SCENES:
            pcm, digest = load_bed(scene)
            self.assertEqual(len(pcm), RATE * 2 * 60)
            self.assertEqual(len(digest), 64)

    def test_missing_or_altered_bed_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            with self.assertRaisesRegex(NoiseBedError, "NOISE_BED_MISSING"):
                load_bed("driving", folder)
            shutil.copy(caller_noise.BEDS_DIR / "manifest.json", folder)
            with self.assertRaisesRegex(NoiseBedError, "NOISE_BED_MISSING"):
                load_bed("driving", folder)
            data = bytearray((caller_noise.BEDS_DIR / "driving.wav").read_bytes())
            data[-1] ^= 1
            (folder / "driving.wav").write_bytes(data)
            with self.assertRaisesRegex(NoiseBedError, "NOISE_BED_HASH_MISMATCH"):
                load_bed("driving", folder)
            with mock.patch.object(caller_noise, "BEDS_DIR", folder):
                reasons = live_providers.requirements("openai-realtime-live", {}, caller={"line_profile": "driving_loud"})
                self.assertIn("NOISE_BED_HASH_MISMATCH", reasons)
                self.assertNotIn("NOISE_BED_HASH_MISMATCH", live_providers.requirements("openai-realtime-live", {}))

    def test_the_live_ai_caller_refuses_noise_profiles(self):
        with self.assertRaisesRegex(ValueError, "NOISE_PROFILE_REQUIRES_FIXED_CALLER"):
            CallerConfig(mode="live_ai", line_profile="music_mild")
        CallerConfig(mode="live_ai", line_profile="telephone_narrowband")


class Levels(unittest.TestCase):
    def test_one_level_and_fixed_positions_for_the_whole_call(self):
        clips = [clip(200, 3000), clip(200, 20000)]
        noise = CallNoise("children_loud", clips, scenario_id="s", seed=1)
        again = CallNoise("children_loud", clips, scenario_id="s", seed=1)
        self.assertNotEqual(noise.offset, CallNoise("children_loud", clips, scenario_id="s", seed=2).offset)
        self.assertEqual(noise.positions, [noise.offset, noise.offset + len(clips[0]) // 2])
        for index, speech in enumerate(clips):
            self.assertEqual(noise.turn(index, speech), again.turn(index, speech))
            self.assertEqual(noise.turn(index, speech), mix_at_gain(speech, noise.bed, noise.gain, noise.positions[index],
                                                                    scale=noise.scale))
        length = len(noise.bed) // 2
        for position in (0, noise.offset, length - 100, 3 * length + 7):
            self.assertEqual(noise.segment(position, 960), bed_segment(noise.bed, position, 960, noise.gain * noise.scale))
        samples = np.frombuffer(noise.bed, dtype="<i2").astype(float)
        achieved = 10 * np.log10(active_power(b"".join(clips)) / np.mean((samples * noise.gain) ** 2))
        self.assertAlmostEqual(achieved, 5, places=6)


class NoiseAdapter(QueueAdapter):
    """Records every frame sent; ``unprompted`` is a reply the provider starts on the background alone."""

    def __init__(self, script, unprompted=()):
        super().__init__(script)
        self.sent, self.unprompted = [], list(unprompted)
        self._queue = self.queue  # as the real adapters name it

    async def send_audio(self, data, metadata):
        self.sent.append((bool(metadata.get("background")), bytes(data)))
        if metadata.get("background") and self.turn == 1 and self.unprompted:
            for event in self.unprompted:
                self.queue.put_nowait(event)
            self.unprompted = []


class Runner(unittest.TestCase):
    def run_call(self, commit, adapter, line_profile="driving_loud"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(Path(directory.name) / "t.sqlite")))
        engine = Engine(database)
        run_id = engine.create(RunConfig().model_dump())
        transport = {"turn_commit": commit, "commit_delay_ms": 40 if commit == "explicit" else None, "caller_turn_gap_ms": 50}
        runner = LiveScenarioRunner(engine, run_id, adapter, IndependentAssessor(engine, ScriptedAsr(queue=[TEXT] * 8)),
                                    "happy-balance-clean-001", caller_audio=lambda text: clip(), turn_timeout_s=5,
                                    trail_ms=TRAIL_MS, line_profile=line_profile,
                                    provider_session={"harness_transport": transport})
        summary = asyncio.run(runner.run())
        events = database.events(run_id)
        cell = {"provider_config_id": "nova-sonic-live", "scenario_id": "happy-balance-clean-001", "repetition": 0,
                "attempts": [{"run_id": run_id}]}
        self.observation = bakeoff.observe(database, cell)
        return (summary, [e["content"] for e in events if e["type"] == "run.live_binding"][0],
                [e["content"] for e in events if e["type"] == "input.caller_audio"], events)

    @staticmethod
    def script():
        return [[*reply(n), TurnEnd(turn_id=f"r{n}", ts_ms=4)] for n in range(2)]

    def test_provider_turn_detection_hears_an_unbroken_bed(self):
        adapter = NoiseAdapter(self.script())
        summary, binding, inputs, _ = self.run_call("provider_vad", adapter)
        self.assertEqual([t["strict_speech_approval"] for t in summary["turns"]], ["approved", "approved"])
        noise = binding["noise"]
        self.assertEqual((binding["audio_profile"], noise["scene"], noise["snr_db"], noise["continuity"]),
                         ("driving_loud", "driving", 5, "continuous"))
        self.assertEqual(noise["bed_sha256"], load_bed("driving")[1])
        first, second = (i["noise"] for i in inputs)
        for key in ("scene", "bed_sha256", "snr_db", "gain", "scale", "offset_samples"):
            self.assertEqual(first[key], noise[key])
        self.assertEqual(first["gap_samples_before"], 0)
        self.assertGreater(second["gap_samples_before"], RATE * 0.3)  # through a 400 ms reply
        # The reconstructed call: turn 0, the bed running on from its end, a cross-fade, turn 1 at its fixed position.
        call = CallNoise("driving_loud", [clip(), clip()], scenario_id="happy-balance-clean-001", seed=0)
        turns = [call.turn(n, clip()) for n in range(2)]
        self.assertEqual([i["pcm_sha256"] for i in inputs], [hashlib.sha256(t).hexdigest() for t in turns])
        clip_frames = len(turns[0]) // 960
        self.assertEqual(b"".join(d for _, d in adapter.sent[:clip_frames]), turns[0])
        background = []
        for is_background, data in adapter.sent[clip_frames:]:
            if not is_background:
                break
            background.append(data)
        gap = b"".join(background[:-1])
        self.assertEqual(gap, call.segment(call.positions[0] + len(turns[0]) // 2, len(gap) // 2))
        last = np.frombuffer(background[-1], dtype="<i2")[-1]
        self.assertEqual(last, np.frombuffer(call.segment(call.positions[1] - 1, 1), dtype="<i2")[0])
        self.assertTrue(adapter.sent[-1][0])  # still running while the last reply was awaited or assessed

    def test_explicit_commit_is_sent_nothing_between_turns_and_hears_the_same_turns(self):
        adapter = NoiseAdapter(self.script())
        summary, binding, inputs, _ = self.run_call("explicit", adapter)
        self.assertEqual([t["strict_speech_approval"] for t in summary["turns"]], ["approved", "approved"])
        self.assertEqual(binding["noise"]["continuity"], "within_caller_turns")
        self.assertFalse(any(background for background, _ in adapter.sent))
        self.assertEqual([i["noise"]["gap_samples_before"] for i in inputs], [0, 0])
        _, _, other, _ = self.run_call("provider_vad", NoiseAdapter(self.script()))
        self.assertEqual([i["pcm_sha256"] for i in inputs], [i["pcm_sha256"] for i in other])

    def test_a_reply_to_noise_alone_is_read_before_the_next_turn_and_counted(self):
        adapter = NoiseAdapter(self.script(), unprompted=[*reply(7, 100), TurnEnd(turn_id="r7", ts_ms=9)])
        summary, _, inputs, events = self.run_call("provider_vad", adapter)
        self.assertEqual([i["noise"]["unsolicited_replies_before"] for i in inputs], [0, 1])
        self.assertEqual([t["strict_speech_approval"] for t in summary["turns"]], ["approved", "approved"])
        self.assertEqual(sum(e["type"] == "audio.output" for e in events), 3)
        noise = self.observation["noise"]
        self.assertEqual((noise["profile"], noise["turn_commit"], noise["unsolicited_replies"]),
                         ("driving_loud", "provider_vad", 1))

    def test_other_profiles_send_the_same_bytes_as_before_and_record_no_noise(self):
        adapter = NoiseAdapter(self.script())
        _, binding, inputs, _ = self.run_call("provider_vad", adapter, line_profile="street_noise_10db")
        self.assertNotIn("noise", binding)
        self.assertFalse(any("noise" in i for i in inputs))
        self.assertNotIn("noise", self.observation)
        self.assertFalse(any(background for background, _ in adapter.sent))
        expected = b"".join(apply_profile(clip(), "street_noise_10db", [], n) for n in range(2))
        self.assertEqual(b"".join(d for _, d in adapter.sent), expected)


class FailClosedBeforeSpend(unittest.IsolatedAsyncioTestCase):
    async def test_a_live_run_stops_before_any_provider_session_without_its_bed(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(caller_noise, "BEDS_DIR", Path(folder)), \
                mock.patch.object(live_providers, "_adapter") as adapter:
            with self.assertRaisesRegex(NoiseBedError, "NOISE_BED_MISSING"):
                await live_providers.run_live(None, "run", "nova-sonic-live", "happy-balance-clean-001",
                                              caller={"line_profile": "music_mild"})
            adapter.assert_not_called()


class BackgroundFrames(unittest.IsolatedAsyncioTestCase):
    async def test_gpt_live_does_not_take_the_bed_for_the_caller(self):
        adapter = OpenAILiveAdapter(api_key="offline")
        loud = clip()[:960]
        await adapter.send_audio(loud, {"sample_count": 480, "background": True})
        self.assertEqual(adapter._reply_not_before, 0.0)
        await adapter.send_audio(loud, {"sample_count": 480})
        self.assertGreater(adapter._reply_not_before, 0.0)


class Report(unittest.TestCase):
    def test_noise_runs_are_disclosed_by_turn_control_and_other_bakeoffs_are_unchanged(self):
        def observed(provider, commit, unsolicited):
            return {"provider": provider, "noise": {"profile": "music_loud", "continuity": "continuous", "turn_detection": "x",
                                                    "turn_commit": commit, "unsolicited_replies": unsolicited}}

        rows = bakeoff.noise_conditions(["a", "b"], [observed("a", "explicit", 0), observed("b", "provider_vad", 2),
                                                     observed("b", "provider_vad", 1)])
        self.assertEqual([(r["provider"], r["runs"], r["turn_commit"], r["unsolicited_replies"]) for r in rows],
                         [("a", 1, ["explicit"], 0), ("b", 2, ["provider_vad"], 3)])
        self.assertEqual(bakeoff.noise_conditions(["a"], [{"provider": "a"}]), [])
        json.dumps(rows)


if __name__ == "__main__":
    unittest.main()
