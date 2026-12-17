"""The committed vendor price table loads, never carries an unestablished price and matches recorder identifiers."""

import unittest
from decimal import Decimal
from pathlib import Path

from voice_harness import cost
from voice_harness.adapters.nova_sonic import NovaSonicAdapter
from voice_harness.cost_recorder import SERVICES
from voice_harness.live_providers import FAMILIES, TESTED_MODELS
from voice_harness.pricing import load_table

PRICING = Path(__file__).parent.parent / "artifacts" / "pricing"
TABLE = PRICING / "vendor-pricing-2026-10-24.json"


class VendorPricingTable(unittest.TestCase):
    def setUp(self):
        self.table = load_table(TABLE)

    def find(self, provider, service, model, region, meter):
        return self.table.find(provider=provider, service=service, model=model, region=region, meter_id=meter,
                               usage_date="2026-10-18")

    def test_every_row_is_a_dated_primary_source_price(self):
        for tariff in self.table.tariffs:
            self.assertTrue(tariff.evidence_ids)
            if tariff.unit_price is None:  # a deliberate unknown placeholder (xAI token meters), never a price
                self.assertEqual(tariff.source_status, "unestablished")
                self.assertTrue(tariff.unknown_reason)
            else:
                self.assertEqual(tariff.source_status, "primary_source")
                self.assertEqual(tariff.currency, "USD")

    def recorded(self, config_id, meter, region=None, usage_date="2026-10-24"):
        """The tariff for the identifiers a live run of ``config_id`` records (as live_providers builds the recorder)."""
        provider = FAMILIES[config_id]
        return self.table.find(provider=provider, service=SERVICES.get(provider, provider),
                               model=TESTED_MODELS[config_id]["model_id"], region=region, meter_id=meter,
                               usage_date=usage_date)

    def test_rows_match_recorder_identifiers(self):
        self.assertEqual(self.recorded("openai-realtime-live", "audio_output_tokens").unit_price, "64.00")
        self.assertEqual(self.recorded("nova-sonic-live", "text_input_tokens", NovaSonicAdapter().region).unit_price,
                         "0.33")
        self.assertEqual(self.recorded("xai-voice-live", "billable_audio_seconds").unit_price, "0.08")
        self.assertEqual(self.find("openai", "judge", "gpt-4.1-mini", None, "judge_output_tokens").unit_price, "1.60")

    def test_gemini_3_8_is_priced_from_the_developer_api_page(self):
        prices = {m: self.recorded("gemini-live", m, "us-central1").unit_price for m in
                  ("audio_input_tokens", "text_input_tokens", "audio_output_tokens", "text_output_tokens")}
        self.assertEqual(prices, {"audio_input_tokens": "3.00", "text_input_tokens": "0.75",
                                  "audio_output_tokens": "12.00", "text_output_tokens": "4.50"})
        self.assertIsNone(self.recorded("gemini-live", "input_tokens_unclassified", "us-central1"))  # unsplit stays unknown

    def test_the_2026_10_18_table_is_kept_unchanged_for_earlier_exports(self):
        old = load_table(PRICING / "vendor-pricing-2026-10-18.json")
        self.assertEqual(old.version, "2026-10-18")
        self.assertIsNotNone(old.find(provider="openai_realtime", service="openai_realtime", model="gpt-realtime-2.1",
                                      region=None, meter_id="audio_output_tokens", usage_date="2026-10-18"))
        self.assertEqual(self.find("openai", "judge", "gpt-4.1-mini", None, "judge_output_tokens").unit_price, "1.60")

    def test_unpriced_families_stay_unknown(self):
        self.assertIsNone(self.find("google_gemini_live", "google_gemini_live", "gemini-live-2.5-flash-native-audio",
                                    None, "input_tokens_unclassified"))  # unsplit totals cannot be priced


class NewestTableIsTheDefault(unittest.TestCase):
    def test_serve_live_defaults_to_the_newest_vendor_table(self):
        newest = sorted(PRICING.glob("vendor-pricing-*.json"))[-1].name
        self.assertEqual(newest, "vendor-pricing-2026-12-17.json")
        makefile = Path(__file__).parent.parent / "Makefile"
        if not makefile.exists():
            self.skipTest("the Makefile is not shipped into the test image")
        self.assertIn(newest, makefile.read_text())

    def test_reverified_rows_cite_the_official_page_with_todays_date(self):
        table = load_table(PRICING / "vendor-pricing-2026-10-24.json")
        rows = {t.tariff_id: t for t in table.tariffs}
        for tariff_id in ("openai-rt-audio-in", "openai-judge-41mini-out", "gemini-3-8-live-audio-input-tokens", "xai-voice-sts-minute"):
            self.assertTrue(any(e.endswith("#2026-10-24") for e in rows[tariff_id].evidence_ids), tariff_id)
        self.assertTrue(all(e.endswith("#2026-10-18") for e in rows["nova25-speech-in"].evidence_ids))  # not re-verifiable: unchanged


