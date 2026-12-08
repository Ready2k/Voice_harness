"""Speed-ups that must not change a byte: noisy caller audio and event hashes. Plus the pooled ASR client."""
import array
import hashlib
import random
import unittest
from dataclasses import asdict
from unittest import mock

import httpx

from voice_harness import asr
from voice_harness.bakeoff_disclosure import disclose
from voice_harness.canonical import canonical_json
from voice_harness.events import Event
from voice_harness.live_scenario import degrade


def reference_degrade(pcm, snr_db=None, narrowband=False, seed=0):
    """The per-sample implementation every published noisy-line run used."""
    samples = array.array("h")
    samples.frombytes(pcm)
    if narrowband:
        for i in range(len(samples)):
            samples[i] = samples[i - i % 3]
    if snr_db is not None and len(samples):
        power = sum(s * s for s in samples) / len(samples)
        sigma = (power / (10 ** (snr_db / 10))) ** 0.5
        rng = random.Random(seed)  # noqa: S311
        for i in range(len(samples)):
            samples[i] = max(-32768, min(32767, int(samples[i] + rng.gauss(0, sigma))))
    return samples.tobytes()


def noise(count, seed, peak=32767):
    rng = random.Random(seed)  # noqa: S311
    return array.array("h", (rng.randint(-peak - 1, peak) for _ in range(count))).tobytes()


class NoisyAudioIsUnchanged(unittest.TestCase):
    def test_matches_the_original_byte_for_byte(self):
        clips = [b"", noise(1, 1), noise(2, 2), noise(7, 3), noise(48_001, 4), noise(24_000, 5, peak=300),
                 bytes(960), array.array("h", [32767, -32768] * 500).tobytes()]
        for number, pcm in enumerate(clips):
            for snr in (None, 30, 10, 0, -5, 17.5):
                for narrowband in (False, True):
                    for seed in (0, 1, 7, 43, 2**40 + 5):
                        with self.subTest(clip=number, snr=snr, narrowband=narrowband, seed=seed):
                            if number >= 4 and seed not in (0, 43):
                                continue  # long clips: two seeds are enough
                            self.assertEqual(degrade(pcm, snr_db=snr, narrowband=narrowband, seed=seed),
                                             reference_degrade(pcm, snr, narrowband, seed))


class EventHashIsUnchanged(unittest.TestCase):
    def test_digest_matches_a_hash_of_the_full_copy(self):
        event = Event("r", "orchestrator", "test.event", {"nested": [{"a": 1.5, "b": None, "c": "é"}], "t": (1, 2)},
                      causation_event_ids=["evt_x"], sequence=3)
        event.seal("prev")
        payload = asdict(event)
        payload["event_hash"] = None
        self.assertEqual(event.event_hash, hashlib.sha256(canonical_json(payload)).hexdigest())
        copy = event.to_dict()
        copy["content"]["nested"][0]["a"] = 2  # callers still get their own copy
        self.assertEqual(event.digest(), event.event_hash)


class PooledAsrClient(unittest.TestCase):
    def test_every_live_backend_posts_through_one_client(self):
        posts = []
        shared = httpx.Client(transport=httpx.MockTransport(lambda r: posts.append(r) or httpx.Response(200, json={"text": "hi"})))
        environ = {asr.LIVE_FLAG: "openai", "OPENAI_API_KEY": "test"}
        with mock.patch.object(asr, "_client", shared):
            for _ in range(2):
                self.assertEqual(asr.OpenAITranscriptionAsr(environ).transcribe(bytes(960), 24000).text, "hi")
        self.assertEqual(len(posts), 2)
        self.assertFalse(shared.is_closed)

    def test_the_client_is_built_once(self):
        self.assertIs(asr._shared_client(), asr._shared_client())


class ResamplerDisclosure(unittest.TestCase):
    def limitation(self, providers):
        return [t for t in disclose(providers, [])["limitations"] if "16 kHz" in t]

    def test_named_only_when_a_comparison_mixes_input_rates(self):
        self.assertIn("nova-sonic-live, gemini-live", self.limitation(["nova-sonic-live", "gemini-live", "xai-voice-live"])[0])
        self.assertEqual(self.limitation(["openai-realtime-live", "xai-voice-live"]), [])
        self.assertEqual(self.limitation(["nova-sonic-live", "gemini-live"]), [])


if __name__ == "__main__":
    unittest.main()
