"""Input-source profiles preserve native turn semantics and disclose their settings."""

import os
import unittest
from unittest import mock

from voice_harness.live_providers import LIVE_PROVIDERS, _adapter, configure_transport
from voice_harness.live_scenario import TURN_TIMEOUT_S


class ProviderTransportTests(unittest.TestCase):
    def test_fixed_and_adaptive_inputs_commit_only_where_provider_supports_it(self):
        for provider in LIVE_PROVIDERS:
            for mode in ("fixed", "live_ai"):
                with self.subTest(provider=provider, mode=mode):
                    _, config = _adapter(provider)
                    prompt = config.get("instructions", config.get("system_prompt"))
                    tools = config["tools"]
                    profile = configure_transport(provider, config, mode)
                    if provider == "nova-sonic-live":
                        self.assertNotIn("turn_detection", config)
                        self.assertEqual(config["endpointing"], "LOW" if mode == "live_ai" else "MEDIUM")
                        self.assertEqual(profile["turn_commit"], "provider_vad")
                    elif provider in {"elevenlabs-live", "openai-live"}:  # server VAD only: no manual commit exists
                        self.assertNotIn("turn_detection", config)
                        self.assertEqual(profile["turn_commit"], "provider_vad")
                    else:
                        self.assertEqual(config["turn_detection"], "manual")
                        self.assertEqual(profile["turn_commit"], "explicit")
                    self.assertEqual(config.get("instructions", config.get("system_prompt")), prompt)
                    self.assertIs(config["tools"], tools)
                    self.assertEqual(profile["turn_timeout_seconds"], TURN_TIMEOUT_S)
                    self.assertEqual(profile["provider_input_rate"], 16000 if provider in {
                        "gemini-live", "gemini-4-live", "nova-sonic-live"} else 24000)

    def test_native_vad_switch_endpoints_a_scripted_caller_like_a_microphone(self):
        for provider in ("openai-realtime-live", "xai-voice-live", "gemini-live"):
            with self.subTest(provider=provider), mock.patch.dict(os.environ, {"HARNESS_NATIVE_VAD": "1"}):
                _, config = _adapter(provider)
                profile = configure_transport(provider, config, "fixed")
                self.assertEqual(profile["turn_commit"], "automatic")
                self.assertEqual(profile["turn_detection"], "server_vad")
                self.assertIsNone(profile["commit_delay_ms"])
                if provider != "gemini-live":
                    self.assertEqual(config["turn_detection"]["silence_duration_ms"], 700)
                    self.assertNotIn("threshold", config["turn_detection"])  # vendor default, not the room-microphone 0.8
        with mock.patch.dict(os.environ, {"HARNESS_NATIVE_VAD": "1"}):  # live_ai callers and the default stay as they were
            _, config = _adapter("xai-voice-live")
            self.assertEqual(configure_transport("xai-voice-live", config, "live_ai")["turn_commit"], "explicit")

    def test_human_microphone_keeps_automatic_detection(self):
        for provider in LIVE_PROVIDERS:
            _, config = _adapter(provider)
            profile = configure_transport(provider, config, "human_microphone")
            provider_vad = provider in ("nova-sonic-live", "elevenlabs-live", "openai-live")
            self.assertEqual(profile["turn_commit"], "provider_vad" if provider_vad else "automatic")
            if not provider_vad:
                detection = config["turn_detection"]
                if provider in ("openai-realtime-live", "xai-voice-live"):  # a room mic gets the less sensitive VAD
                    self.assertEqual((detection["type"], detection["threshold"]), ("server_vad", 0.8))
                else:
                    self.assertEqual(detection, "server_vad")
            self.assertIsNone(profile["turn_timeout_seconds"])
            self.assertIsNone(profile["caller_trailing_silence_ms"])

    def test_unsupported_truncation_is_disclosed(self):
        for provider in LIVE_PROVIDERS:
            profile = configure_transport(provider, {}, "fixed")
            self.assertEqual(profile["client_truncation"], provider in {"openai-realtime-live", "xai-voice-live", "polyai-live"})

    def test_unknown_provider_or_input_mode_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "NOT_A_LIVE_PROVIDER"):
            configure_transport("unknown", {}, "fixed")
        with self.assertRaisesRegex(ValueError, "UNKNOWN_CALLER_MODE"):
            configure_transport("gemini-live", {}, "unknown")
