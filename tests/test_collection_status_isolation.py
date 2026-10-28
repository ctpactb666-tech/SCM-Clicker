"""State transition isolation and lifecycle checks for SCM's two slots."""
import json
from datetime import datetime
import os
import tempfile
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, CollectionEntry, CollectionSlot
from database import Database


class CollectionStatusIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-status-")
        self.engine = create_engine("sqlite:///" + os.path.join(self.temp.name, "db.sqlite3"))
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.db() as db:
            db.configure_collection_slot(
                1, status="draft", chat_id=-100111, topic_id=11, settings_json="{}"
            )
            db.configure_collection_slot(
                2, status="draft", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({"ticket_price": 10, "ruby_price": 20}),
            )

    def db(self):
        db = Database.__new__(Database)
        db.db = self.Session()
        return db

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def test_both_collections_can_finish_independently_with_approved_guests(self):
        with self.db() as db:
            db.change_collection_status(1, "open")
            db.change_collection_status(2, "open")
            first = db.get_collection_slot(1)
            second = db.get_collection_slot(2)
            db.db.add_all([
                CollectionEntry(
                    collection_id=first.id, user_id=810001,
                    role="guest", display_name="first approved",
                    is_guest=True, receipt_status="not_required",
                    approved_at=datetime.utcnow(),
                ),
                CollectionEntry(
                    collection_id=second.id, user_id=820002,
                    role="guest", display_name="second approved",
                    is_guest=True, receipt_status="not_required",
                    approved_at=datetime.utcnow(),
                ),
            ])
            db.db.commit()
            db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_collection_slot(2).status, "finished")
            db.change_collection_status(1, "finished")
            self.assertEqual(db.get_collection_slot(1).status, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "finished")
            self.assertEqual(
                db.db.query(CollectionEntry).filter_by(collection_id=first.id).count(), 1
            )
            self.assertEqual(
                db.db.query(CollectionEntry).filter_by(collection_id=second.id).count(), 0
            )

    def test_invalid_slot_settings_do_not_corrupt_either_collection(self):
        with self.db() as db:
            previous = db.get_collection_slot(2).settings_json
            for changes in (
                {"status": "broken"},
                {"settings_json": "not json"},
                {"settings_json": "[]"},
                {"settings_json": 123},
            ):
                with self.subTest(changes=changes):
                    with self.assertRaises(ValueError):
                        db.configure_collection_slot(2, **changes)
                    self.assertEqual(db.get_collection_slot(2).settings_json, previous)
                    self.assertEqual(db.get_collection_slot(1).status, "draft")

    def test_opening_and_closing_second_never_changes_first(self):
        with self.db() as db:
            db.change_collection_status(1, "open")
            db.change_collection_status(2, "open")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            db.change_collection_status(2, "closed")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_collection_slot(2).status, "closed")

    def test_invalid_transition_rolls_back_without_touching_other_slot(self):
        with self.db() as db:
            db.change_collection_status(1, "open")
            with self.assertRaises(ValueError):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_collection_slot(2).status, "draft")

    def test_second_collection_cannot_open_without_topic(self):
        with self.db() as db:
            first_before = db.get_collection_slot(1).status
            second = db.get_collection_slot(2)
            second.topic_id = None
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "привяжите топик"):
                db.change_collection_status(2, "open")
            self.assertEqual(db.get_collection_slot(1).status, first_before)
            self.assertEqual(db.get_collection_slot(2).status, "draft")

    def test_second_collection_cannot_finish_with_pending_receipt(self):
        with self.db() as db:
            db.change_collection_status(2, "open")
            second = db.get_collection_slot(2)
            db.db.add(CollectionEntry(
                collection_id=second.id, user_id=930001,
                role="donat", display_name="awaiting receipt",
                receipt_status="pending", receipt_file_id="telegram-file",
            ))
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "ожидающие чеки"):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "open")

    def test_second_receipt_cannot_be_approved_after_closure(self):
        with self.db() as db:
            db.change_collection_status(1, "open")
            db.change_collection_status(2, "open")
            second = db.get_collection_slot(2)
            db.db.add(CollectionEntry(
                collection_id=second.id, user_id=950001,
                role="donat", display_name="late receipt", tickets=1,
                total_price=10, receipt_status="pending",
                receipt_file_id="uploaded-check",
            ))
            db.db.commit()
            db.change_collection_status(2, "closed")
            with self.assertRaisesRegex(ValueError, "открытом реальном сборе"):
                db.review_collection_receipt(2, 950001, True)
            self.assertIsNone(db.get_collection_entry(2, 950001))
            archived = next(e for e in db.get_collection_two_archive() if e.user_id == 950001)
            self.assertEqual(archived.receipt_status, "pending")
            self.assertEqual(archived.receipt_file_id, "uploaded-check")
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_finishing_second_only_affects_second_and_requires_approval(self):
        with self.db() as db:
            db.change_collection_status(1, "open")
            db.change_collection_status(2, "open")
            second = db.get_collection_slot(2)
            db.db.add(CollectionEntry(
                collection_id=second.id, user_id=940001,
                role="guest", display_name="approved guest",
                is_guest=True, receipt_status="not_required",
                approved_at=datetime.utcnow(),
            ))
            db.db.commit()
            db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_collection_slot(2).status, "finished")
            self.assertEqual(db.db.query(CollectionEntry).filter_by(
                collection_id=second.id).count(), 0)

    def test_finish_second_without_confirmed_participants_fails(self):
        with self.db() as db:
            db.change_collection_status(2, "open")
            with self.assertRaisesRegex(ValueError, "без подтверждённых участников"):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "open")

    def test_legacy_auto_cleanup_preserves_second_collection_backups(self):
        from models import Backup
        from unittest.mock import patch
        from datetime import timedelta
        with self.db() as db:
            old = datetime.now() - timedelta(days=10)
            first = Backup(label="Первый сбор", data_json="[]", created_at=old)
            second = Backup(label="Сбор №2 — восстановление", data_json="{}", created_at=old)
            db.db.add_all([first, second])
            db.db.commit()
            with patch.dict(os.environ, {"SCM_AUTO_DELETE_BACKUPS": "true"}):
                removed = db.cleanup_old_backups(days=3)
            self.assertEqual(removed, 1)
            self.assertEqual(db.db.query(Backup).count(), 1)
            self.assertEqual(db.db.query(Backup).one().label, "Сбор №2 — восстановление")

    def test_empty_second_round_still_has_backup_before_reset(self):
        with self.db() as db:
            db.change_collection_status(1, "open")
            db.change_collection_status(2, "closed")
            db.change_collection_status(2, "draft")
            from models import Backup
            backups = db.db.query(Backup).all()
            # Closing now creates the first snapshot immediately, while
            # preparing the next round creates a second pre-reset snapshot.
            self.assertEqual(len(backups), 2)
            snapshots = [json.loads(backup.data_json) for backup in backups]
            self.assertTrue(all(s["format"] == "scm_collection_2_v1" for s in snapshots))
            self.assertTrue(all(s["entries"] == [] for s in snapshots))
            self.assertEqual({s["slot"]["status"] for s in snapshots}, {"draft", "closed"})
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_second_round_reset_preserves_first_and_creates_backup(self):
        with self.db() as db:
            first = db.get_collection_slot(1)
            second = db.get_collection_slot(2)
            db.db.add(CollectionEntry(
                collection_id=first.id, user_id=910001,
                role="guest", display_name="first", is_guest=True
            ))
            db.db.add(CollectionEntry(
                collection_id=second.id, user_id=920002,
                role="donat", display_name="second", tickets=1,
                receipt_status="approved",
            ))
            db.db.commit()
            db.change_collection_status(2, "open")
            db.change_collection_status(2, "closed")
            db.change_collection_status(2, "draft")
            self.assertEqual(db.get_collection_slot(1).status, "draft")
            self.assertEqual(db.db.query(CollectionEntry).filter_by(
                collection_id=first.id).count(), 1)
            self.assertEqual(db.db.query(CollectionEntry).filter_by(
                collection_id=second.id).count(), 0)
            from models import Backup
            copies = db.db.query(Backup).all()
            self.assertTrue(any('Сбор №2' in copy.label for copy in copies))


if __name__ == "__main__":
    unittest.main()
