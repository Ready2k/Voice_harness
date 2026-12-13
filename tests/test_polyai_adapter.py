"""PolyAI Dialog-RSN-1 adapter: offline fake server checks of what differs from OpenAI Realtime, plus registration."""
import asyncio
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import websockets

from voice_harness import live_providers
from voice_harness.adapters import AudioOut, ToolCall, TranscriptFinal, TurnEnd, Usage
from voice_harness.adapters.openai_realtime import OpenAIRealtimeAdapter
from voice_harness.adapters.polyai_realtime import DEFAULT_URL, PolyAIRealtimeAdapter, key_from_env

KEY = "poly-test-key-not-real"
TOOL = {"name": "get_account_summary", "description": "d",
        "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}}}}


class FakePoly:
    """Answers like Dialog-RSN-1: session.created on connect, session.updated echo, one spoken reply per response."""

    def __init__(self):
        self.received, self.headers, self.path = [], None, None

    async def handler(self, ws):
        self.headers, self.path = dict(ws.request.headers), ws.request.path
        await ws.send(json.dumps({"type": "session.created", "session": {"poly_session_id": "sess_1", "model": "dialog-rsn-1.1"}}))
        async for raw in ws:
            ev = json.loads(raw)
            self.received.append(ev)
            if ev["type"] == "session.update":
                await ws.send(json.dumps({"type": "session.updated", "session": {**ev["session"], "poly_session_id": "sess_1",
                                                                                 "model": "dialog-rsn-1.1"}}))
            elif ev["type"] == "response.create":
                for out in ({"type": "response.created", "response": {"id": "resp_1"}},
                            {"type": "response.output_item.added", "item": {"id": "item_1", "type": "message", "role": "assistant"}},
                            {"type": "response.output_audio.delta", "item_id": "item_1", "delta": base64.b64encode(bytes(960)).decode()},
                            {"type": "response.output_audio_transcript.done", "item_id": "item_1", "transcript": "Hello."},
                            {"type": "response.function_call_arguments.done", "call_id": "call_1", "name": TOOL["name"],
                             "arguments": json.dumps({"account_id": "acct_1001"})},
                            {"type": "response.done", "response": {"id": "resp_1", "status": "completed",
                                                                   "usage": {"input_tokens": 12, "output_tokens": 5}}}):
                    await ws.send(json.dumps(out))

    def sent(self, etype):
        return [e for e in self.received if e["type"] == etype]


class PolyAIAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakePoly()
        self.server = await websockets.serve(self.fake.handler, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/v1/realtime"

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def open(self, **config):
        adapter = PolyAIRealtimeAdapter(api_key=KEY, url=self.url)
        self.addAsyncCleanup(adapter.close, "test_done")
        receipt = await asyncio.wait_for(adapter.open_session({"instructions": "Be brief.", "tools": [TOOL], **config}), 5)
        return adapter, receipt

    async def test_connects_with_the_api_key_header_and_no_model_query(self):
        _, receipt = await self.open()
        self.assertEqual(self.fake.headers.get("x-api-key"), KEY)
        self.assertNotIn("authorization", {k.lower() for k in self.fake.headers})
        self.assertEqual(self.fake.path, "/v1/realtime")
        self.assertEqual((receipt["model_id"], receipt["provider_session_id"]), ("dialog-rsn-1.1", "sess_1"))

    async def test_session_sends_only_fields_the_service_reads(self):
        await self.open(turn_detection={"type": "server_vad", "interrupt_response": True, "create_response": True,
                                        "silence_duration_ms": 700, "threshold": 0.8})
        session = self.fake.sent("session.update")[0]["session"]
        self.assertNotIn("model", session)
        self.assertNotIn("transcription", session["audio"]["input"])
        self.assertNotIn("voice", session["audio"]["output"])  # unset: the deployment's default voice
        self.assertEqual(session["audio"]["input"]["turn_detection"], {"type": "server_vad", "create_response": True})
        self.assertEqual((session["tool_choice"], session["tools"][0]["name"]), ("auto", TOOL["name"]))
        self.assertEqual(session["output_modalities"], ["audio"])

    async def test_manual_turns_are_push_to_talk(self):
        adapter, _ = await self.open(turn_detection="manual")
        self.assertIsNone(self.fake.sent("session.update")[0]["session"]["audio"]["input"]["turn_detection"])
        await adapter.send_audio(bytes(960), {"sample_count": 480, "sample_rate": 24000})
        await adapter.request_turn()
        events = []
        async for ev in adapter.receive():
            events.append(ev)
            if isinstance(ev, TurnEnd):
                break
        self.assertEqual([e["type"] for e in self.fake.received[1:]],
                         ["input_audio_buffer.append", "input_audio_buffer.commit", "response.create"])
        kinds = {type(e) for e in events}
        self.assertTrue({AudioOut, TranscriptFinal, ToolCall, TurnEnd} <= kinds)

    async def test_a_cartesia_voice_id_is_passed_through(self):
        await self.open(voice="a0e99841-438c-4a64-b679-ae501e7d6091")
        self.assertEqual(self.fake.sent("session.update")[0]["session"]["audio"]["output"]["voice"],
                         "a0e99841-438c-4a64-b679-ae501e7d6091")


    async def test_connected_time_is_handed_over_once_at_close(self):
        adapter, _ = await self.open()
        seen = []
        adapter.usage_sink = seen.append
        await asyncio.sleep(0.15)
        await adapter.close("done")
        await adapter.close("again")
        self.assertEqual(len(seen), 1)
        self.assertGreaterEqual(seen[0].raw["connected_seconds"], 0.15)

    async def test_connected_time_stops_when_the_server_drops_the_session(self):
        adapter, _ = await self.open()
        seen = []
        adapter.usage_sink = seen.append
        self.server.close()
        await asyncio.wait_for(adapter._reader, 5)
        await asyncio.sleep(0.5)
        await adapter.close("done")
        self.assertLess(seen[0].raw["connected_seconds"], 0.4)

    async def test_without_a_sink_connected_time_precedes_the_end_of_the_stream(self):
        adapter, _ = await self.open()
        await adapter.close("done")
        events = [ev async for ev in adapter.receive()]
        self.assertIsInstance(events[-1], Usage)
        self.assertIn("connected_seconds", events[-1].raw)


class OpenAIUnchanged(unittest.TestCase):
    def test_openai_adapter_still_sends_its_own_url_auth_and_session(self):
        adapter = OpenAIRealtimeAdapter(api_key="k", url="wss://example.test/v1/realtime")
        self.assertEqual(adapter._connect_url("gpt-realtime-2.1"), "wss://example.test/v1/realtime?model=gpt-realtime-2.1")
        self.assertEqual(adapter._auth_headers(), {"Authorization": "Bearer k"})
        session = adapter._session({}, None, "gpt-realtime-2.1")
        self.assertEqual((session["model"], session["audio"]["output"]["voice"],
                          session["audio"]["input"]["transcription"]["model"]), ("gpt-realtime-2.1", "marin", "gpt-4o-transcribe"))


class Registration(unittest.TestCase):
    LIVE = {"VOICE_HARNESS_LIVE_ASR": "openai", "OPENAI_API_KEY": "k"}

    def test_key_names_and_default_host(self):
        self.assertEqual(DEFAULT_URL, "wss://api.studio.poly.ai/v1/realtime")
        for name in ("POLYAI_API_KEY", "POLY_API_KEY", "polyai"):
            self.assertEqual(key_from_env({name: KEY}), KEY)
        self.assertIsNone(key_from_env({}))

    def test_availability_reports_a_missing_key_without_revealing_one(self):
        with mock.patch("voice_harness.caller_voice.available", lambda environ=None: (True, None)):
            self.assertEqual(live_providers.availability("polyai-live", self.LIVE), (False, "NO_POLYAI_API_KEY"))
            self.assertEqual(live_providers.availability("polyai-live", {**self.LIVE, "polyai": KEY}), (True, None))
            self.assertNotIn(KEY, json.dumps(live_providers.requirements("polyai-live", {**self.LIVE, "polyai": KEY})))

    def test_close_time_usage_reaches_the_recorder(self):
        self.assertIn("polyai-live", live_providers.CLOSE_TIME_USAGE)

    def test_transport_matches_openai_realtime(self):
        adapter, config = live_providers._adapter("polyai-live")
        self.assertIsInstance(adapter, PolyAIRealtimeAdapter)
        fixed = live_providers.configure_transport("polyai-live", dict(config), "fixed")
        self.assertEqual((fixed["turn_detection"], fixed["turn_commit"], fixed["client_truncation"]), ("manual", "explicit", True))
        mic = dict(config)
        self.assertEqual(live_providers.configure_transport("polyai-live", mic, "human_microphone")["turn_detection"], "server_vad")
        self.assertEqual(mic["turn_detection"], "server_vad")  # no MIC_VAD timing: the service ignores it

    def test_registered_everywhere_a_provider_is_listed(self):
        from voice_harness import (
            bakeoff,
            bakeoff_metrics,
            contracts,
            coverage,
            target_prompts,
            telephone_providers,
        )
        self.assertEqual(live_providers.TESTED_MODELS["polyai-live"]["model_id"], "dialog-rsn-1.1")
        self.assertIn("polyai-live", bakeoff.NAMES)
        self.assertIn("polyai-live", telephone_providers.LABELS)
        self.assertIn("polyai-live", bakeoff_metrics.SPEECH_END_SIGNALS)
        self.assertIn("polyai_dialog_rsn", coverage.FAMILIES)
        self.assertIn("polyai-live", json.dumps(contracts.RunConfig.model_json_schema()))
        self.assertEqual(bakeoff.BakeoffRequest(name="pair", provider_config_ids=["openai-realtime-live", "polyai-live"])
                         .provider_config_ids[1], "polyai-live")
        self.assertIn("wait for them to finish", target_prompts.instructions("advanced-v1", "polyai-live"))

    def test_without_a_capability_report_it_is_implemented_but_diagnostic(self):
        from voice_harness import coverage

        with tempfile.TemporaryDirectory() as empty, mock.patch.object(coverage, "DEFAULT_REPORT_DIR", Path(empty)):
            entry = next(c for c in coverage.build_registry() if c.provider_family == "polyai_dialog_rsn")
            binding = live_providers.capability_binding("polyai-live")
        self.assertEqual((entry.coverage_state, entry.reason_codes), ("implemented_but_unverified", ("NO_CAPABILITY_REPORT",)))
        self.assertEqual((binding["capability_status"], binding["capability_report_id"]), ("diagnostic_unverified", None))

    def test_conformance_driver_runs_the_polyai_adapter(self):
        from voice_harness.adapters.polyai_realtime import conformance_factory

        self.assertIsInstance(conformance_factory()[0], PolyAIRealtimeAdapter)


if __name__ == "__main__":
    unittest.main()
