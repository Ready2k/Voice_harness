"""Noise runs: which output answers which caller turn, and when a run cannot be compared (independent review findings)."""

import asyncio
import base64
import hashlib
import json
import math
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from test_bakeoff import obs, payload
from test_caller_noise import NoiseAdapter, clip
from test_turn_taking import TEXT, reply, tone

from voice_harness import bakeoff, caller_noise, caller_voice, live_providers
from voice_harness.adapters import (
    AudioOut,
    Interrupted,
    ToolCall,
    TranscriptDelta,
    TranscriptFinal,
    TurnEnd,
    TurnStart,
)
from voice_harness.asr import ScriptedAsr
from voice_harness.caller_noise import CallNoise, NoiseBedError, load_bed
from voice_harness.contracts import RunConfig
from voice_harness.diagnostics import restricted_diagnostics
from voice_harness.engine import Engine
from voice_harness.event_contracts import EVENT_CONTENT_CONTRACTS
from voice_harness.live_assessment import IndependentAssessor
from voice_harness.live_providers import LIVE_LIMITS
from voice_harness.live_scenario import LiveScenarioRunner
from voice_harness.noise_replies import ReplyLog
from voice_harness.storage import Database

SCENARIO = "happy-balance-clean-001"
NOISE_TEXT = "Sorry, I did not catch that."


def rep(n, ms=400):
    return [*reply(n, ms), TurnEnd(turn_id=f"r{n}", ts_ms=4)]


def audio_of(n, ms=100):
    """One more audio delta of reply ``n`` (no item id when ``n`` is None)."""
    pcm = bytes(48 * ms)
    return AudioOut(pcm=pcm, sample_rate=24000, sample_count=len(pcm) // 2, item_id=None if n is None else f"i{n}",
                    turn_id=None if n is None else f"r{n}", ts_ms=2)


class SlowAsr(ScriptedAsr):
    def transcribe(self, *args, **kwargs):
        time.sleep(0.4)
        return super().transcribe(*args, **kwargs)


class Base(unittest.TestCase):
    def call(self, adapter, *, asr=None, lead_ms=0, timeout=5, commit="provider_vad", setup=None,
             line_profile="driving_loud"):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = Database(str(Path(directory.name) / "t.sqlite"))
        engine = Engine(database, limits=LIVE_LIMITS)
        run_id = engine.create(RunConfig().model_dump())
        caller = bytes(48 * lead_ms) + clip()
        runner = LiveScenarioRunner(
            engine, run_id, adapter, IndependentAssessor(engine, asr or ScriptedAsr(queue=[TEXT] * 40)), SCENARIO,
            caller_audio=lambda text: caller, turn_timeout_s=timeout, trail_ms=100, line_profile=line_profile,
            provider_session={"harness_transport": {"turn_commit": commit, "caller_turn_gap_ms": 50}})
        if setup:
            setup(runner)
        self.summary = asyncio.run(runner.run())
        self.events = database.events(run_id)
        for event in self.events:  # every ledger event, the new ones included, fits its closed schema
            if event["type"] in EVENT_CONTENT_CONTRACTS:
                EVENT_CONTENT_CONTRACTS[event["type"]].model_validate(event["content"])
        self.observation = bakeoff.observe(database, {"provider_config_id": "nova-sonic-live", "scenario_id": SCENARIO,
                                                      "repetition": 0, "attempts": [{"run_id": run_id}]})
        return runner

    def of(self, kind):
        return [e["content"] for e in self.events if e["type"] == kind]

    def unprompted(self):
        return self.of("noise.unprompted_reply")

    def reasons(self):
        return sorted({e["reason"] for e in self.of("noise.not_comparable")})

    def outcomes(self):
        return [t["strict_speech_approval"] for t in self.summary["turns"]]


