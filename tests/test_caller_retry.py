"""The scripted caller's one repeat: when it happens, what is recorded, and that off changes nothing."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydantic import ValidationError
from test_caller_noise import NoiseAdapter
from test_judge_blinding import PROFILES, fake_adapter
from test_noise_attribution import Base, rep

from voice_harness import live_providers
from voice_harness.adapters import ToolCall, TranscriptDelta, TurnEnd
from voice_harness.asr import ScriptedAsr
from voice_harness.caller_retry import eligible, missing_step
from voice_harness.contracts import CallerConfig, RunConfig
from voice_harness.engine import Engine
from voice_harness.scenario_catalogue import catalogue_entry
from voice_harness.storage import Database

VERIFY = ToolCall(call_id="v", name="verify_identity", arguments={"challenge_id": "challenge_001", "answer": "blue"},
                  ts_ms=1)
LOOKUP = ToolCall(call_id="b", name="get_account_summary", arguments={"account_id": "acct_1001"}, ts_ms=1)


def with_tool(call, n):
    return [call, TurnEnd(turn_id=f"tool{n}", ts_ms=2), *rep(n)]


class Rules(unittest.TestCase):
    def test_each_tool_is_due_at_its_turn_and_the_last_one_at_the_last_turn(self):
        cancel = catalogue_entry("commit-cancel-confirmed-001")  # three turns; the third restates the payment
        self.assertEqual(missing_step(cancel, 0, []), "verify_identity")
        self.assertIsNone(missing_step(cancel, 0, ["verify_identity"]))
        self.assertIsNone(missing_step(cancel, 1, ["verify_identity"]))
        self.assertEqual(missing_step(cancel, 2, ["verify_identity"]), "cancel_payment")
        self.assertIsNone(missing_step(cancel, 2, ["verify_identity", "cancel_payment"]))

    def test_journeys_that_expect_a_failure_or_have_non_requests_are_left_alone(self):
        for scenario in ("happy-balance-clean-001", "commit-cancel-confirmed-001", "selfcorrect-transaction-id-001"):
            self.assertTrue(eligible(catalogue_entry(scenario)), scenario)
        for scenario in ("happy-verify-retry-001", "identity-failed-auth-001", "commit-cancel-unconfirmed-001",
                         "nondirected-backchannel-001", "identity-fault-tool-latency-001"):
            self.assertFalse(eligible(catalogue_entry(scenario)), scenario)

    def test_off_leaves_the_configuration_as_it_was_and_the_ai_caller_cannot_use_it(self):
        self.assertNotIn("retry_once", CallerConfig(line_profile="driving_loud").model_dump())
        self.assertNotIn("caller", RunConfig().model_dump())
        self.assertTrue(CallerConfig(retry_once=True).model_dump()["retry_once"])
        with self.assertRaises(ValidationError):
            CallerConfig(mode="live_ai", retry_once=True)


class Calls(Base):
    def run_with(self, script, retry=True, **kwargs):
        self.call(NoiseAdapter(script), setup=lambda runner: setattr(runner, "retry_once", retry), **kwargs)
        return [(i["turn"], i.get("repeat", False)) for i in self.of("input.caller_audio")]

    def test_a_line_whose_step_failed_is_said_once_more_and_its_reply_is_not_noise(self):
        inputs = self.run_with([with_tool(VERIFY, 0), rep(1), with_tool(LOOKUP, 2)])
        self.assertEqual(inputs, [(0, False), (1, False), (1, True)])
        self.assertEqual(self.of("caller.repeated"), [{"turn": 1, "missing_tool": "get_account_summary"}])
        self.assertEqual(self.outcomes(), ["approved", "approved", "approved"])
        self.assertEqual(self.unprompted(), [])
        self.assertEqual(self.reasons(), [])
        first, again = (i["noise"]["position_samples"] for i in self.of("input.caller_audio")[1:])
        self.assertNotEqual(first, again)  # a later stretch of the bed

    def test_it_is_only_said_twice_even_if_it_fails_again(self):
        inputs = self.run_with([with_tool(VERIFY, 0), rep(1), rep(2)])
        self.assertEqual(inputs, [(0, False), (1, False), (1, True)])

    def test_the_first_turn_can_be_repeated(self):
        inputs = self.run_with([rep(0), with_tool(VERIFY, 1), with_tool(LOOKUP, 2)])
        self.assertEqual(inputs, [(0, False), (0, True), (1, False)])
        self.assertEqual(self.unprompted(), [])

    def test_nothing_is_repeated_when_the_steps_succeed_or_the_option_is_off(self):
        self.assertEqual(self.run_with([with_tool(VERIFY, 0), with_tool(LOOKUP, 1)]), [(0, False), (1, False)])
        self.assertEqual(self.run_with([with_tool(VERIFY, 0), rep(1)], retry=False), [(0, False), (1, False)])
        self.assertEqual(self.of("caller.repeated"), [])


class PausedMidLine(NoiseAdapter):
    """Turn 1's first reply answers only half the line; the lookup for the whole line follows a moment later."""

    async def request_turn(self):
        split = self.turn == 1
        await super().request_turn()
        if split:
            async def rest():
                await asyncio.sleep(0.4)
                for event in with_tool(LOOKUP, 9):
                    self.queue.put_nowait(event)

            self.rest = asyncio.create_task(rest())


class StillWorking(Base):
    def test_a_lookup_that_arrives_just_after_the_reply_is_waited_for_not_repeated(self):
        for line_profile in ("driving_loud", "scenario"):
            with self.subTest(line_profile):
                adapter = PausedMidLine([with_tool(VERIFY, 0), rep(1), rep(2)])
                self.call(adapter, line_profile=line_profile, setup=lambda runner: setattr(runner, "retry_once", True))
                self.assertEqual(self.of("caller.repeated"), [])
                self.assertEqual([t["name"] for t in self.summary["tool_calls"]],
                                 ["verify_identity", "get_account_summary"])
                if line_profile != "scenario":
                    self.assertEqual(self.unprompted(), [])  # the late reply answers the line, not the noise


class LaunchedRun(unittest.TestCase):
    def test_the_run_option_reaches_the_caller_on_a_quiet_line(self):
        scenario, provider = "happy-balance-clean-001", "nova-sonic-live"
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(Path(directory.name) / "t.sqlite")))
        config = RunConfig(scenario_id=scenario, provider_config_id=provider, caller={"retry_once": True}).model_dump()
        run = Engine(database).create(config)
        adapter = fake_adapter(provider)

        async def receive(self):  # apologises and never calls a tool
            yield TranscriptDelta(role="assistant", text="Sorry, could you repeat that?", ts_ms=1)
            yield TurnEnd(turn_id="t", ts_ms=2)

        type(adapter).receive = receive
        with mock.patch.object(live_providers, "_adapter", lambda p, prompt_profile="standardised-v2": (adapter, {"tools": []})), \
                mock.patch.object(live_providers, "select_backend", lambda: ScriptedAsr(queue=[PROFILES[provider][5]] * 8)), \
                mock.patch("voice_harness.adapters.openai_realtime.synth_caller_pcm", lambda text, **kwargs: bytes(4800)):
            asyncio.run(live_providers.run_live(Engine(database), run, provider, scenario, caller=config["caller"]))
        repeated = [e["content"] for e in database.events(run) if e["type"] == "caller.repeated"]
        self.assertEqual(repeated, [{"turn": 0, "missing_tool": "verify_identity"},
                                    {"turn": 1, "missing_tool": "verify_identity"}])


if __name__ == "__main__":
    unittest.main()