class XaiPerMinuteMeter(unittest.TestCase):
    """xAI usage carries billable_audio_seconds; it is priced per minute and token meters never add to it."""

    def reports(self, seconds):
        usage = {"input_tokens": 120, "output_tokens": 300, "billable_audio_seconds": seconds}
        return cost.reports_from_adapter_usage(
            "xai_grok_voice", {"input_tokens": 120, "output_tokens": 300, "raw": usage}, scope_id="resp_1",
            usage_date="2026-10-18", service="xai_grok_voice", model="grok-voice-3.0")

    def events(self, reports):
        return [{"type": "cost.usage_reported", "content": r, "event_id": f"e{i}"} for i, r in enumerate(reports)] + [
            {"type": "cost.expectation_declared", "content": {"components": ["voice"], "declared_by": "t"},
             "event_id": "x"}]

    def test_seconds_report_prices_per_minute_exactly(self):
        table = load_table(TABLE)
        report = next(r for r in self.reports(90) if r["meter_id"] == "billable_audio_seconds")
        self.assertEqual((report["unit"], report["quantity"]), ("second", "90"))
        _tariff, amount, _calc, reason = cost.price(report, table)
        self.assertIsNone(reason)
        self.assertEqual(str(amount), "0.120000")  # 1.5 min * $0.08

    def test_token_meters_are_superseded_so_the_run_is_complete(self):
        lines, summary, _ = cost.derive("run1", self.events(self.reports(60)), load_table(TABLE))
        active = [x for x in lines if not x["superseded_by"]]
        self.assertEqual([x["meter_id"] for x in active], ["billable_audio_seconds"])
        self.assertEqual(summary["completeness"], "complete")
        self.assertEqual(summary["summaries"][0]["total_cost"], "0.080000")

    def test_modality_split_token_meters_are_superseded_too(self):
        # The adapter now reports audio/text token meters; they are unpriced alternatives of the per-minute line.
        reports = [r for r in self.reports(60) if r["meter_id"] == "billable_audio_seconds"]
        reports += [{**reports[0], "report_id": f"resp_1:{m}:1", "meter_id": m, "unit": "token", "quantity": "10"}
                    for m in ("audio_input_tokens", "text_input_tokens", "audio_output_tokens", "text_output_tokens")]
        lines, summary, _ = cost.derive("run1", self.events(reports), load_table(TABLE))
        self.assertEqual([x["meter_id"] for x in lines if not x["superseded_by"]], ["billable_audio_seconds"])
        self.assertEqual(summary["completeness"], "complete")

    def test_no_seconds_reported_adds_no_report(self):
        reports = cost.reports_from_adapter_usage(
            "xai_grok_voice", {"input_tokens": 1, "output_tokens": 2, "raw": {}}, scope_id="r", usage_date="2026-10-18")
        self.assertNotIn("billable_audio_seconds", [r["meter_id"] for r in reports])


class GeminiModalitySplit(unittest.TestCase):
    """Real Gemini usageMetadata shape (probe 2026-10-18): per-modality counts price at the Live API rates."""

    USAGE = {"promptTokenCount": 249, "candidatesTokenCount": 20, "totalTokenCount": 269,
             "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 118}, {"modality": "TEXT", "tokenCount": 131}],
             "candidatesTokensDetails": [{"modality": "AUDIO", "tokenCount": 18}, {"modality": "TEXT", "tokenCount": 2}]}

    def reports(self, usage):
        return cost.reports_from_adapter_usage(
            "google_gemini_live", {"input_tokens": usage["promptTokenCount"], "output_tokens": usage["candidatesTokenCount"],
                                   "raw": usage}, scope_id="turn_1", usage_date="2026-10-18",
            service="google_gemini_live", model="gemini-live-2.5-flash-native-audio", region="us-central1")

    def test_split_reports_and_exact_total(self):
        reports = self.reports(self.USAGE)
        self.assertEqual({r["meter_id"]: r["quantity"] for r in reports},
                         {"audio_input_tokens": "118", "text_input_tokens": "131",
                          "audio_output_tokens": "18", "text_output_tokens": "2"})
        table = load_table(TABLE)
        amounts = [cost.price(r, table)[1] for r in reports]
        self.assertEqual(str(sum(amounts)), "0.000640")  # 354 + 66 (65.5 half-up) + 216 + 4 micro-dollars

    def test_text_only_turn_has_zero_audio_not_unknown(self):
        usage = {"promptTokenCount": 33, "candidatesTokenCount": 13,
                 "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 33}],
                 "candidatesTokensDetails": [{"modality": "TEXT", "tokenCount": 13}]}
        quantities = {r["meter_id"]: r["quantity"] for r in self.reports(usage)}
        self.assertEqual(quantities["audio_input_tokens"], "0")
        self.assertEqual(quantities["text_input_tokens"], "33")

    def test_unsplittable_usage_stays_unclassified(self):
        image = {**self.USAGE, "promptTokensDetails": [{"modality": "IMAGE", "tokenCount": 249}]}
        mismatch = {**self.USAGE, "candidatesTokenCount": 21}
        for usage in (image, mismatch):
            meters = {r["meter_id"] for r in self.reports(usage)}
            self.assertTrue(any(m.endswith("_tokens_unclassified") for m in meters), meters)
        self.assertNotIn("audio_input_tokens", {r["meter_id"] for r in self.reports(image)})