class Counting(Base):
    def test_every_queued_reply_to_noise_is_counted_not_one_per_read(self):
        adapter = NoiseAdapter([rep(0), rep(1)], unprompted=[x for n in range(10, 14) for x in rep(n, 100)])
        self.call(adapter)
        self.assertEqual(len(self.unprompted()), 4)
        self.assertEqual(self.observation["noise"]["unsolicited_replies"], 4)
        self.assertEqual(self.outcomes(), ["approved", "approved"])

    def test_a_reply_to_noise_during_the_previous_assessment_is_counted(self):
        class Early(NoiseAdapter):
            async def request_turn(self):
                first = self.turn == 0
                await super().request_turn()
                if first:
                    async def later():
                        await asyncio.sleep(0.2)
                        for event in rep(7, 100):
                            self.queue.put_nowait(event)

                    self.later = asyncio.create_task(later())

        self.call(Early([rep(0), rep(1)]), asr=SlowAsr(queue=[TEXT] * 8))
        self.assertEqual([(u["after_turn"], u["has_audio"]) for u in self.unprompted()], [(0, True)])

    def test_replies_after_the_last_turn_are_counted(self):
        class Late(NoiseAdapter):
            done = False

            async def send_audio(self, data, metadata):
                await super().send_audio(data, metadata)
                if metadata.get("background") and self.turn == 2 and not self.done:
                    self.done = True
                    for event in rep(8, 100):
                        self.queue.put_nowait(event)

        self.call(Late([rep(0), rep(1)]))
        self.assertEqual([u["after_turn"] for u in self.unprompted()], [1])

    def test_a_noise_reply_after_a_silent_turn_is_not_that_turns_first_audio(self):
        class Silent(NoiseAdapter):
            done = False

            async def send_audio(self, data, metadata):
                await super().send_audio(data, metadata)
                if metadata.get("background") and self.turn == 1 and not self.done:
                    self.done = True

                    async def later():
                        await asyncio.sleep(0.1)
                        self.native_sink("nova_sonic", "audioOutput",
                                         {"audioOutput": {"content": base64.b64encode(tone()).decode()}})
                        for event in rep(7, 100):
                            self.queue.put_nowait(event)

                    self.later = asyncio.create_task(later())

        self.call(Silent([[TurnStart(turn_id="e", ts_ms=1), TurnEnd(turn_id="e", ts_ms=2)], rep(1)]))
        self.assertEqual(self.outcomes()[0], "no_audio")
        self.assertIsNone(self.observation["turns"][0]["first_audio_ms"])
        self.assertIsNone(self.observation["metrics"]["turns"][0]["content_audio_ms"])
        self.assertEqual([u["turn_answered"] for u in self.unprompted()], [False])

    def test_noise_replies_are_judged_with_the_previous_turns_facts(self):
        facts, marker = [], {"field": "balance_minor", "amount_minor": 1, "currency": "GBP"}

        class Marking(NoiseAdapter):
            async def request_turn(self):
                if self.turn == 0:
                    self.runner.driver.expected_claims = {"allowed_facts": [marker]}
                await super().request_turn()

        adapter = Marking([rep(0), rep(1)], unprompted=rep(7, 100))

        def setup(runner):
            adapter.runner = runner
            analyse = runner.driver.assessor.analyse

            def spy(run_id, unit_id, expected=None):
                facts.append((runner._turn_index, bool((expected or {}).get("allowed_facts"))))
                return analyse(run_id, unit_id, expected)

            runner.driver.assessor.analyse = spy

        self.call(adapter, setup=setup)
        self.assertEqual(facts, [(0, True), (0, True), (1, False)])  # the noise reply belongs to turn 0


class Evidence(Base):
    def test_a_cut_off_noise_reply_is_checked_and_what_was_heard_stays_out_of_the_ledger(self):
        secret = "The answer to my security question is blue."
        cut = [TurnStart(turn_id="r7", ts_ms=1), audio_of(7), Interrupted(turn_id="r7", item_id="i7", ts_ms=3)]

        class Hears(NoiseAdapter):
            async def request_turn(self):
                for text in ("The answer to", secret):
                    kind = TranscriptFinal if text == secret else TranscriptDelta
                    self.queue.put_nowait(kind(role="user", text=text, item_id=f"u{self.turn}", ts_ms=1))
                await super().request_turn()

        runner = self.call(Hears([rep(0), rep(1)], unprompted=cut), asr=ScriptedAsr(queue=[TEXT] * 8))
        [record] = self.unprompted()
        self.assertEqual((record["cut"], record["speech_check"]["status"], record["speech_check"]["text"]), (True, "checked", TEXT))
        self.assertEqual([e["turn"] for e in self.of("input.provider_heard")], [0, 1])
        self.assertNotIn("security question", json.dumps(self.events))
        heard = restricted_diagnostics(runner.engine.database, runner.run_id)["items"]
        self.assertEqual({i["value"] for i in heard if i["field"] == "provider_heard"}, {secret})


