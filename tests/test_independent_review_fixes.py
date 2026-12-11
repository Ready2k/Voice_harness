"""Regression tests for the 10 December 2026 independent assurance review (docs/INDEPENDENT_REVIEW_2026-12-10.md, F1-F8)."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from test_bakeoff import obs, payload

from voice_harness import bakeoff, retention
from voice_harness.adapters.elevenlabs_voice import redact as eleven_redact
from voice_harness.adapters.openai_realtime import redact
from voice_harness.api import create_app
from voice_harness.contracts import RunConfig
from voice_harness.diagnostics import restricted_diagnostics
from voice_harness.engine import Engine, digest
from voice_harness.evidence import (
    PRICED_LIMITATION,
    TARIFF_LIMITATION,
    Evidence,
    known_limitations,
    priced_limitations,
    verify_bundle,
    withheld_artifacts,
)
from voice_harness.exports import from_ndjson
from voice_harness.signing import KeyStore
from voice_harness.storage import Database

A, B = "openai-realtime-live", "nova-sonic-live"
GUESSES = ["red", "green", "blue", "Blue", "Bleu.", "bleu", "yellow"]


class Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(self.root / "t.sqlite")))
        self.engine = Engine(self.database)
        self.store = KeyStore(self.root / "data")
        self.evidence = Evidence(self.database, self.root / "objects", signer=self.store.signer())
        self.ring = self.store.public_keys()


class ClusteredSignificance(unittest.TestCase):
    """F1: repetitions of one scenario are not independent pairs."""

    def report(self, failing_scenarios, scenarios=40, repetitions=3):
        rows = []
        for s in range(scenarios):
            for r in range(repetitions):
                rows.append(obs(A, f"s{s:02}", repetition=r))
                rows.append(obs(B, f"s{s:02}", "fail" if s < failing_scenarios else "pass", repetition=r))
        return bakeoff.report({**payload(rows, (A, B), repetitions), "state": "completed"})

    def test_a_difference_on_two_scenarios_is_not_a_clear_winner(self):
        report = self.report(2)
        pair = report["pairs"][0]
        self.assertLess(pair["p_adjusted"], 0.05)  # McNemar alone would call it
        self.assertFalse(pair["cluster_supported"])
        self.assertIsNone(pair["better"])
        self.assertFalse(report["verdict"]["separable"])
        self.assertTrue(report["verdict"]["no_clear_winner"])

    def test_a_broad_difference_is_still_separable(self):
        report = self.report(12)
        pair = report["pairs"][0]
        self.assertTrue(pair["cluster_supported"])
        self.assertEqual(pair["better"], A)
        self.assertTrue(report["verdict"]["separable"])


class ChallengeAnswerCommitment(Base):
    """F2: the exported argument hash must not let anyone test guesses of the redacted answer."""

    def test_exported_argument_hash_resists_guessing_but_diagnostics_still_match(self):
        run = self.engine.create(RunConfig().model_dump())
        context = self.engine.context(run)
        self.engine.tool(run, context, "idv", "verify_identity", {"challenge_id": "challenge_001", "answer": "Bleu."})
        self.engine.tool(run, context, "bal", "get_account_summary", {})
        bundle = self.evidence.bundle(run)
        requested = {e["content"]["tool"]: e["content"] for e in bundle["events"] if e["type"] == "tool.requested"}
        idv = requested["verify_identity"]
        exported = json.dumps(bundle)
        for guess in GUESSES:
            self.assertNotIn(digest({"name": "verify_identity", "arguments": {**idv["arguments"], "answer": guess}}), exported)
        # Requests without a secret keep the plain, recomputable commitment.
        self.assertEqual(requested["get_account_summary"]["argument_hash"], digest({"name": "get_account_summary", "arguments": {}}))
        items = restricted_diagnostics(self.database, run)["items"]
        self.assertEqual([(i["value"], i["matches_ledger_hash"]) for i in items], [("Bleu.", True)])
        self.assertTrue(verify_bundle(bundle, self.ring))

    def test_retried_identity_call_is_idempotent_under_the_keyed_hash(self):
        run = self.engine.create(RunConfig().model_dump())
        context = self.engine.context(run)
        args = {"challenge_id": "challenge_001", "answer": "blue"}
        first = self.engine.tool(run, context, "idv", "verify_identity", args)
        self.assertEqual(self.engine.tool(run, context, "idv", "verify_identity", args), first)
        with self.assertRaises(ValueError):
            self.engine.tool(run, context, "idv", "verify_identity", {**args, "answer": "green"})


class TombstoneBinding(Base):
    """F3: a tombstoned event's retained envelope is bound by the signed manifest."""

    def tombstoned_bundle(self):
        run = self.engine.create(RunConfig().model_dump())
        context = self.engine.context(run)
        self.engine.tool(run, context, "idv", "verify_identity", {"challenge_id": "challenge_001", "answer": "blue"})
        with self.database.transaction(run) as tx:
            tx.state["state"] = "completed"
        self.evidence.clock = lambda: 10**10
        self.assertTrue(retention.purge_metadata(self.evidence, run))
        return self.evidence.bundle(run)

    def test_editing_a_tombstoned_envelope_fails_verification(self):
        bundle = self.tombstoned_bundle()
        self.assertTrue(verify_bundle(bundle, self.ring))
        for field, value in (("type", "tool.denied"), ("source", "policy"), ("occurred_at", "2020-01-01T00:00:00Z")):
            tampered = copy.deepcopy(bundle)
            target = next(e for e in tampered["events"] if "tombstone" in e and e["type"] == "tool.requested")
            target[field] = value
            self.assertFalse(verify_bundle(tampered, self.ring), field)
        tampered = copy.deepcopy(bundle)
        next(e for e in tampered["events"] if "tombstone" in e)["tombstone"]["content_sha256"] = "0" * 64
        self.assertFalse(verify_bundle(tampered, self.ring))

    def test_older_manifests_with_chain_only_tombstone_lists_still_verify(self):
        bundle = self.tombstoned_bundle()
        legacy = retention.tombstone_records(bundle["events"], legacy=True)
        self.assertTrue(retention.tombstones_match(legacy, bundle["events"]))
        self.assertFalse(retention.tombstones_match([{**r, "payload_sha256": "0" * 64} for r in legacy], bundle["events"]))


