"""Regression checks for independent SCM collection backups.

Runs against an isolated SQLite database; never touches production data.
"""
import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Database
from models import Base, Backup, CollectionEntry


class CollectionTwoBackupTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        # Do not open the configured application database, even briefly.
        self.db = Database.__new__(Database)
        self.db.db = sessionmaker(bind=self.engine)()
        self.db.configure_collection_slot(
            1, status="draft", chat_id=-100111, topic_id=11, settings_json="{}"
        )
        self.db.configure_collection_slot(
            2, status="draft", chat_id=-100222, topic_id=22,
            settings_json=json.dumps({"ticket_price": 12, "ruby_price": 34}),
        )
        self.slot1 = self.db.get_collection_slot(1).id
        self.slot2 = self.db.get_collection_slot(2).id
        self.db.db.add_all([
            CollectionEntry(
                collection_id=self.slot1, user_id=1001,
                display_name="first", role="guest", is_guest=True,
                receipt_status="not_required",
            ),
            CollectionEntry(
                collection_id=self.slot2, user_id=2002,
                display_name="second", role="donat", tickets=3,
                total_price=36, receipt_status="approved",
                game_nickname="Nickname", game_tag="ABCD",
            ),
        ])
        self.db.db.commit()

    def tearDown(self):
        self.db.db.close()
        self.engine.dispose()

    def test_restore_round_trip_does_not_touch_first_collection(self):
        backup = self.db.create_collection_two_backup("21:00")
        backup_id = backup.id
        entry = self.db.db.query(CollectionEntry).filter_by(
            collection_id=self.slot2, user_id=2002
        ).one()
        entry.display_name = "modified"
        entry.receipt_status = "not_submitted"
        self.db.db.add(CollectionEntry(
            collection_id=self.slot2, user_id=2003,
            display_name="extra", role="guest", is_guest=True
        ))
        self.db.db.commit()

        self.assertEqual(self.db.restore_collection_two_backup(backup_id), 1)
        entries2 = self.db.db.query(CollectionEntry).filter_by(
            collection_id=self.slot2
        ).all()
        self.assertEqual(len(entries2), 1)
        self.assertEqual(entries2[0].display_name, "second")
        self.assertEqual(entries2[0].receipt_status, "approved")
        self.assertEqual(entries2[0].tickets, 3)
        self.assertEqual(entries2[0].game_nickname, "Nickname")
        entries1 = self.db.db.query(CollectionEntry).filter_by(
            collection_id=self.slot1
        ).all()
        self.assertEqual([(x.user_id, x.display_name) for x in entries1],
                         [(1001, "first")])

    def test_restore_preserves_first_collection_when_both_have_same_user(self):
        # One Telegram user may legitimately participate in both collections.
        shared_user = 1001
        self.db.db.add(CollectionEntry(
            collection_id=self.slot2, user_id=shared_user,
            display_name="shared in second", role="guest",
            is_guest=True, receipt_status="not_required",
        ))
        self.db.db.commit()
        backup = self.db.create_collection_two_backup("both slots active")
        first_before = [
            (e.user_id, e.display_name, e.receipt_status)
            for e in self.db.db.query(CollectionEntry).filter_by(
                collection_id=self.slot1).order_by(CollectionEntry.user_id)
        ]
        self.db.db.query(CollectionEntry).filter_by(
            collection_id=self.slot2, user_id=shared_user
        ).delete()
        self.db.db.commit()
        self.assertEqual(self.db.restore_collection_two_backup(backup.id), 2)
        first_after = [
            (e.user_id, e.display_name, e.receipt_status)
            for e in self.db.db.query(CollectionEntry).filter_by(
                collection_id=self.slot1).order_by(CollectionEntry.user_id)
        ]
        self.assertEqual(first_after, first_before)
        restored = self.db.db.query(CollectionEntry).filter_by(
            collection_id=self.slot2, user_id=shared_user
        ).one()
        self.assertEqual(restored.display_name, "shared in second")

    def test_restore_failure_rolls_back_entries_and_slot_settings(self):
        from sqlalchemy import event
        backup = self.db.create_collection_two_backup("before restore")
        slot = self.db.get_collection_slot(2)
        original_json = slot.settings_json
        entry = self.db.get_collection_entry(2, 2002)
        entry.display_name = "keep after failure"
        slot.settings_json = json.dumps({"ticket_price": 99, "ruby_price": 99})
        self.db.db.commit()

        def reject_insert(_mapper, _connection, _target):
            raise RuntimeError("simulated failed restore")

        event.listen(CollectionEntry, "before_insert", reject_insert)
        try:
            with self.assertRaisesRegex(RuntimeError, "simulated failed restore"):
                self.db.restore_collection_two_backup(backup.id)
        finally:
            event.remove(CollectionEntry, "before_insert", reject_insert)
        self.db.db.expire_all()
        self.assertEqual(self.db.get_collection_entry(2, 2002).display_name,
                         "keep after failure")
        self.assertNotEqual(self.db.get_collection_slot(2).settings_json, original_json)
        self.assertEqual(
            self.db.db.query(CollectionEntry).filter_by(collection_id=self.slot1).count(), 1
        )

    def test_invalid_or_duplicate_snapshot_keeps_existing_data(self):
        backup = self.db.create_collection_two_backup("safe")
        original = json.loads(backup.data_json)
        for damaged in (
            {"format": "wrong", "slot_number": 2, "slot": original["slot"],
             "entries": original["entries"]},
            {**original, "entries": original["entries"] * 2},
            {**original, "entries": [{**original["entries"][0],
                                     "joined_at": "not-a-date"}]},
            {**original, "slot": {**original["slot"], "status": "invalid"}},
            {**original, "slot": {**original["slot"], "topic_id": "bad"}},
            {**original, "slot": {**original["slot"], "status": "open",
                                   "topic_id": None}},
            {**original, "entries": [{**original["entries"][0],
                                      "role": "superadmin"}]},
            {**original, "entries": [{**original["entries"][0],
                                      "tickets": -1}]},
            {**original, "entries": [{**original["entries"][0],
                                      "total_price": True}]},
            {**original, "entries": [{**original["entries"][0],
                                      "is_guest": "false"}]},
            {**original, "entries": [{**original["entries"][0],
                                      "receipt_status": "X" * 31}]},
            {**original, "entries": [{**original["entries"][0],
                                      "user_id": 1 << 63}]},
        ):
            candidate = Backup(label="damaged", data_json=json.dumps(damaged))
            self.db.db.add(candidate)
            self.db.db.commit()
            with self.assertRaises(ValueError):
                self.db.restore_collection_two_backup(candidate.id)
            current = self.db.db.query(CollectionEntry).filter_by(
                collection_id=self.slot2
            ).all()
            self.assertEqual([(e.user_id, e.display_name) for e in current],
                             [(2002, "second")])

    def test_legacy_backup_cannot_be_restored_as_collection_two(self):
        legacy = Backup(label="legacy", data_json="[]")
        self.db.db.add(legacy)
        self.db.db.commit()
        with self.assertRaisesRegex(ValueError, "не резервная копия"):
            self.db.restore_collection_two_backup(legacy.id)
        self.assertEqual(
            self.db.db.query(CollectionEntry).filter_by(
                collection_id=self.slot2
            ).count(), 1
        )


if __name__ == "__main__":
    unittest.main()