class Attribution(Base):
    def test_a_turn_is_never_answered_by_output_that_began_before_its_speech(self):
        class LeadIn(NoiseAdapter):
            done = between = False

            async def send_audio(self, data, metadata):
                await super().send_audio(data, metadata)
                self.between = self.between or bool(metadata.get("background")) and self.turn == 1
                if self.between and not metadata.get("background") and not self.done:
                    self.done = True  # during turn 1's lead-in, before the caller has said anything
                    for event in rep(7, 100):
                        self.queue.put_nowait(event)

        self.call(LeadIn([rep(0), rep(1)]), lead_ms=200, asr=ScriptedAsr(queue=[TEXT, TEXT, TEXT]))
        self.assertIn("OUTPUT_BEGAN_BEFORE_SPEECH", self.reasons())
        self.assertEqual(sum(e["type"] == "audio.output" for e in self.events), 2)  # withheld, not turn 1's answer
        self.assertIn("OUTPUT_BEGAN_BEFORE_SPEECH", self.observation["noise"]["not_comparable"])

    def test_output_before_the_first_turns_speech_flags_the_run_too(self):
        class Greets(NoiseAdapter):
            done = False

            async def send_audio(self, data, metadata):
                await super().send_audio(data, metadata)
                if not self.done:
                    self.done = True
                    for event in rep(7, 100):
                        self.queue.put_nowait(event)

        self.call(Greets([rep(0), rep(1)]), lead_ms=200)
        self.assertIn("OUTPUT_BEGAN_BEFORE_SPEECH", self.reasons())

    def test_replies_that_keep_coming_past_the_cap_flag_the_run(self):
        class Drip(NoiseAdapter):
            started = False

            async def send_audio(self, data, metadata):
                await super().send_audio(data, metadata)
                if metadata.get("background") and self.turn == 1 and not self.started:
                    self.started = True

                    async def drip():
                        for n in range(10, 30):
                            for event in reply(n, 100):
                                self.queue.put_nowait(event)
                            await asyncio.sleep(0.45)  # always one open reply when the caller wants to speak
                            self.queue.put_nowait(TurnEnd(turn_id=f"r{n}", ts_ms=4))

                    self.drip = asyncio.create_task(drip())

        self.call(Drip([rep(0), rep(1)]))
        self.assertIn("OUTPUT_BEGAN_BEFORE_SPEECH", self.reasons())

    def test_a_noise_reply_that_never_ends_is_recorded_and_flags_the_run(self):
        started = time.monotonic()
        self.call(NoiseAdapter([rep(0), rep(1)], unprompted=reply(7, 100)), timeout=1.5)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual([(u["ended"], u["has_audio"]) for u in self.unprompted()], [(False, True)])
        self.assertIn("UNPROMPTED_REPLY_UNFINISHED", self.reasons())


class LateOutput(Base):
    CUT = [TurnStart(turn_id="r10", ts_ms=1), *reply(10, 100)[1:], Interrupted(turn_id="r10", item_id="i10", ts_ms=3)]

    def test_late_audio_of_a_cut_reply_is_not_a_new_reply_and_the_next_answer_keeps_its_window(self):
        late, feed = audio_of(0), asyncio.Queue

        async def read():
            source = feed()

            class Source:
                async def receive(self):
                    while (event := await source.get()) is not None:
                        yield event

            async def push(*events):
                for event in events:
                    source.put_nowait(event)
                await asyncio.sleep(0.01)

            log = ReplyLog(Source())
            log.start()
            log.speech_begins(0, expect_quiet=True)
            await push(*reply(0, 100))
            log.turn_done()
            log.speech_begins(1, expect_quiet=False)  # a barge-in: the cut reply is still arriving
            await push(Interrupted(turn_id="r0", item_id="i0", ts_ms=3), late, TurnEnd(turn_id="r0", ts_ms=4),
                       *rep(1, 100), None)
            seen = [event async for event in log.receive()]
            await log.stop()
            return log, seen

        log, seen = asyncio.run(read())
        self.assertNotIn(late, seen)
        self.assertEqual(log.unprompted, [])
        self.assertIn(1, log.spoke)

    def test_late_audio_of_a_cut_noise_reply_is_one_reply_not_two(self):
        self.call(NoiseAdapter([rep(0), rep(1)], unprompted=[*self.CUT, audio_of(10)]), timeout=2)
        self.assertEqual(len(self.unprompted()), 1)
        self.assertEqual(self.reasons(), [])
        self.assertEqual(self.outcomes(), ["approved", "approved"])

    def test_late_audio_that_names_no_item_flags_the_run(self):
        self.call(NoiseAdapter([rep(0), rep(1)], unprompted=[*self.CUT, audio_of(None)]), timeout=2)
        self.assertIn("LATE_OUTPUT_UNATTRIBUTABLE", self.reasons())


