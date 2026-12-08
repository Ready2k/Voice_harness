"""Guarantees that cheaper persistence must keep: prompt revocation on a busy socket, and rows that follow state."""
import base64
import time
import unittest

from fastapi.testclient import TestClient

from tests.test_gaps import ARGS, VERIFY, Base
from voice_harness.api import create_app
from voice_harness.evidence import verify_bundle


class BusySocket(Base):
    def test_outside_interrupt_reaches_a_client_that_is_streaming_audio(self):
        app = create_app(self.database, self.root, "operator")
        with TestClient(app) as client, client.websocket_connect(
            f"/api/v1/runs/{self.run}/ws",
            headers={"Authorization": "Bearer operator", "Origin": "http://localhost:8000"},
        ) as ws:
            start = ws.receive_json()
            frame = base64.b64encode(bytes(960)).decode()

            def send(index):
                ws.send_json({
                    "schema_version": "0.3", "message_id": f"m{index}", "session_id": start["session_id"],
                    "connection_epoch": start["connection_epoch"], "client_sequence": index + 1, "type": "audio.input",
                    "payload": {"stream_id": "s", "chunk_sequence": index + 1, "bytes": frame, "codec": "pcm_s16le",
                                "rate": 24000, "channels": 1, "start_sample": index * 480, "end_sample": (index + 1) * 480},
                })

            interrupted_at, heard_at = None, None
            for index in range(100):
                if index == 25:
                    self.engine.interrupt(self.run)
                    interrupted_at = time.monotonic()
                send(index)
                message = ws.receive_json()
                while message["type"] != "audio.accepted":
                    if message["type"] == "playback.stopped":
                        heard_at = time.monotonic()
                    message = ws.receive_json()
                if heard_at:
                    break
                time.sleep(0.02)
        self.assertIsNotNone(heard_at, "the stop never reached the client")
        self.assertLess(heard_at - interrupted_at, 0.5)


class ProjectionRows(Base):
    def rows(self, table, columns):
        with self.database.connection() as db:
            found = db.execute(f"SELECT {columns} FROM {table} WHERE run_id=?", (self.run,)).fetchall()
        return {tuple(row[c.strip()] for c in columns.split(",")) for row in found}

    def test_rows_follow_state_through_changes_and_untouched_commits(self):
        self.engine.tool(self.run, self.context, "c1", "verify_identity", VERIFY)
        self.engine.tool(self.run, self.context, "c2", "get_account_summary", ARGS)
        with self.database.transaction(self.run) as tx:
            tx.state["calls"]["c2"]["state"] = "changed-for-test"
        with self.database.transaction(self.run) as tx:
            first = tx.event("orchestrator", "test.first", {})
            tx.event("orchestrator", "test.second", {}, causes=[first])
        state = self.database.get(self.run)
        self.assertEqual(self.rows("harness_tool_calls", "call_id, state"),
                         {(k, v["state"]) for k, v in state["calls"].items()})
        self.assertEqual(self.rows("harness_outbox", "call_id, state"),
                         {(k, v["state"]) for k, v in state["calls"].items()})
        self.assertEqual(self.rows("harness_sessions", "identity_state"), {(state["identity"],)})
        self.assertTrue(verify_bundle(self.evidence.bundle(self.run)))  # chain intact across events in one commit

    def test_nested_changes_are_stored_and_event_only_commits_leave_state_alone(self):
        with self.database.transaction(self.run) as tx:
            tx.state["nested_for_test"] = {"items": [{"value": 1}]}
        with self.database.transaction(self.run) as tx:
            tx.state["nested_for_test"]["items"][0]["value"] = 2
        with self.database.transaction(self.run) as tx:
            tx.event("orchestrator", "test.only_evidence", {})
        self.assertEqual(self.database.get(self.run)["nested_for_test"], {"items": [{"value": 2}]})
        self.assertIn("test.only_evidence", self.types())


if __name__ == "__main__":
    unittest.main()
