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

    def test_valid_secondary_profile_and_admin_external_restore(self):
        self.db.db.add_all([
            Participant(user_id=1200000, name="Main", role=ParticipantRole.PENDING),
            Participant(user_id=-1200000, name="Second", role=ParticipantRole.RUBY,
                        ruby_amount=4),
            Participant(user_id=-1, name="Без регистрации",
                        role=ParticipantRole.GUEST, external_member=True),
        ])
        self.db.db.commit()
        backup = self.db.create_backup("Сбор №1 — проверка дополнительных профилей")
        secondary = self.db.get_participant(-1200000)
        secondary.role = ParticipantRole.PENDING
        secondary.ruby_amount = 0
        external = self.db.get_participant(-1)
        external.role = ParticipantRole.PENDING
        self.db.db.commit()
        restored = self.db.restore_backup(backup.id)
        self.assertIn((-1200000, ParticipantRole.RUBY, 4), restored)
        self.assertEqual(self.db.get_participant(-1200000).ruby_amount, 4)
        self.assertEqual(self.db.get_participant(-1).role, ParticipantRole.GUEST)

    def test_orphan_negative_profile_in_backup_is_rejected_atomically(self):
        backup_id = self.snapshot([
            {"user_id": 100100, "name": "DO NOT APPLY",
             "role": "ruby", "ruby_amount": 3},
            {"user_id": -9999000, "name": "Unowned",
             "role": "ruby", "ruby_amount": 2},
        ])
        with self.assertRaisesRegex(ValueError, "отрицательный ID"):
            self.db.restore_backup(backup_id)
        self.assertEqual(self.db.get_participant(100100).name, "Original")

    def test_first_round_backup_restores_submitted_receipt_and_pending_details(self):
        p = self.db.get_participant(100100)
        p.role = ParticipantRole.PENDING
        p.pending_role = ParticipantRole.DONAT
        p.pending_tickets = 3
        p.pending_total_price = 30
        p.receipt_file_id = "real-telegram-proof"
        p.receipt_status = "pending"
        self.db.db.commit()
        backup = self.db.create_backup("Сбор №1 — чек на проверке")
        p = self.db.get_participant(100100)
        p.pending_role = None
        p.pending_tickets = 0
        p.receipt_file_id = None
        p.receipt_status = "none"
        self.db.db.commit()
        self.db.restore_backup(backup.id)
        restored = self.db.get_participant(100100)
        self.assertEqual(restored.pending_role, ParticipantRole.DONAT)
        self.assertEqual(restored.pending_tickets, 3)
        self.assertEqual(restored.receipt_file_id, "real-telegram-proof")
        self.assertEqual(restored.receipt_status, "pending")

    def test_old_pending_snapshot_without_receipt_does_not_hold_seat(self):
        backup_id = self.snapshot([{
            "user_id": 100100, "name": "Older round",
            "role": "pending", "receipt_status": "pending",
        }])
        self.db.restore_backup(backup_id)
        restored = self.db.get_participant(100100)
        self.assertEqual(restored.receipt_status, "none")
        self.assertIsNone(restored.receipt_file_id)

    def test_collection_two_snapshot_cannot_restore_as_legacy(self):
        backup_id = self.snapshot({
            "format": "scm_collection_2_v1",
            "slot_number": 2, "slot": {}, "entries": [],
        })
        with self.assertRaisesRegex(ValueError, "другому типу"):
            self.db.restore_backup(backup_id)


if __name__ == "__main__":
    unittest.main()