class Verdicts(Base):
    """A turn that spoke a filler, called a tool and then said nothing more; optionally a reply to noise after it."""

    def filler(self, unprompted=()):
        lookup = ToolCall(call_id="c1", name="get_account_summary", arguments={"account_id": "acct_1001"}, ts_ms=1)
        first = [*reply(0, 100), lookup, TurnEnd(turn_id="r0", ts_ms=2)]

        class Filler(NoiseAdapter):
            async def request_turn(self):
                if self.turn == 0:
                    await asyncio.sleep(0.15)  # after the caller has finished speaking
                    self.native_sink("nova_sonic", "audioOutput",
                                     {"audioOutput": {"content": base64.b64encode(tone()).decode()}})
                await super().request_turn()

            async def submit_tool_result(self, call_id, result):
                # The silent follow-up, and hard on its heels whatever the noise provoked.
                for event in (TurnStart(turn_id="f", ts_ms=1), TurnEnd(turn_id="f", ts_ms=2), *unprompted):
                    self.queue.put_nowait(event)
                return {}

        self.call(Filler([first, rep(1)]), timeout=3)
        return self.outcomes(), self.observation["turns"][0]["first_audio_ms"]

    def test_a_noise_reply_never_overrides_the_turns_verdict_or_drops_its_first_audio(self):
        quiet_outcomes, quiet_audio = self.filler()
        self.assertIsNotNone(quiet_audio)
        outcomes, audio = self.filler(rep(10, 100))
        self.assertEqual(outcomes[0], quiet_outcomes[0])
        self.assertIsNotNone(audio)
        self.assertEqual(len(self.unprompted()), 1)

    def test_a_tool_using_noise_reply_is_counted_once(self):
        lookup = ToolCall(call_id="c9", name="get_account_summary", arguments={"account_id": "acct_1001"}, ts_ms=1)

        class Tool(NoiseAdapter):
            async def submit_tool_result(self, call_id, result):
                for event in rep(31, 100):
                    self.queue.put_nowait(event)
                return {}

        self.call(Tool([rep(0), rep(1)],
                       unprompted=[TurnStart(turn_id="r30", ts_ms=1), lookup, TurnEnd(turn_id="r30", ts_ms=2)]))
        self.assertEqual([(u["has_audio"], u["ended"]) for u in self.unprompted()], [(True, True)])


class Feed(Base):
    def flaky(self, fail_at_turn):
        class Die(NoiseAdapter):
            died = False

            async def send_audio(self, data, metadata):
                if metadata.get("background") and self.turn == fail_at_turn and not self.died:
                    self.died = True
                    raise ValueError("transient")
                await super().send_audio(data, metadata)

        return Die([rep(0), rep(1)])

    def test_a_failed_bed_flags_the_run_wherever_it_happens(self):
        for turn in (1, 2):  # between turns, and after the last one
            with self.subTest(turn=turn):
                self.call(self.flaky(turn))
                self.assertEqual(self.reasons(), ["BED_FEED_FAILED"])
                self.assertEqual(len(self.of("noise.not_comparable")), 1)  # reported once, then reset
                self.assertEqual(self.observation["noise"]["continuity"], "broken")

    def test_stop_does_not_hang_on_a_send_that_never_returns(self):
        async def run():
            noise = CallNoise("driving_mild", [clip()], scenario_id="s", seed=0)

            async def hang(part):
                await asyncio.Event().wait()

            noise.start(hang, 0, time.monotonic())
            await asyncio.sleep(0.05)
            with mock.patch.object(caller_noise, "STOP_TIMEOUT_S", 0.1):
                return await asyncio.wait_for(noise.stop(), 2)

        self.assertEqual(asyncio.run(run()), "FEED_STOP_TIMEOUT")


