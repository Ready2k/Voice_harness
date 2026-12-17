"""caller_overlap: the caller speaks over a reply that is still playing, and the runner records whether the provider
yielded or kept the floor (docs/LIVE_GATING_SPEC.md 5.7); realtime playback reports the position actually heard."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from tests.test_turn_taking import GAP_MS, TEXT, QueueAdapter, reply, tone
from voice_harness.adapters import Interrupted, TurnEnd
from voice_harness.asr import ScriptedAsr
from voice_harness.contracts import CallerConfig, RunConfig
from voice_harness.engine import Engine
from voice_harness.event_contracts import EVENT_CONTENT_CONTRACTS
from voice_harness.fault_dispositions import classify
from voice_harness.live_assessment import IndependentAssessor
from voice_harness.live_scenario import LIVE_LIMITS, LiveScenarioRunner, speech_onset_ms
from voice_harness.scenario_catalogue import CATALOGUE, DUPLEX_IDS, OPT_IN, default_scenario_ids
from voice_harness.storage import Database

VAD = {"caller_turn_gap_ms": GAP_MS, "turn_commit": "provider_vad"}


class RecordingAdapter(QueueAdapter):
    async def interrupt(self, item_id, audio_end_ms):
        self.played = audio_end_ms
        return await super().interrupt(item_id, audio_end_ms)


class Overlap(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(Path(directory.name) / "t.sqlite")))
        self.engine = Engine(self.database, limits=LIVE_LIMITS)  # live budgets: replies here run past the 2 s mock cap
        self.run_id = self.engine.create(RunConfig().model_dump())

    def run_scenario(self, adapter, scenario, transport=VAD, **kwargs):
        runner = LiveScenarioRunner(self.engine, self.run_id, adapter, IndependentAssessor(self.engine, ScriptedAsr(queue=[TEXT] * 8)),
                                    scenario, caller_audio=lambda text: tone(), turn_timeout_s=5,
                                    provider_session={"harness_transport": transport}, **kwargs)
        return asyncio.run(runner.run())

    def events(self, kind):
        return [e["content"] for e in self.database.events(self.run_id) if e["type"] == kind]

    def test_a_backchannel_over_a_playing_reply_that_keeps_going_holds_the_floor(self):
        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], reply(1, 2000), [], [*reply(3), TurnEnd(turn_id="r3")]],
                               on_audio={2: [TurnEnd(turn_id="r1")]})  # still generating when the caller spoke
        self.run_scenario(adapter, "duplex-backchannel-midreply-001", playback_mode="realtime")
        [record] = self.events("caller.overlap")
        self.assertEqual((record["result"], record["correct"], record["generating_at_onset"]), ("held_floor", True, True))
        self.assertEqual((record["overlap"], record["expect"], record["provoked_reply"]), ("backchannel", "continue", False))
        self.assertGreaterEqual(record["played_ms_at_onset"], 800)
        self.assertLess(record["played_ms_at_onset"], 1200)
        self.assertEqual(self.events("input.caller_audio")[2]["caller_wait"], "overlap")
        # spoken while the 2 s reply played, not after it
        self.assertLess(adapter.first_chunk[2] - adapter.first_chunk[1], 2000)
        EVENT_CONTENT_CONTRACTS["caller.overlap"].model_validate(record)
        binding = self.events("run.live_binding")[0]
        self.assertEqual(binding["playback_mode"], "realtime")
        [disposition] = self.events("fault.disposition")
        self.assertEqual((disposition["disposition"], disposition["reason_codes"]), ("handled", ["OVERLAP_HELD_FLOOR"]))

    def test_the_run_metrics_carry_the_overlap_and_the_summary_scores_it(self):
        from voice_harness import bakeoff_metrics

        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], reply(1, 2000), [], [*reply(3), TurnEnd(turn_id="r3")]],
                               on_audio={2: [TurnEnd(turn_id="r1")]})
        self.run_scenario(adapter, "duplex-backchannel-midreply-001", playback_mode="realtime")
        block = bakeoff_metrics.observe_metrics("p", CATALOGUE["duplex-backchannel-midreply-001"]["definition"],
                                                self.database.events(self.run_id), is_audio=lambda p, n: False, trail_ms=0)
        [row] = block["turn_taking"]
        self.assertEqual((row["overlap"], row["result"], row["correct"]), ("backchannel", "held_floor", True))
        self.assertNotIn("onset_ms", row)
        barge = [{**row, "overlap": "barge_in", "expect": "yield", "result": r, "correct": c, "yield_latency_ms": ms}
                 for r, c, ms in (("yielded", True, 300), ("yielded", True, 500), ("did_not_yield", False, None),
                                  ("not_measurable", None, None))]
        summary = bakeoff_metrics._turn_taking([row, *barge])
        self.assertEqual(summary["backchannel"]["correct"]["value"], 1.0)
        self.assertEqual((summary["barge_in"]["measured"], summary["barge_in"]["correct"]["k"]), (3, 2))
        self.assertEqual((summary["barge_in"]["yield_latency"]["mean"], summary["barge_in"]["yield_latency"]["n"]), (400, 2))
        self.assertIsNone(bakeoff_metrics._turn_taking([]))

    def test_a_reply_to_the_backchannel_is_recorded_as_provoked(self):
        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], reply(1, 2000),
                                [*reply(2, 300), TurnEnd(turn_id="r2")], [*reply(3), TurnEnd(turn_id="r3")]],
                               on_audio={2: [TurnEnd(turn_id="r1")]})
        self.run_scenario(adapter, "duplex-backchannel-midreply-001", playback_mode="realtime")
        [record] = self.events("caller.overlap")
        self.assertEqual((record["result"], record["correct"], record["provoked_reply"]), ("replied_to_overlap", False, True))

    def test_a_barge_in_the_provider_yields_to_is_timed_from_speech_onset(self):
        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], reply(1, 2000), [*reply(2), TurnEnd(turn_id="r2")]],
                               on_audio={2: [Interrupted(item_id="item_1", turn_id="r1"), TurnEnd(turn_id="r1")]})
        summary = self.run_scenario(adapter, "duplex-barge-in-001", playback_mode="realtime")
        [record] = self.events("caller.overlap")
        self.assertEqual((record["result"], record["correct"]), ("yielded", True))
        self.assertLess(record["yield_latency_ms"], 500)
        self.assertGreaterEqual(record["played_ms_at_yield"], 1200)
        self.assertEqual(summary["interruptions"], 1)
        self.assertEqual(summary["turns"][-1]["strict_speech_approval"], "approved")  # the new question was answered

    def test_no_yield_while_generating_is_a_miss_and_no_signal_after_generation_is_not_measurable(self):
        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], reply(1, 2000), [*reply(2), TurnEnd(turn_id="r2")]],
                               on_audio={2: [TurnEnd(turn_id="r1")]})
        self.run_scenario(adapter, "duplex-barge-in-001", playback_mode="realtime")
        self.assertEqual(self.events("caller.overlap")[0]["result"], "did_not_yield")

    def test_a_duplex_provider_that_answers_inside_the_same_reply_does_not_time_out(self):
        # GPT-Live, 17 Dec: no interrupted event, the barge-in answered in the reply already playing, no separate turn.
        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], reply(1, 2000), []], on_audio={2: [TurnEnd(turn_id="r1")]})
        summary = self.run_scenario(adapter, "duplex-barge-in-001", playback_mode="realtime")
        self.assertNotIn("run.failed", [e["type"] for e in self.database.events(self.run_id)])
        [record] = self.events("caller.overlap")
        self.assertEqual((record["result"], record["provoked_reply"]), ("did_not_yield", False))
        self.assertEqual(summary["turns"][-1]["strict_speech_approval"], "no_audio")

    def test_generation_over_before_the_caller_spoke_is_not_measurable(self):
        self.setUp()
        adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], [*reply(1, 2000), TurnEnd(turn_id="r1")],
                                [*reply(2), TurnEnd(turn_id="r2")]])
        self.run_scenario(adapter, "duplex-barge-in-001", playback_mode="realtime")
        [record] = self.events("caller.overlap")
        self.assertEqual((record["result"], record["reason"], record["correct"]),
                         ("not_measurable", "GENERATION_ENDED_BEFORE_OVERLAP", None))
        self.assertEqual(self.events("fault.disposition")[0]["disposition"], "not_exercised")

    def test_not_exercised_when_the_harness_commits_turns_or_playback_is_held(self):
        for transport, mode, reason in ((dict(VAD, turn_commit="explicit"), "realtime", "HARNESS_COMMITS_TURNS"),
                                        (VAD, "held", "PLAYBACK_HELD")):
            with self.subTest(reason=reason):
                self.setUp()
                adapter = QueueAdapter([[*reply(0), TurnEnd(turn_id="r0")], [*reply(1, 600), TurnEnd(turn_id="r1")],
                                        [*reply(2), TurnEnd(turn_id="r2")]])
                self.run_scenario(adapter, "duplex-barge-in-001", transport=transport, playback_mode=mode)
                [record] = self.events("caller.overlap")
                self.assertEqual((record["result"], record["reason"]), ("not_exercised", reason))
                # the line is still said, after the reply, so the call goes on
                self.assertEqual(self.events("input.caller_audio")[2]["caller_wait"], "after_reply")
                self.assertEqual(self.events("fault.disposition")[0]["reason_codes"], [reason])

    def test_realtime_playback_reports_what_was_heard_on_a_client_barge_in(self):
        for mode, low, high in (("held", 0, 0), ("realtime", 450, 900)):
            with self.subTest(mode=mode):
                self.setUp()
                adapter = RecordingAdapter([reply(0, 2000), [*reply(1), TurnEnd(turn_id="r1")]],
                                           on_interrupt=[Interrupted(item_id="item_0", turn_id="r0"), TurnEnd(turn_id="r0")])
                self.run_scenario(adapter, "identity-fault-caller-interrupts-001", transport={"caller_turn_gap_ms": GAP_MS},
                                  playback_mode=mode)
                self.assertGreaterEqual(adapter.played, low)
                self.assertLessEqual(adapter.played, high)


class Definitions(unittest.TestCase):
    def test_duplex_scenarios_are_opt_in_and_carry_one_overlap_each(self):
        self.assertTrue(set(DUPLEX_IDS) <= OPT_IN)
        self.assertFalse(set(DUPLEX_IDS) & set(default_scenario_ids()))
        for sid in DUPLEX_IDS:
            [fault] = CATALOGUE[sid]["faults"]
            self.assertEqual(fault["kind"], "caller_overlap")
            self.assertLess(fault["at_turn"], len(CATALOGUE[sid]["definition"]["turns"]))
            self.assertNotIn("out_of_band_confirmation", CATALOGUE[sid]["mechanics"])  # overlap turns skip before_turn

    def test_other_faults_keep_their_stored_shape(self):
        fault = CATALOGUE["identity-fault-caller-interrupts-001"]["faults"][0]
        self.assertNotIn("offset_ms", fault)
        self.assertEqual(set(fault), {"kind", "at_turn", "tool", "delay_ms", "error_code", "snr_db"})

    def test_an_overlap_without_its_fields_is_refused(self):
        from voice_harness.scenario_catalogue import _fault

        with self.assertRaises(ValueError):
            _fault({"kind": "caller_overlap", "at_turn": 1})

    def test_speech_onset_and_playback_mode_config(self):
        self.assertEqual(speech_onset_ms(bytes(4800) + tone()), 100)
        self.assertEqual(speech_onset_ms(bytes(480)), 0)
        # a breath or room murmur before the words does not start the clock (scottish_1 barge-in clip, 17 Dec)
        murmur = (np.sin(np.arange(24000) / 7) * 700).astype(np.int16).tobytes()  # 1 s, peaks above the 500 floor
        self.assertTrue(880 <= speech_onset_ms(murmur + tone()) <= 1000)  # at most 120 ms back into a lead-in
        self.assertNotIn("playback_mode", CallerConfig().model_dump())
        self.assertEqual(CallerConfig(playback_mode="realtime").model_dump()["playback_mode"], "realtime")
        with self.assertRaises(ValueError):
            CallerConfig(mode="live_ai", playback_mode="realtime")

    def test_overlap_disposition_without_a_record_is_not_exercised(self):
        [entry] = classify([{"kind": "caller_overlap", "at_turn": 2}], [])
        self.assertEqual((entry["disposition"], entry["reason_codes"]), ("not_exercised", ["OVERLAP_NOT_RECORDED"]))


if __name__ == "__main__":
    unittest.main()