class Table20261029(unittest.TestCase):
    def test_gemini_38_rows_cite_the_vertex_page_and_prices_are_unchanged_from_10_24(self):
        new = {t.tariff_id: t for t in load_table(PRICING / "vendor-pricing-2026-10-29.json").tariffs}
        old = {t.tariff_id: t for t in load_table(PRICING / "vendor-pricing-2026-10-24.json").tariffs}
        self.assertEqual({k: new[k].unit_price for k in old}, {k: v.unit_price for k, v in old.items()})
        self.assertEqual(new["elevenlabs-agents-minute"].unit_price, "0.08")
        for tid, t in new.items():
            if t.model == "gemini-3.8-live":
                self.assertTrue(any("cloud.google.com" in e for e in t.evidence_ids), tid)


class Table20261030(unittest.TestCase):
    def test_sol_judge_rows_added_and_every_earlier_price_is_unchanged(self):
        new = {t.tariff_id: t for t in load_table(PRICING / "vendor-pricing-2026-10-30.json").tariffs}
        old = {t.tariff_id: t for t in load_table(PRICING / "vendor-pricing-2026-10-29.json").tariffs}
        self.assertEqual({k: new[k].unit_price for k in old}, {k: v.unit_price for k, v in old.items()})
        self.assertEqual((new["openai-judge-sol-in"].unit_price, new["openai-judge-sol-in"].cached_unit_price), ("2.00", "0.20"))
        self.assertEqual(new["openai-judge-sol-out"].unit_price, "10.00")
        self.assertEqual({new[t].model for t in ("openai-judge-sol-in", "openai-judge-sol-out")}, {"gpt-6-sol"})