class ReviewerDownloadsVerify(Base):
    """F4: a reviewer can verify what they download; withheld bytes are reported, not checked."""

    def test_every_reviewer_download_verifies_with_bytes_withheld(self):
        database = Database(str(self.root / "api.sqlite"))
        app = create_app(database, self.root / "api", "op", reviewer_token="rev")
        operator = {"Authorization": "Bearer op", "Idempotency-Key": "k1"}
        with TestClient(app) as client:
            run = client.post("/api/v1/runs", headers=operator, json={}).json()["run_ids"][0]
            app.state.jobs[run].result(timeout=30)
            ring = client.get("/api/v1/signing/public-keys", headers=operator).json()
            for view in ("standard", "reviewer"):
                for fmt in ("json", "ndjson"):
                    response = client.get(f"/api/v1/runs/{run}/evidence/download?view={view}&format={fmt}",
                                          headers={"Authorization": "Bearer rev"})
                    self.assertEqual(response.status_code, 200)
                    bundle = from_ndjson(response.text) if fmt == "ndjson" else json.loads(response.content)
                    self.assertTrue(all(a["data_hex"] is None for a in bundle["artifacts"]))
                    self.assertTrue(withheld_artifacts(bundle))
                    self.assertTrue(verify_bundle(bundle, ring), (view, fmt))
                    if view == "standard":
                        self.assertEqual(response.headers["X-Export-Type"], "reviewer_restricted")
                    # Withheld bytes cannot be swapped for altered ones.
                    altered = copy.deepcopy(bundle)
                    altered["artifacts"][0] = {**altered["artifacts"][0], "available": True, "data_hex": "00",
                                               "withheld_for_role": None}
                    self.assertFalse(verify_bundle(altered, ring))