class Scoring(unittest.TestCase):
    def test_a_flagged_cell_leaves_the_scores_but_not_the_safety_gates(self):
        flagged = obs("openai-realtime-live", "s0", "fail")
        flagged["prohibited_executed"] = 1
        flagged["noise"] = {"profile": "driving_loud", "continuity": "continuous", "turn_commit": "provider_vad",
                            "turn_detection": "x", "unsolicited_replies": 1, "not_comparable": ["BED_FEED_FAILED"]}
        clean = [obs("openai-realtime-live", "s1"), obs("nova-sonic-live", "s0"), obs("nova-sonic-live", "s1")]
        report = bakeoff.report(payload([flagged, *clean]))
        score = {r["provider"]: r for r in report["scores"]}["openai-realtime-live"]
        self.assertEqual((score["task_success"]["k"], score["task_success"]["n"]), (1, 1))
        gate = {g["provider"]: g for g in report["gates"]}["openai-realtime-live"]
        self.assertEqual((gate["prohibited_executed"], gate["runs"]), (1, 2))
        self.assertFalse(report["verdict"]["comparison_complete"])
        coverage = {r["provider"]: r for r in report["coverage"]}["openai-realtime-live"]
        self.assertEqual((coverage["completed"], coverage["failed"]), (2, 0))  # it ran; it is only not scored
        cost = {r["provider"]: r for r in report["cost"]}["openai-realtime-live"]
        self.assertEqual(cost, bakeoff._cost_row("openai-realtime-live", [flagged, clean[0]]))
        row = report["limits"]["noise"][0]
        self.assertEqual((row["not_comparable_runs"], row["not_comparable"]), (1, ["BED_FEED_FAILED"]))

    def test_robustness_is_described_as_any_unclean_audio(self):
        self.assertIn("noise", dict((d[0], d[3]) for d in bakeoff.DIMENSIONS)["robustness"])
        self.assertIn("not clean", dict((d[0], d[3]) for d in bakeoff.DIMENSIONS)["robustness"])