class Table20261213(unittest.TestCase):
    """PolyAI Dialog-RSN-1: connected time and text tokens priced, audio tokens not charged (reconciled with a bill)."""

    def setUp(self):
        self.table = load_table(PRICING / "vendor-pricing-2026-12-13.json")
        self.rows = {t.tariff_id: t for t in self.table.tariffs}

    def events(self, usage_date):
        from unittest.mock import patch

        from voice_harness.adapters import Usage
        from voice_harness.cost_recorder import UsageRecorder

        recorder = UsageRecorder(None, "run", provider=FAMILIES["polyai-live"], model=TESTED_MODELS["polyai-live"]["model_id"],
                                 clock=lambda: usage_date)
        tokens = {"input_tokens": 1100, "output_tokens": 100, "input_token_details": {
                      "text_tokens": 1000, "audio_tokens": 100, "cached_tokens": 600,
                      "cached_tokens_details": {"text_tokens": 600, "audio_tokens": 0}},
                  "output_token_details": {"text_tokens": 100, "audio_tokens": 0}, "response_status": "completed"}
        with patch.object(recorder, "_append", side_effect=lambda reports: reports):
            reports = recorder.observe(Usage(session_id="s", turn_id="r1", input_tokens=1100, output_tokens=100, raw=tokens))
            reports += recorder.observe(Usage(session_id="s", raw={"connected_seconds": 30.0}))
        return [{"type": "cost.usage_reported", "content": r, "event_id": f"e{i}"} for i, r in enumerate(reports)] + [
            {"type": "cost.expectation_declared", "content": {"components": ["voice"], "declared_by": "t"}, "event_id": "x"}]

    def test_every_earlier_row_is_unchanged(self):
        old = load_table(PRICING / "vendor-pricing-2026-10-30.json")
        self.assertEqual([t for t in self.table.tariffs if not t.tariff_id.startswith("polyai-")], old.tariffs)

    def test_connected_time_is_an_estimate_and_tokens_are_provider_reported(self):
        lines, summary, _ = cost.derive("run", self.events("2026-12-13"), self.table)
        amounts = {x["meter_id"]: (x["amount"], x["provenance"]) for x in lines}
        self.assertEqual(amounts["connected_audio_seconds"], ("0.010000", "estimated"))
        self.assertEqual(amounts["text_input_tokens"], ("0.000920", "provider_reported_usage"))  # 400 at $2.00, 600 cached at $0.20
        self.assertEqual(amounts["text_output_tokens"], ("0.000500", "provider_reported_usage"))
        connected = next(x for x in lines if x["meter_id"] == "connected_audio_seconds")
        self.assertIn("HARNESS_MEASURED_NOT_PROVIDER_REPORTED: PolyAI", connected["assumptions"][0])
        self.assertEqual(summary["summaries"][0]["known_subtotal"], "0.011420")

    def test_audio_tokens_are_an_evidenced_zero_so_the_run_is_complete(self):
        lines, summary, _ = cost.derive("run", self.events("2026-12-13"), self.table)
        audio = [x for x in lines if x["meter_id"].startswith("audio_")]
        self.assertEqual([(x["amount"], x["tariff"]["source_status"]) for x in audio], [("0.000000", "operator_attested")] * 2)
        self.assertEqual((summary["completeness"], summary["summaries"][0]["total_cost"]), ("complete", "0.011420"))

    def test_text_tokens_alone_reproduce_the_9_december_bill(self):
        """Ledger totals for that day against PolyAI's dashboard: $0.25 input, $0.17 cached input, $0.12 output."""
        text, cached, audio, cached_audio, output = 965657, 842944, 34824, 17222, 24515
        rate_in, rate_out = self.rows["polyai-text-in"], self.rows["polyai-text-out"]
        million = Decimal(1000000)
        self.assertEqual(round((text - cached) / million * Decimal(rate_in.unit_price), 2), Decimal("0.25"))
        self.assertEqual(round(cached / million * Decimal(rate_in.cached_unit_price), 2), Decimal("0.17"))
        self.assertEqual(round(output / million * Decimal(rate_out.unit_price), 2), Decimal("0.12"))
        with_audio = (text - cached + audio - cached_audio) / million * Decimal(rate_in.unit_price)
        self.assertEqual(round(with_audio, 2), Decimal("0.28"))  # not what was billed

    def test_the_9_december_bakeoff_stays_unpriced(self):
        lines, summary, _ = cost.derive("run", self.events("2026-12-09"), self.table)
        self.assertEqual({x["unknown_reason"] for x in lines}, {"NO_TARIFF_FOR_METER_DATE"})
        self.assertEqual(summary["completeness"], "unknown")



class Table20261217(unittest.TestCase):
    """Gemini 4 Live (Gemini API, global): four token rows added; every earlier row unchanged."""

    def test_gemini_4_live_rows_and_nothing_else_changed(self):
        old = load_table(PRICING / "vendor-pricing-2026-12-13.json")
        new = load_table(PRICING / "vendor-pricing-2026-12-17.json")
        before = {t.tariff_id: t for t in old.tariffs}
        after = {t.tariff_id: t for t in new.tariffs}
        added = set(after) - set(before)
        self.assertEqual({after[t].meter_id: after[t].unit_price for t in added}, {
            "audio_input_tokens": "3.00", "text_input_tokens": "0.75", "audio_output_tokens": "12.00", "text_output_tokens": "4.50"})
        self.assertTrue(all(after[t].model == "gemini-4-live" and after[t].region is None
                            and after[t].effective_from == "2026-12-17" for t in added))
        self.assertTrue(all(before[t] == after[t] for t in before))
        tested = TESTED_MODELS["gemini-4-live"]
        self.assertEqual(new.find(provider=FAMILIES["gemini-4-live"], service=SERVICES.get(FAMILIES["gemini-4-live"], FAMILIES["gemini-4-live"]),
                                  model=tested["model_id"], region=None, meter_id="audio_output_tokens",
                                  usage_date="2026-12-17").unit_price, "12.00")
        self.assertIsNone(new.find(provider="google_gemini_live", service="google_gemini_live", model="gemini-4-live",
                                   region=None, meter_id="audio_output_tokens", usage_date="2026-12-16"))


if __name__ == "__main__":
    unittest.main()
