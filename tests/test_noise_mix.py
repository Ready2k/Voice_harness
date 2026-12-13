import contextlib
import io
import math
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from voice_harness import noise_mix
from voice_harness.noise_mix import (
    SAMPLE_RATE,
    active_power,
    bed_gain,
    bed_segment,
    headroom_scale,
    mix,
    mix_at_gain,
)


def pcm(values):
    return np.asarray(values).astype("<i2").tobytes()


def array(data):
    return np.frombuffer(data, dtype="<i2").astype(float)


def tone(count, amplitude=4000, hz=200):
    return pcm(np.rint(amplitude * np.sin(2 * np.pi * hz * np.arange(count) / SAMPLE_RATE)))


def noise(count, amplitude=3000, seed=1):
    return pcm(np.random.default_rng(seed).integers(-amplitude, amplitude, count))


def snr(speech_power, added):
    return 10 * math.log10(speech_power / np.mean(added**2))


class NoiseMixTests(unittest.TestCase):
    def test_active_power_ignores_padding(self):
        speech = tone(24_000)
        padded = bytes(48_000) + speech + bytes(96_000)
        self.assertAlmostEqual(active_power(padded), 4000**2 / 2, delta=4000**2 / 2 * 0.001)
        unaligned = bytes(2_222) + speech + bytes(3_334)
        self.assertAlmostEqual(10 * math.log10(active_power(unaligned) / active_power(speech)), 0, delta=0.2)

    def test_active_power_ignores_faint_hiss_far_below_speech(self):
        speech = tone(24_000, 16000)
        self.assertEqual(active_power(speech + noise(48_000, 300)), active_power(speech))

    def test_achieved_snr_is_against_active_speech(self):
        speech = bytes(48_000) + tone(48_000) + bytes(48_000)
        bed = noise(72_000)  # exactly the speech length, so the mix covers the whole bed
        for wanted in (15, 5):
            added = array(mix(speech, bed, wanted)) - array(speech)
            self.assertAlmostEqual(snr(active_power(speech), added), wanted, delta=0.05)

    def test_deterministic_and_offset_selects_bed_position(self):
        speech, bed = tone(12_000), noise(30_000)
        self.assertEqual(mix(speech, bed, 10, 777), mix(speech, bed, 10, 777))
        self.assertEqual(mix(speech, bed, 10, 777), mix(speech, bed, 10, 777 + 30_000))
        self.assertNotEqual(mix(speech, bed, 10, 0), mix(speech, bed, 10, 777))

    def test_bed_is_continuous_across_calls_and_loops(self):
        bed = noise(1000)
        whole = bed_segment(bed, 0, 3500, 0.5)
        pieces = b"".join(bed_segment(bed, start, length, 0.5) for start, length in ((0, 700), (700, 0), (700, 1800), (2500, 1000)))
        self.assertEqual(whole, pieces)
        self.assertEqual(whole[:2000], whole[2000:4000])
        self.assertEqual(bed_segment(bed, 0, 1000), bed)

    def test_turns_and_gaps_share_one_gain_and_scale(self):
        clips = [tone(5000, 30000), tone(3000, 8000)]
        bed = noise(7000, 12000)
        gain = bed_gain(active_power(clips[0]), bed, 5)
        scale = headroom_scale(clips, bed, gain)
        self.assertLess(scale, 1)
        position = 0
        for clip in clips:
            count = len(clip) // 2
            added = array(mix_at_gain(clip, bed, gain, position, scale=scale)) - array(clip) * scale
            np.testing.assert_allclose(added, array(bed_segment(bed, position, count, gain * scale)), atol=1.01)
            position += count

    def test_clipping_protection_scales_the_whole_mix(self):
        speech, bed = tone(24_000, 32000), noise(24_000, 20000)
        gain = bed_gain(active_power(speech), bed, 5)
        raw = array(speech) + gain * array(bed)
        self.assertGreater(np.abs(raw).max(), 32767)
        out = array(mix(speech, bed, 5))
        self.assertEqual(np.abs(out).max(), 32767)
        scale = 32767 / np.abs(raw).max()
        np.testing.assert_allclose(out, raw * scale, atol=0.5001)  # no wrap or hard clip
        added = out - array(speech) * scale
        self.assertAlmostEqual(snr(active_power(speech) * scale**2, added), 5, delta=0.05)

    def test_given_scale_or_gain_that_would_clip_is_rejected(self):
        speech, bed = tone(1000, 32000), noise(1000, 20000)
        with self.assertRaises(ValueError):
            mix_at_gain(speech, bed, 1.0, scale=1.0)
        with self.assertRaises(ValueError):
            bed_segment(bed, 0, 1000, 10.0)

    def test_bad_input_is_rejected(self):
        speech, bed = tone(2400), noise(2400)
        cases = [
            (b"", bed, 10, 0),
            (speech[:-1], bed, 10, 0),
            ("text", bed, 10, 0),
            (bytes(4800), bed, 10, 0),
            (speech, b"", 10, 0),
            (speech, bed[:-1], 10, 0),
            (speech, bytes(4800), 10, 0),
            (speech, bed, float("nan"), 0),
            (speech, bed, float("inf"), 0),
            (speech, bed, 10, -1),
            (speech, bed, 10, 1.5),
        ]
        for args in cases:
            with self.subTest(args=args[2:]), self.assertRaises(ValueError):
                mix(*args)
        with self.assertRaises(ValueError):
            bed_segment(bed, 0, -1)
        with self.assertRaises(ValueError):
            mix_at_gain(speech, bed, -1.0)

    def test_cli_round_trip_and_format_check(self):
        def write(path, data, rate=SAMPLE_RATE):
            with wave.open(str(path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(rate)
                out.writeframes(data)

        with tempfile.TemporaryDirectory() as folder:
            speech, bed, out = (Path(folder) / name for name in ("speech.wav", "bed.wav", "out.wav"))
            write(speech, tone(4800))
            write(bed, noise(9600))
            args = [str(speech), str(bed), "--snr", "15", "-o", str(out)]
            noise_mix.main(args)
            with wave.open(str(out), "rb") as result:
                self.assertEqual(result.getframerate(), SAMPLE_RATE)
                self.assertEqual(result.readframes(result.getnframes()), mix(tone(4800), noise(9600), 15))
            write(bed, noise(9600), rate=16_000)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                noise_mix.main(args)


if __name__ == "__main__":
    unittest.main()
