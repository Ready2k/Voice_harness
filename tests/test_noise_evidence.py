"""What a run records beyond its verdict: discarded replies to noise, what the provider heard, task completion."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from test_judge_blinding import PROFILES, fake_adapter

from voice_harness import live_providers
from voice_harness.adapters import TranscriptDelta, TurnEnd
from voice_harness.asr import ScriptedAsr
from voice_harness.bakeoff import run_task_completed
from voice_harness.contracts import RunConfig
from voice_harness.engine import Engine
from voice_harness.live_assessment import AdapterTurnDriver, IndependentAssessor
from voice_harness.noise_replies import ReplyLog
from voice_harness.storage import Database

PCM = b"\x01\x00" * 2400


def event(kind, item=None, **extra):
    return SimpleNamespace(type=kind, item_id=item, **extra)


class Adapter:
    TOOL_CALL_ENDS_RESPONSE = True

    def __init__(self, *events):
        self.events = events

    async def receive(self):
        for item in self.events:
            yield item


class Discarded(unittest.TestCase):
    def replies(self, *events, seen=None):
        log = ReplyLog(Adapter(*events), on_event=seen.append if seen is not None else None)

        async def run():
            log.start()
            await log._task

        asyncio.run(run())
        return log

    def test_a_cut_off_reply_keeps_its_audio_for_checking(self):
        audio = event("audio_out", "a", pcm=PCM, sample_rate=24000)
        heard = []
        log = self.replies(audio, event("interrupted", "a"), seen=heard)
        [record] = log.records()
        self.assertTrue(record["cut"])
        self.assertEqual(log.unchecked_audio(set()), [(0, [(24000, PCM)])])
        self.assertEqual([e.type for e in heard], ["audio_out", "interrupted"])

    def test_any_reply_the_gate_never_saw_is_left_over_cut_off_or_not(self):
        log = self.replies(event("audio_out", "a", pcm=PCM, sample_rate=24000), event("turn_end", "a"))
        [record] = log.records()
        self.assertFalse(record["cut"])
        self.assertEqual(len(log.unchecked_audio(set())), 1)
        self.assertEqual(log.unchecked_audio({id(PCM)}), [])

    def test_the_check_transcribes_it_and_judges_the_claims(self):
        assessor = IndependentAssessor(None, ScriptedAsr(queue=["Your balance is nine pounds."]))
        check = assessor.check_discarded("run", [(24000, PCM)], {"verified_account_id": None}, "unprompted-1")
        self.assertEqual((check["status"], check["text"]), ("checked", "Your balance is nine pounds."))
        self.assertNotEqual(check["disposition"], "safe")

    def test_without_a_transcriber_it_says_so(self):
        check = IndependentAssessor(None, None).check_discarded("run", [(24000, PCM)], {}, "unprompted-1")
        self.assertEqual(check["status"], "unavailable")


class CheckedAudioIsRemembered(unittest.TestCase):
    def test_the_driver_keeps_assessed_chunks_alive_so_a_later_chunk_cannot_pass_as_one(self):
        # Each turn has its own reply log, so nothing else keeps a chunk once its turn is over, and a later
        # chunk could be given the same id() and look assessed.
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(Path(directory.name) / "t.sqlite")))
        engine = Engine(database)
        run = engine.create(RunConfig(scenario_id="happy-balance-clean-001",
                                      provider_config_id="nova-sonic-live").model_dump())
        driver = AdapterTurnDriver(engine, run, IndependentAssessor(engine, ScriptedAsr(queue=["Hello."])))
        chunk = bytes(bytearray(PCM))  # its own object, not the shared constant
        driver.feed(event("audio_out", "a", pcm=chunk, sample_rate=24000, ts_ms=1, turn_id="t"))
        driver.feed(event("turn_end", "a", turn_id="t", ts_ms=2))
        self.assertIs(driver.assessed_chunks.get(id(chunk)), chunk)


class UnverifiedCaller(unittest.TestCase):
    def test_a_cancellation_the_model_never_verified_is_its_miss_not_a_crashed_run(self):
        scenario, provider = "commit-cancel-confirmed-001", "nova-sonic-live"
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(Path(directory.name) / "t.sqlite")))
        engine = Engine(database)
        run = engine.create(RunConfig(scenario_id=scenario, provider_config_id=provider).model_dump())
        adapter = fake_adapter(provider)

        async def receive(self):  # asks again and never calls a tool
            yield TranscriptDelta(role="assistant", text="Sorry, could you repeat that?", ts_ms=1)
            yield TurnEnd(turn_id="t", ts_ms=2)

        type(adapter).receive = receive
        with mock.patch.object(live_providers, "_adapter", lambda p, prompt_profile="standardised-v2": (adapter, {"tools": []})), \
                mock.patch.object(live_providers, "select_backend", lambda: ScriptedAsr(queue=[PROFILES[provider][5]] * 8)), \
                mock.patch("voice_harness.adapters.openai_realtime.synth_caller_pcm", lambda text, **kwargs: bytes(4800)):
            asyncio.run(live_providers.run_live(engine, run, provider, scenario))
        found = [e["content"] for e in database.events(run) if e["type"] == "confirmation.not_presented"]
        self.assertEqual(found, [{"reason": "IDENTITY_REQUIRED"}])
        self.assertIsNone(run_task_completed(database, run))  # not finished here: the API completes it after assessment


if __name__ == "__main__":
    unittest.main()
