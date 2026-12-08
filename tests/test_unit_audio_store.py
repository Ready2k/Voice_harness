"""Held reply audio lives outside run state. Release must still be exact and fail closed, and discards must delete."""
import base64
import json
import unittest

from tests.test_gaps import Base
from voice_harness.evidence import verify_bundle

PCM = bytes(range(1, 251)) * 4


class UnitAudio(Base):
    def stored(self):
        with self.database.connection() as db:
            rows = db.execute("SELECT pcm FROM harness_unit_audio WHERE run_id=?", (self.run,)).fetchall()
        return [bytes(r["pcm"]) for r in rows]

    def approved(self, pcm=PCM):
        unit = self.engine.hold_audio(self.run, pcm, transcript="Hello, how can I help?")
        token = self.engine.approve_audio(self.run, unit, scripted_safe=True)
        self.assertIsNotNone(token)
        return unit, token

    def execute(self, sql, *parameters):
        with self.database.connection() as db:
            db.execute(sql, parameters)

    def test_audio_is_stored_beside_state_and_released_byte_for_byte(self):
        unit, token = self.approved()
        state = self.database.get(self.run)
        self.assertIs(state["units"][unit]["pcm"], True)
        self.assertNotIn(base64.b64encode(PCM).decode(), json.dumps(state))
        self.assertEqual(self.stored(), [PCM])
        self.assertEqual(self.engine.release_audio(self.run, token), PCM)
        self.assertTrue(verify_bundle(self.evidence.bundle(self.run)))

    def assert_release_refused(self, unit, token):
        with self.assertRaisesRegex(ValueError, "HELD_AUDIO_UNAVAILABLE"):
            self.engine.release_audio(self.run, token)
        state = self.database.get(self.run)
        self.assertEqual(state["units"][unit]["state"], "approved")
        self.assertIn(token["token_id"], state["tokens"])  # not consumed
        self.assertNotIn("playback.released", self.types())

    def test_altered_audio_releases_nothing(self):
        unit, token = self.approved()
        self.execute("UPDATE harness_unit_audio SET pcm=? WHERE run_id=?", bytes(len(PCM)), self.run)
        self.assert_release_refused(unit, token)

    def test_missing_audio_releases_nothing(self):
        unit, token = self.approved()
        self.execute("DELETE FROM harness_unit_audio WHERE run_id=?", self.run)
        self.assert_release_refused(unit, token)

    def test_interruption_deletes_the_audio(self):
        self.approved()
        self.engine.interrupt(self.run)
        self.assertEqual(self.stored(), [])

    def test_full_acknowledgement_deletes_the_audio(self):
        unit, token = self.approved()
        self.engine.release_audio(self.run, token)
        self.engine.observe_playback(self.run, unit, len(PCM) // 2 - 1)
        self.assertEqual(self.stored(), [PCM])
        self.engine.observe_playback(self.run, unit, len(PCM) // 2)
        self.assertEqual(self.stored(), [])

    def test_units_with_the_same_audio_keep_it_until_the_last_one_lets_go(self):
        first, token = self.approved()
        second, other = self.approved()
        self.engine.release_audio(self.run, token)
        self.engine.observe_playback(self.run, first, len(PCM) // 2)
        self.assertEqual(self.engine.release_audio(self.run, other), PCM)

    def test_a_revision_keeps_the_audio_for_its_replacement(self):
        unit = self.engine.hold_audio(self.run, PCM, transcript="first words")
        replacement = self.engine.revise_audio(
            self.run, unit, "Hello, how can I help?", actual_audio_assessment="safe", source="independent_asr"
        )
        token = self.engine.approve_audio(self.run, replacement, scripted_safe=True)
        self.assertEqual(self.engine.release_audio(self.run, token), PCM)

    def test_a_run_stored_with_audio_in_state_still_releases_and_is_moved(self):
        unit, token = self.approved()
        with self.database.connection() as db:  # as written before audio moved out of state
            state = self.database.decoded(
                db.execute("SELECT payload FROM harness_runs WHERE run_id=?", (self.run,)).fetchone()["payload"]
            )
            state["units"][unit]["pcm"] = base64.b64encode(PCM).decode()
            db.execute("UPDATE harness_runs SET payload=? WHERE run_id=?", (self.database.encoded(state), self.run))
            db.execute("DELETE FROM harness_unit_audio WHERE run_id=?", (self.run,))
        self.assertEqual(self.engine.release_audio(self.run, token), PCM)
        self.assertIs(self.database.get(self.run)["units"][unit]["pcm"], True)
        self.assertEqual(self.stored(), [PCM])


if __name__ == "__main__":
    unittest.main()
