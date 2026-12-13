"""PolyAI capability probe and report: the whole probe runs offline against a scripted server, then the report is built."""
import base64
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import websockets

from voice_harness.coverage import build_registry
from voice_harness.polyai_report import build_report, load

KEY = "poly-test-key-not-real"
PROBE = Path(__file__).resolve().parents[1] / "scripts" / "probe" / "polyai_probe.py"
USAGE = {"input_tokens": 1100, "output_tokens": 20, "total_tokens": 1120,
         "input_token_details": {"text_tokens": 1000, "audio_tokens": 100, "cached_tokens": 600}}


class FakePoly:
    """Documented Dialog-RSN-1 behaviour; ``truncate_ok=False`` refuses truncation, ``silent`` never answers a turn."""

    def __init__(self, truncate_ok=True, silent=False):
        self.truncate_ok, self.silent = truncate_ok, silent

    async def handler(self, ws):
        async def send(etype, **kw):
            await ws.send(json.dumps({"type": etype, **kw}))

        async def finish(status):
            nonlocal open_item
            open_item = None
            await send("response.done", response={"status": status, "usage": USAGE})

        session = {"model": "dialog-rsn-1.1", "type": "realtime", "poly_session_id": "sess_1"}
        fmt, vad, heard, text, n, open_item = None, None, False, "", 0, None
        await send("session.created", session=session)
        async for raw in ws:
            ev = json.loads(raw)
            kind = ev["type"]
            if kind == "session.update":
                new = ev["session"]
                audio_in = (new.get("audio") or {}).get("input") or {}
                if any(t["type"] != "function" for t in new.get("tools", [])):
                    await send("error", error={"code": "unsupported_parameter", "param": "tools[0].type"})
                    continue
                if (audio_in.get("turn_detection") or {}).get("interrupt_response") is False:
                    await send("error", error={"code": "unsupported_parameter", "param": "audio.input.turn_detection.interrupt_response"})
                    continue
                fmt, vad, heard = audio_in.get("format") or fmt, audio_in.get("turn_detection"), False
                await send("session.updated", session={**session, "audio": {"input": {"format": fmt}, "output": {"format": fmt}}})
            elif kind == "conversation.item.create":
                item = ev["item"]
                text = item["output"] if item["type"] == "function_call_output" else item["content"][0]["text"]
                await send("conversation.item.added", item=item)
            elif kind == "input_audio_buffer.append" and vad and not heard:
                heard = True
                await send("input_audio_buffer.speech_started", item_id="user_vad")
                if open_item:
                    await finish("cancelled")
                elif vad["create_response"]:
                    await send("input_audio_buffer.speech_stopped", item_id="user_vad")
                    await send("response.created", response={"id": "resp_vad"})
                    await finish("completed")
            elif kind == "input_audio_buffer.commit":
                await send("input_audio_buffer.committed", item_id="user_1")
                await send("conversation.item.input_audio_transcription.completed", item_id="user_1",
                           transcript="Hello, what can you help me with today?", usage={"type": "duration", "seconds": 2})
            elif kind == "response.create" and not self.silent:
                n += 1
                item_id = f"item_{n}"
                await send("response.created", response={"id": f"resp_{n}"})
                if "nickname on" in text:
                    await send("response.function_call_arguments.done", call_id="call_1", name="get_account_summary", arguments='{"account_id": "ACC-001"}')
                    await finish("completed")
                    continue
                await send("response.output_audio.delta", item_id=item_id, delta=base64.b64encode(bytes(72000)).decode())
                if "savings" in text:
                    open_item = item_id
                    continue
                await send("response.output_audio_transcript.done", item_id=item_id, transcript="The nickname is Heliotrope.")
                await finish("completed")
            elif kind == "response.cancel" and open_item:
                await finish("cancelled")
            elif kind == "conversation.item.truncate":
                if self.truncate_ok:
                    await send("conversation.item.truncated", item_id=ev["item_id"], audio_end_ms=ev["audio_end_ms"])
                else:
                    await send("error", error={"code": "item_not_found", "param": "item_id"})
            elif kind == "conversation.item.retrieve":
                await send("conversation.item.retrieved", item={"id": ev["item_id"], "content": [{"transcript": "One. Two"}]})