class LogRedaction(unittest.TestCase):
    """F5: adapter debug logs do not carry tool-call arguments."""

    def test_tool_arguments_are_masked_in_every_adapter_log_shape(self):
        events = [
            {"type": "response.function_call_arguments.done", "arguments": '{"challenge_id":"challenge_001","answer":"blue"}'},
            {"type": "response.function_call_arguments.delta", "delta": '"answer":"blue"'},
            {"toolCall": {"functionCalls": [{"name": "verify_identity", "args": {"answer": "blue"}}]}},
        ]
        for event in events:
            self.assertNotIn("blue", json.dumps(redact(event)))
        self.assertNotIn("blue", json.dumps(eleven_redact(
            {"type": "client_tool_call", "client_tool_call": {"tool_name": "verify_identity", "parameters": {"answer": "blue"}}})))
        self.assertEqual(redact({"type": "conversation.item.input_audio_transcription.delta", "delta": "hello"})["delta"], "hello")


class RunViewAndManifestHonesty(Base):
    """F6, F7: the run view reports the manifest's capability; a priced live manifest does not say tariffs are unrecorded."""

    def test_run_view_capability_comes_from_the_provider_section(self):
        database = Database(str(self.root / "api.sqlite"))
        app = create_app(database, self.root / "api", "op")
        operator = {"Authorization": "Bearer op", "Idempotency-Key": "k1"}
        with TestClient(app) as client:
            run = client.post("/api/v1/runs", headers=operator, json={}).json()["run_ids"][0]
            app.state.jobs[run].result(timeout=30)
            view = client.get(f"/api/v1/runs/{run}", headers=operator).json()
            manifest = client.get(f"/api/v1/runs/{run}/evidence?view=summary", headers=operator).json()["manifest"]
        self.assertEqual(view["capability_status"], manifest["provider"]["capability_status"])
        self.assertEqual(view["capability_report_id"], manifest["provider"]["capability_report_id"])

    def test_live_run_with_a_live_binding_is_not_reported_as_mock(self):
        from voice_harness.evidence import provider_section

        events = [{"type": "run.live_binding", "content": {"provider": {"adapter": "x", "capability_status": "diagnostic_unverified",
                                                                         "capability_report_id": None}}}]
        section = provider_section({"provider_config_id": "polyai-live"}, events)
        self.assertEqual(section["capability_status"], "diagnostic_unverified")

    def test_tariff_limitation_is_replaced_when_the_manifest_is_priced(self):
        live = known_limitations({"provider_config_id": "nova-sonic-live"}, [])
        self.assertIn(TARIFF_LIMITATION, live)
        priced = priced_limitations(live)
        self.assertNotIn(TARIFF_LIMITATION, priced)
        self.assertIn(PRICED_LIMITATION, priced)
        self.assertEqual(len(priced), len(live))


class MissingDimensionDisclosure(unittest.TestCase):
    """F8: a weighted dimension with no data scores 0 and is disclosed."""

    def test_provider_with_no_factual_claims_is_flagged(self):
        no_claim = {"FACT-01": "pass"}
        rows = []
        for s in range(4):
            rows.append(obs(A, f"s{s}"))
            o = obs(B, f"s{s}", criteria=no_claim)
            o["criterion_reasons"] = {"FACT-01": ["NO_AMOUNT_CLAIM"]}
            rows.append(o)
        report = bakeoff.report({**payload(rows, (A, B)), "state": "completed"})
        row = next(r for r in report["scores"] if r["provider"] == B)
        self.assertIsNone(row["factual"]["value"])
        self.assertIn("factual", row["composite_missing_dimensions"])
        self.assertEqual(report["limits"]["composite_missing_dimensions"], {B: row["composite_missing_dimensions"]})
        self.assertNotIn(A, report["limits"]["composite_missing_dimensions"])


if __name__ == "__main__":
    unittest.main()
