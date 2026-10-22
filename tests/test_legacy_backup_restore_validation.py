"""Legacy collection backup preflight: no partial restore on corrupt input.

The test owns an in-memory SQLite database and never uses production storage.
"""
import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, Backup, Participant, ParticipantRole


class LegacyBackupValidationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = Database.__new__(Database)
        self.db.db = sessionmaker(bind=self.engine)()
        self.db.db.add(Participant(
            user_id=100100, name="Original", role=ParticipantRole.DONAT,
            tickets=2, total_price=20,
        ))
        self.db.db.commit()

    def tearDown(self):
        self.db.db.close()
        self.engine.dispose()

    def snapshot(self, payload):
        backup = Backup(label="legacy-check", data_json=json.dumps(payload))
        self.db.db.add(backup)
        self.db.db.commit()
        return backup.id

    def test_corrupt_later_record_never_modifies_earlier_participants(self):
        valid = {
            "user_id": 100100, "name": "SHOULD NOT BE APPLIED",
            "role": "ruby", "tickets": 5, "ruby_amount": 5,
            "total_price": 500,
        }
        bad_cases = (
            {"user_id": 100200, "role": "administrator"},
            {"user_id": 100200, "role": "donat", "tickets": -1},
            {"user_id": 100200, "role": "donat", "tickets": True},
            {"user_id": 100100, "role": "donat"},
            {"user_id": 1 << 63, "role": "donat"},
            ["unexpected"],
        )
        for malformed in bad_cases:
            with self.subTest(malformed=malformed):
                backup_id = self.snapshot([valid, malformed])
                with self.assertRaises(ValueError):
                    self.db.restore_backup(backup_id)
                participant = self.db.get_participant(100100)
                self.assertEqual(participant.name, "Original")
                self.assertEqual(participant.role, ParticipantRole.DONAT)
                self.assertEqual(participant.tickets, 2)
                self.assertIsNone(self.db.get_participant(100200))

    def test_valid_legacy_snapshot_restores_existing_participant(self):
        backup_id = self.snapshot([{
            "user_id": 100100, "name": "Restored",
            "role": "ruby", "ruby_amount": 3, "tickets": 0,
            "total_price": 99,
        }])
        changed = self.db.restore_backup(backup_id)
        self.assertEqual(changed, [(100100, ParticipantRole.RUBY, 3)])
        person = self.db.get_participant(100100)
        self.assertEqual(person.name, "Restored")
        self.assertEqual(person.total_price, 99)

    def test_collection_two_snapshot_cannot_restore_as_legacy(self):
        backup_id = self.snapshot({
            "format": "scm_collection_2_v1",
            "slot_number": 2, "slot": {}, "entries": [],
        })
        with self.assertRaisesRegex(ValueError, "другому типу"):
            self.db.restore_backup(backup_id)


if __name__ == "__main__":
    unittest.main()