@unittest.skipUnless(PROBE.exists(), "the probe script is not shipped into the test image")
class PolyAIProbeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        spec = importlib.util.spec_from_file_location("polyai_probe", PROBE)
        self.probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.probe)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    async def run_probe(self, max_seconds=30, **fake):
        async with websockets.serve(FakePoly(**fake).handler, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
            with mock.patch.dict(os.environ, {"POLYAI_REALTIME_URL": url, "POLYAI_API_KEY": KEY}), contextlib.redirect_stdout(io.StringIO()):
                code = await self.probe.main(True, max_seconds, self.out, lambda text, trail_ms: bytes(9600))
        [observations] = self.out.glob("polyai-observations-*.json")
        return code, observations

    async def test_a_full_probe_builds_a_report_that_coverage_accepts_with_ac09(self):
        code, observations = await self.run_probe()
        self.assertEqual(code, 0)
        report = load(str(observations), "cap_polyai_test")
        rows = {r.name: r for r in report.rows}
        self.assertEqual({n for n, r in rows.items() if r.status != "verified"}, {"reconnect_resume", "audio_alignment", "direct_mcp"})
        self.assertEqual((rows["reconnect_resume"].status, rows["direct_mcp"].status, rows["audio_alignment"].status),
                         ("unsupported", "unsupported", "unknown"))
        self.assertEqual((report.failed_closed(), report.returned_model_id, report.operator_terms_attestation), ([], "dialog-rsn-1.1", None))
        logged = {json.loads(x)["id"] for x in next(self.out.glob("*.jsonl")).read_text().splitlines()}
        self.assertTrue({i for r in report.rows for i in r.evidence.probe_event_ids} <= logged)

        (self.out / "polyai-capability-report.json").write_text(report.model_dump_json())

        def entry(now=None):
            return next(c for c in build_registry(self.out, self.out, now=now) if c.provider_family == "polyai_dialog_rsn")
        self.assertEqual(entry().reason_codes, ("AC09_NOT_PASSED",))
        ac09 = self.out / "polyai_dialog_rsn-ac09.json"
        ac09.write_text(json.dumps({"passed": True, "failures": [], "capability_report_id": "another_report"}))
        self.assertEqual(entry().reason_codes, ("AC09_NOT_PASSED",))
        ac09.write_text(json.dumps({"passed": True, "failures": [], "capability_report_id": report.report_id}))
        self.assertEqual((entry().coverage_state, entry().model_id), ("implemented_and_verified", "dialog-rsn-1.1"))
        self.assertEqual(entry(datetime.now(UTC) + timedelta(days=8)).reason_codes, ("REPORT_EXPIRED",))

    async def test_neither_the_key_nor_audio_is_written(self):
        await self.run_probe()
        written = "".join(p.read_text() for p in self.out.iterdir())
        self.assertNotIn(KEY, written)
        self.assertNotIn("A" * 200, written)  # the fake's audio is base64 silence

    async def test_a_refused_truncation_is_only_observed(self):
        _, observations = await self.run_probe(truncate_ok=False)
        row = next(r for r in load(str(observations), "r").rows if r.name == "cancel_truncate")
        self.assertEqual(row.status, "observed")
        self.assertTrue(any("item_not_found" in x for x in row.limitations))

    async def test_the_cap_stops_a_stalled_probe_and_the_report_fails_closed(self):
        code, observations = await self.run_probe(max_seconds=1.5, silent=True)
        report = load(str(observations), "r")
        self.assertEqual(code, 1)
        self.assertLess(json.loads(observations.read_text())["meta"]["connectedSeconds"], 5)
        self.assertEqual(set(report.failed_closed()), {"audio_in", "audio_out", "tool_arguments_and_results", "turn_signalling"})
        self.assertTrue(any("stopped early" in x for x in report.limitations))


class PolyAIReportTests(unittest.TestCase):
    def test_no_evidence_claims_nothing(self):
        report = build_report({"evidence": {}, "meta": {}, "flags": {"model": "dialog-rsn-1.1", "sdk": "x"}}, "r")
        self.assertEqual({r.status for r in report.rows}, {"unknown"})
        self.assertTrue(report.version_unresolved)


if __name__ == "__main__":
    unittest.main()
