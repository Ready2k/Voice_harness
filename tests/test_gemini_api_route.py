"""gemini-4-live on the Gemini API route: setup shape, key header, missing-key code, Vertex unchanged. Offline only."""
import json
import unittest
from unittest import mock

from test_google_adapter import TOKEN, TOOL, FakeServer, collect, noop

from voice_harness import bakeoff, bakeoff_metrics, contracts, live_providers
from voice_harness.adapters import Usage
from voice_harness.adapters import google_gemini_live as gem
from voice_harness.adapters.google_gemini_live import GeminiLiveAdapter
from voice_harness.cost import reports_from_adapter_usage

KEY = "AIza-TEST-SECRET-KEY-0123456789"


class GeminiApiRouteTests(unittest.IsolatedAsyncioTestCase):
    async def _open(self, srv, **cfg):
        a = GeminiLiveAdapter(route=gem.ROUTE_GEMINI_API, api_key_provider=lambda: KEY, url=srv.url, ack_timeout=0.5,
                              token_provider=mock.Mock(side_effect=AssertionError("no OAuth on the Gemini API route")))
        receipt = await a.open_session({"session_id": "s1", "instructions": "hi", "tools": [TOOL],
                                        "model_id": "gemini-4-live", **cfg})
        self.addAsyncCleanup(a.close, "test")
        return a, receipt

    async def test_setup_uses_models_path_and_key_header_only(self):
        async with FakeServer(noop) as srv:
            a, receipt = await self._open(srv)
            setup = srv.received[0]["setup"]
            self.assertEqual(setup["model"], "models/gemini-4-live")
            self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])
            self.assertNotIn("thinkingConfig", setup["generationConfig"])  # provider default (MINIMAL), not sent
            self.assertNotIn("behavior", setup["tools"][0]["functionDeclarations"][0])  # same as the Vertex route
            self.assertEqual(srv.headers["x-goog-api-key"], KEY)
            self.assertNotIn("Authorization", srv.headers)
            self.assertNotIn("key=", srv.url_path)
            self.assertEqual(receipt["provider_session_id"], "sess_g")
            for text in (repr(a), json.dumps(a.connection_info()), json.dumps(a.capabilities())):
                self.assertNotIn(KEY, text)
            caps = a.capabilities()
            self.assertEqual((caps["model_id"], caps["region"], caps["route"], caps["capability_report_id"]),
                             ("gemini-4-live", None, "gemini_api", None))

    async def test_gemini_api_route_drops_additional_properties_vertex_keeps_them(self):
        # The Gemini API closed 1007 on additionalProperties in a tool schema (17 Dec probe); Vertex accepts it.
        tool = {**TOOL, "parameters": {"type": "object", "additionalProperties": False, "properties": {
            "x": {"type": "object", "additionalProperties": False, "properties": {"y": {"type": "string"}}}}}}
        async with FakeServer(noop) as srv:
            await self._open(srv, tools=[tool])
            params = srv.received[0]["setup"]["tools"][0]["functionDeclarations"][0]["parameters"]
            self.assertNotIn("additionalProperties", json.dumps(params))
            self.assertEqual(params["properties"]["x"]["properties"]["y"], {"type": "string"})
        vertex = GeminiLiveAdapter(project="p", token_provider=lambda: TOKEN)
        self.assertIs(vertex._parameters(tool["parameters"]), tool["parameters"])

    def test_default_endpoint_and_model(self):
        a = GeminiLiveAdapter(route=gem.ROUTE_GEMINI_API, api_key_provider=lambda: KEY)
        self.assertEqual(gem.GEMINI_API_URL, "wss://generativelanguage.googleapis.com/ws/"
                         "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
        self.assertEqual(a.connection_info()["endpoint_host"], "generativelanguage.googleapis.com")
        self.assertEqual((a.connection_info()["region"], a.connection_info()["route"], a._model), (None, "gemini_api", "gemini-4-live"))
        with self.assertRaises(ValueError):
            GeminiLiveAdapter(route="other")

    async def test_missing_key_fails_before_connecting(self):
        a = GeminiLiveAdapter(route=gem.ROUTE_GEMINI_API, api_key_provider=lambda: None, url="ws://127.0.0.1:9/never")
        with self.assertRaisesRegex(ValueError, "PROVIDER_AUTH_MISSING"):
            await a.open_session({"session_id": "s1"})

    async def test_response_token_usage_is_reported_and_priced_by_modality(self):
        usage = {"promptTokenCount": 18, "responseTokenCount": 13, "totalTokenCount": 31,
                 "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 18}],
                 "responseTokensDetails": [{"modality": "AUDIO", "tokenCount": 13}]}

        async def on(ws, ev, srv):
            await ws.send(json.dumps({"serverContent": {"turnComplete": True}, "usageMetadata": usage}))

        async with FakeServer(on) as srv:
            a, _ = await self._open(srv)
            await a.send_text("hello")
            events = await collect(a, lambda e: isinstance(e, Usage))
            u = events[-1]
            self.assertEqual((u.input_tokens, u.output_tokens), (18, 13))
        reports = reports_from_adapter_usage(
            "google_gemini_live", {"input_tokens": 18, "output_tokens": 13, "raw": usage},
            model="gemini-4-live", scope_id="r1", usage_date="2026-12-17")
        meters = {r["meter_id"]: r["quantity"] for r in reports}
        self.assertEqual(meters, {"audio_input_tokens": "0", "text_input_tokens": "18",
                                  "audio_output_tokens": "13", "text_output_tokens": "0"})


class VertexRouteUnchangedTests(unittest.IsolatedAsyncioTestCase):
    async def test_vertex_is_the_default_route_and_reads_candidates(self):
        async def on(ws, ev, srv):
            await ws.send(json.dumps({"serverContent": {"turnComplete": True},
                                      "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7, "responseTokenCount": 99}}))

        async with FakeServer(on) as srv:
            a = GeminiLiveAdapter(token_provider=lambda: TOKEN, url=srv.url, project="proj-1", ack_timeout=0.5,
                                  api_key_provider=mock.Mock(side_effect=AssertionError("no API key on Vertex")))
            self.addAsyncCleanup(a.close, "test")
            await a.open_session({"session_id": "s1"})
            self.assertEqual(a.route, "vertex")
            self.assertEqual(srv.received[0]["setup"]["model"],
                             "projects/proj-1/locations/us-central1/publishers/google/models/gemini-3.8-live")
            self.assertEqual(srv.headers["Authorization"], f"Bearer {TOKEN}")
            self.assertNotIn("x-goog-api-key", srv.headers)
            self.assertNotIn("route", a.connection_info())
            self.assertNotIn("route", a.capabilities())
            self.assertEqual(a.capabilities()["capability_report_id"], "cap_google_gemini_3_8_live_20261019")
            await a.send_text("hello")
            u = (await collect(a, lambda e: isinstance(e, Usage)))[-1]
            self.assertEqual(u.output_tokens, 7)


class RegistryTests(unittest.TestCase):
    def test_registered_alongside_gemini_live(self):
        self.assertEqual(live_providers.LIVE_PROVIDERS["gemini-4-live"], "google_gemini_live")
        self.assertEqual(live_providers.TESTED_MODELS["gemini-4-live"],
                         {"provider": "google", "model_id": "gemini-4-live", "family": "google_gemini_live"})
        self.assertEqual(live_providers.TESTED_MODELS["gemini-live"]["model_id"], "gemini-3.8-live")
        self.assertEqual(live_providers.GEMINI_ROUTES, {"gemini-live": "vertex", "gemini-4-live": "gemini_api"})
        self.assertEqual(live_providers.FAMILIES["gemini-4-live"], "google_gemini_live")
        self.assertEqual(live_providers.CONTEXT_CHANNELS["gemini-4-live"], "user_turn_incomplete")
        self.assertEqual(live_providers.DEFAULT_VOICES["gemini-4-live"], "Aoede")
        self.assertIn("gemini-4-live", bakeoff.NAMES)
        self.assertEqual(bakeoff_metrics.SPEECH_END_SIGNALS["gemini-4-live"], {"voiceActivity.ACTIVITY_END"})
        self.assertEqual(contracts.RunConfig(provider_config_id="gemini-4-live").provider_config_id, "gemini-4-live")
        bakeoff.BakeoffRequest(name="g", provider_config_ids=["gemini-live", "gemini-4-live"])

    def test_adapter_and_transport_match_gemini_live(self):
        adapter, config = live_providers._adapter("gemini-4-live")
        self.assertEqual((adapter.route, config["model_id"], config["turn_detection"]), ("gemini_api", "gemini-4-live", "server_vad"))
        vertex, _ = live_providers._adapter("gemini-live")
        self.assertEqual(vertex.route, "vertex")
        for mode in ("fixed", "live_ai", "human_microphone"):
            a, b = {}, {}
            self.assertEqual(live_providers.configure_transport("gemini-live", a, mode),
                             live_providers.configure_transport("gemini-4-live", b, mode))
            self.assertEqual(a, b)

    def test_requirements_report_missing_key_without_reading_it(self):
        base = {"VOICE_HARNESS_LIVE_ASR": "openai", "OPENAI_API_KEY": "x"}
        with mock.patch("voice_harness.caller_voice.available", return_value=(True, None)):
            self.assertIn("NO_GEMINI_API_KEY", live_providers.requirements("gemini-4-live", base))
            self.assertEqual(live_providers.requirements("gemini-4-live", {**base, "GEMINI_API_KEY": KEY}), [])
            self.assertEqual(live_providers.requirements("gemini-4-live", {**base, "GOOGLE_API_KEY": KEY}), [])
        self.assertEqual(gem.api_key_from_env({"GEMINI_API_KEY": "a", "GOOGLE_API_KEY": "b"}), "a")
        self.assertEqual(gem.api_key_available({}), (False, "NO_GEMINI_API_KEY"))


if __name__ == "__main__":
    unittest.main()
