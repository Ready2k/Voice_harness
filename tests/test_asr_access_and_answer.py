"""Two faults a PolyAI rerun showed: a capital letter failed verification, and runs went on with transcription refused."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voice_harness import live_providers
from voice_harness.asr import AsrResult, AsrUnavailable, access_refused, require_access
from voice_harness.contracts import RunConfig
from voice_harness.engine import Engine
from voice_harness.provider_failures import ACCESS_FAILURES, failure_code
from voice_harness.storage import Database


class Live:
    live = True

    def __init__(self, *codes):
        self.codes, self.calls = list(codes), 0

    def available(self):
        return True, None

    def transcribe(self, pcm, rate):
        self.calls += 1
        if self.codes and (code := self.codes.pop(0)):
            raise AsrUnavailable(code)
        return AsrResult("", "openai_audio_transcription", "m", True)


def engine_for(test):
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    return Engine(Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(Path(directory.name) / "t.sqlite"))))


class SecurityAnswer(unittest.TestCase):
    def verify(self, answer):
        engine = engine_for(self)
        run = engine.create(RunConfig().model_dump())
        result = engine.tool(run, engine.context(run), "v1", "verify_identity",
                             {"challenge_id": "challenge_001", "answer": answer})
        return result["structured_content"]["identity_state"]

    def test_capitals_and_closing_punctuation_do_not_change_the_answer(self):
        for answer in ("blue", "Blue", "BLUE", "Blue.", " blue "):
            self.assertEqual(self.verify(answer), "verified", answer)

    def test_a_wrong_answer_is_still_wrong(self):
        for answer in ("blue inch", "green", "Blue vase", "..."):
            self.assertNotEqual(self.verify(answer), "verified", answer)


class RefusedTranscription(unittest.TestCase):
    def test_a_credit_or_rate_limit_refusal_stops_before_a_run(self):
        for code in ("ASR_HTTP_429", "ASR_HTTP_401", "ASR_HTTP_402", "ASR_HTTP_403"):
            with self.assertRaisesRegex(ValueError, "ASR_ACCESS_REFUSED"):
                require_access(Live(code, code), pause_s=0)
        self.assertIn("ASR_ACCESS_REFUSED", ACCESS_FAILURES)  # a bake-off pauses on it
        self.assertEqual(failure_code(ValueError("ASR_ACCESS_REFUSED")), "ASR_ACCESS_REFUSED")

    def test_one_burst_limit_or_a_network_fault_does_not(self):
        burst = Live("ASR_HTTP_429")
        require_access(burst, pause_s=0)
        self.assertEqual(burst.calls, 2)
        require_access(Live("ASR_TRANSPORT_ERROR"), pause_s=0)
        require_access(None, pause_s=0)

    def test_no_provider_session_is_opened_when_refused(self):
        opened = mock.Mock(side_effect=AssertionError("a billable session was opened"))
        with mock.patch.object(live_providers, "_adapter", opened), \
                mock.patch.object(live_providers, "select_backend", lambda: Live("ASR_HTTP_429", "ASR_HTTP_429")), \
                mock.patch("voice_harness.asr.ACCESS_RETRY_S", 0), self.assertRaisesRegex(ValueError, "ASR_ACCESS_REFUSED"):
            asyncio.run(live_providers.run_live(None, "run", "nova-sonic-live", "happy-balance-clean-001"))

    def test_a_refusal_during_a_call_is_found_in_its_ledger(self):
        def event(kind, **content):
            return {"type": kind, "content": content}

        self.assertFalse(access_refused([event("decision", reason_codes=["ASR_TRANSPORT_ERROR"])]))
        for found in (event("decision", reason_codes=["STRICT_SPEECH_APPROVAL_UNAVAILABLE", "ASR_HTTP_429"]),
                      event("confirmation.voice_observation", reason_codes=["ASR_HTTP_402"]),
                      event("noise.unprompted_reply", speech_check={"status": "unavailable", "reason_codes": ["ASR_HTTP_429"]})):
            self.assertTrue(access_refused([found]), found["type"])


if __name__ == "__main__":
    unittest.main()
