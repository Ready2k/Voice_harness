"""Restricted diagnostics: redacted challenge answers stay out of the ledger and exports but remain
readable by operators, checked against the ledger's argument hash, for troubleshooting failed runs."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from voice_harness.api import create_app
from voice_harness.contracts import RunConfig
from voice_harness.diagnostics import restricted_diagnostics
from voice_harness.engine import Engine
from voice_harness.evidence import Evidence, verify_bundle
from voice_harness.exports import reviewer_export
from voice_harness.storage import Database


class RestrictedDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = Database(os.environ.get("HARNESS_TEST_DATABASE_URL", str(self.root / "t.sqlite")))
        self.engine = Engine(self.database)
        self.evidence = Evidence(self.database, self.root / "objects")
        self.run = self.engine.create(RunConfig().model_dump())
        context = self.engine.context(self.run)
        # A wrong answer, then the right one: the case the bake-off could not diagnose.
        self.engine.tool(self.run, context, "idv1", "verify_identity", {"challenge_id": "challenge_001", "answer": "Bleu."})
        self.engine.tool(self.run, context, "idv2", "verify_identity", {"challenge_id": "challenge_001", "answer": "blue"})

    def test_ledger_and_exports_stay_redacted(self):
        bundle = self.evidence.bundle(self.run)
        text = json.dumps(bundle)
        self.assertNotIn("Bleu.", text)
        self.assertNotIn('"blue"', text)
        self.assertTrue(verify_bundle(bundle))
        self.assertNotIn("Bleu.", json.dumps(reviewer_export(self.evidence, self.run), default=str))

    def test_operator_reads_each_answer_and_it_matches_the_ledger_hash(self):
        items = restricted_diagnostics(self.database, self.run)["items"]
        self.assertEqual([(i["call_id"], i["tool"], i["field"], i["value"]) for i in items], [
            ("idv1", "verify_identity", "arguments.answer", "Bleu."),
            ("idv2", "verify_identity", "arguments.answer", "blue"),
        ])
        self.assertTrue(all(i["matches_ledger_hash"] for i in items))

    def test_a_tampered_value_no_longer_matches_the_ledger(self):
        with self.database.connection() as db:
            db.execute("UPDATE harness_restricted_diagnostics SET value_text='green' WHERE run_id=? AND call_id='idv1'", (self.run,))
        items = {i["call_id"]: i for i in restricted_diagnostics(self.database, self.run)["items"]}
        self.assertFalse(items["idv1"]["matches_ledger_hash"])
        self.assertTrue(items["idv2"]["matches_ledger_hash"])

    def test_api_is_operator_only(self):
        app = create_app(self.database, self.root, "op", reviewer_token="rev")
        path = f"/api/v1/runs/{self.run}/restricted-diagnostics"
        with TestClient(app) as client:
            self.assertEqual(client.get(path, headers={"Authorization": "Bearer rev"}).status_code, 403)
            self.assertEqual(client.get(path).status_code, 401)
            response = client.get(path, headers={"Authorization": "Bearer op"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([i["value"] for i in response.json()["items"]], ["Bleu.", "blue"])
            missing = client.get("/api/v1/runs/run_missing/restricted-diagnostics", headers={"Authorization": "Bearer op"})
            self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