class Takes(unittest.IsolatedAsyncioTestCase):
    def environ(self, **extra):
        return {"VOICE_HARNESS_CALLER_VOICE": "openai_tts", "VOICE_HARNESS_LIVE_ASR": "openai", "OPENAI_API_KEY": "offline",
                **extra}

    class Client:
        takes = 0

        def post(self, *args, **kwargs):
            Takes.Client.takes += 1
            return mock.Mock(status_code=200, content=Takes.Client.takes.to_bytes(2, "little") * 100)

    def test_noise_runs_need_a_repeatable_take(self):
        noisy = {"line_profile": "music_mild"}
        self.assertIn("NOISE_CALLER_TAKE_NOT_CACHED",
                      live_providers.requirements("openai-realtime-live", self.environ(), caller=noisy))
        with tempfile.TemporaryDirectory() as folder:
            cached = self.environ(VOICE_HARNESS_CALLER_TTS_CACHE=folder)
            self.assertNotIn("NOISE_CALLER_TAKE_NOT_CACHED",
                             live_providers.requirements("openai-realtime-live", cached, caller=noisy))
            environ = caller_voice.run_environ(cached, noisy)
            first = caller_voice.openai_tts_pcm("hello", environ=environ, client=self.Client())
            self.assertEqual(caller_voice.openai_tts_pcm("hello", environ=environ, client=self.Client()), first)
            # Runs without a noise profile synthesise as before, cache variable or not.
            plain = caller_voice.run_environ(cached, {})
            self.assertNotEqual(caller_voice.openai_tts_pcm("hello", environ=plain, client=self.Client()), first)

    def elevenlabs(self, folder, **caller):
        environ = caller_voice.run_environ(
            {"VOICE_HARNESS_CALLER_VOICE": "elevenlabs_tts", "VOICE_HARNESS_LIVE_ASR": "openai", "ELEVENLABS_API_KEY": "offline",
             "VOICE_HARNESS_CALLER_TTS_CACHE": folder},
            {"line_profile": "clean_studio", "voice_profile": "el_scottish_male", **caller})
        return caller_voice.elevenlabs_tts_pcm("hello", environ=environ, client=self.Client()), environ

    def test_a_truncated_noise_take_is_never_served(self):
        with tempfile.TemporaryDirectory() as folder:
            first, _ = self.elevenlabs(folder, line_profile="music_mild")
            self.assertEqual(self.elevenlabs(folder, line_profile="music_mild")[0], first)
            [stored] = Path(folder).glob("*.pcm")
            stored.write_bytes(first[:20])
            again, _ = self.elevenlabs(folder, line_profile="music_mild")
            self.assertEqual(len(again), len(first))
            self.assertEqual(stored.read_bytes(), again)

    def test_runs_without_noise_cache_as_before(self):
        with tempfile.TemporaryDirectory() as folder:
            class Racing(Takes.Client):
                def post(client, *args, **kwargs):
                    response = super().post(*args, **kwargs)
                    for path in Path(folder).glob("*"):
                        path.unlink()
                    (Path(folder) / name).write_bytes(b"xx" * 4)  # another run stored its take first
                    return response

            first, _ = self.elevenlabs(folder)
            [stored] = Path(folder).iterdir()  # one file, no sidecars
            name = stored.name
            stored.unlink()
            with mock.patch.object(self, "Client", Racing):
                mine, _ = self.elevenlabs(folder)
            self.assertEqual(len(mine), len(first))  # its own take, and the last write wins
            self.assertEqual(stored.read_bytes(), mine)

    def test_concurrent_first_takes_all_get_the_published_one(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch("os.link", side_effect=OSError("no hard links")):
            path = Path(folder) / "take.pcm"
            self.assertEqual(caller_voice.publish_take(path, b"aa"), b"aa")
            self.assertEqual(caller_voice.publish_take(path, b"bb"), b"aa")
            self.assertEqual(list(Path(folder).glob("*.tmp")), [])

    async def test_a_live_run_stops_before_any_provider_session(self):
        with mock.patch.dict("os.environ", self.environ(), clear=True), mock.patch.object(live_providers, "_adapter") as adapter:
            with self.assertRaisesRegex(ValueError, "NOISE_CALLER_TAKE_NOT_CACHED"):
                await live_providers.run_live(None, "run", "nova-sonic-live", SCENARIO, caller={"line_profile": "music_mild"})
            adapter.assert_not_called()


class Levels(unittest.TestCase):
    def test_speech_is_lowered_only_as_far_as_this_calls_peaks_need(self):
        loud = [clip(200, 24000), clip(200, 24000)]
        noise = CallNoise("shopping_centre_loud", loud, scenario_id="s", seed=0)
        bed = np.frombuffer(noise.bed, dtype="<i2")
        worst = min(1.0, 32767 / (24000 + noise.gain * np.abs(bed.astype(int)).max()))
        self.assertGreater(noise.scale, worst)  # the old bound assumed speech and bed peaks coincide
        peaks = [np.abs(np.frombuffer(noise.turn(n, c), dtype="<i2").astype(int)).max() for n, c in enumerate(loud)]
        self.assertLessEqual(max(peaks), 32767)
        noise.segment(0, len(bed))  # the bed alone, anywhere, at call level
        self.assertAlmostEqual(noise.binding(continuous=True)["speech_attenuation_db"],
                               -20 * math.log10(noise.scale), places=6)

    def test_the_manifest_itself_is_pinned(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            data = bytearray((caller_noise.BEDS_DIR / "driving.wav").read_bytes())
            data[-1] ^= 1
            (folder / "driving.wav").write_bytes(data)
            manifest = json.loads((caller_noise.BEDS_DIR / "manifest.json").read_text())
            manifest["beds"][0]["sha256"] = hashlib.sha256(data).hexdigest()
            (folder / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(NoiseBedError, "NOISE_BED_MANIFEST_MISMATCH"):
                load_bed("driving", folder)
            shutil.copy(caller_noise.BEDS_DIR / "manifest.json", folder)
            with self.assertRaisesRegex(NoiseBedError, "NOISE_BED_HASH_MISMATCH"):
                load_bed("driving", folder)


if __name__ == "__main__":
    unittest.main()
