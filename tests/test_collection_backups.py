"""Backup isolation and restore regression tests for SCM collection #1/#2."""
import asyncio
import json
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from database import Database
from models import init_db, Backup


class CollectionBackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with Database() as db:
            db.configure_collection_slot(
                1, status="draft", chat_id=-100111, topic_id=11,
            )
            db.configure_collection_slot(
                2, status="draft", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "auto_open": True, "start_time": "21:00",
                    "ticket_price": 100, "ruby_price": 50,
                    "max_donat": 15, "max_ruby": 4, "max_guest": 3,
                }),
            )
            for slot in (1, 2):
                for user in (998810001, 998810002, 998810003):
                    entry = db.get_collection_entry(slot, user)
                    if entry is not None:
                        db.db.delete(entry)
            db.db.commit()

    def test_auto_open_creates_exactly_one_snapshot_with_local_time(self):
        with Database() as db:
            local_now = datetime(2026, 10, 21, 21, 0, tzinfo=ZoneInfo("Europe/Moscow"))
            before = {b.id for b in db.get_named_collection_backups(2, 100)}
            self.assertEqual(
                db.auto_open_collection_two_if_due(local_now), (-100222, 22)
            )
            after = [b for b in db.get_named_collection_backups(2, 100)
                     if b.id not in before]
            self.assertEqual(len(after), 1)
            self.assertIn("Сбор №2 — 21:00", after[0].label)
            self.assertIn("Автостарт", after[0].label)
            payload = json.loads(after[0].data_json)
            self.assertEqual(payload["slot"], 2)
            self.assertEqual(payload["status"], "open")
            self.assertEqual(payload["entries"], [])
            self.assertIsNone(db.auto_open_collection_two_if_due(local_now))
            self.assertEqual(
                len([b for b in db.get_named_collection_backups(2, 100)
                     if b.id not in before]), 1
            )

    def test_open_close_transition_snapshots_and_preserves_slot_one(self):
        with Database() as db:
            before = {b.id for b in db.get_named_collection_backups(2, 100)}
            db.change_collection_status(2, "open")
            db.upsert_collection_entry(
                2, 998810001, role="donat", tickets=3,
                total_price=300, receipt_status="pending",
            )
            db.change_collection_status(2, "closed")
            after = [b for b in db.get_named_collection_backups(2, 100)
                     if b.id not in before]
            self.assertEqual(len(after), 2)
            self.assertEqual(db.get_collection_slot(1).status, "draft")
            self.assertEqual(db.get_collection_slot(2).status, "closed")
            close = next(x for x in after if "Перед закрытием" in x.label)
            self.assertEqual(json.loads(close.data_json)["entries"][0]["tickets"], 3)

    def test_restore_replaces_only_second_collection_and_settings(self):
        with Database() as db:
            db.change_collection_status(2, "open")
            db.upsert_collection_entry(
                1, 998810001, role="guest", is_guest=True,
                receipt_status="not_required",
            )
            db.upsert_collection_entry(
                2, 998810001, role="donat", tickets=3,
                total_price=300, receipt_status="approved",
            )
            saved = db.create_collection_backup(2, "Контрольная копия")
            db.upsert_collection_entry(
                2, 998810001, role="ruby", tickets=0,
                ruby_amount=5, receipt_status="rejected",
            )
            db.upsert_collection_entry(
                2, 998810002, role="guest", is_guest=True,
                receipt_status="not_required",
            )
            db.set_collection_two_time("23:00")
            db.change_collection_status(2, "closed")
            self.assertEqual(db.restore_collection_backup(saved.id), 1)
            self.assertEqual(db.get_collection_entry(2, 998810001).role, "donat")
            self.assertEqual(db.get_collection_entry(2, 998810001).tickets, 3)
            self.assertIsNone(db.get_collection_entry(2, 998810002))
            self.assertEqual(db.get_collection_entry(1, 998810001).role, "guest")
            self.assertEqual(db.get_collection_two_time(), "21:00")
            self.assertEqual(db.get_collection_slot(2).status, "open")
            self.assertEqual(db.get_collection_slot(2).topic_id, 22)
            self.assertEqual(db.get_collection_slot(1).status, "draft")

    def test_corrupt_backup_does_not_delete_current_entries(self):
        with Database() as db:
            db.change_collection_status(2, "open")
            db.upsert_collection_entry(2, 998810003, role="guest", is_guest=True)
            backup = db.create_collection_backup(2, "Некорректные данные")
            data = json.loads(backup.data_json)
            data["entries"][0]["user_id"] = "not-an-id"
            backup.data_json = json.dumps(data, ensure_ascii=False)
            db.db.commit()
            with self.assertRaises(ValueError):
                db.restore_collection_backup(backup.id)
            self.assertIsNotNone(db.get_collection_entry(2, 998810003))

    def test_slot_one_keeps_compatible_legacy_format_and_label(self):
        with Database() as db:
            backup = db.create_collection_backup(
                1, "Старт", time_override="14:00",
            )
            self.assertIn("Сбор №1 — 14:00", backup.label)
            self.assertIsInstance(json.loads(backup.data_json), list)

    def test_active_collections_get_periodic_snapshots(self):
        from collection_scheduler import collection_backup_watchdog

        with Database() as db:
            db.set_setting("collection_open", "1")
            db.configure_collection_slot(2, status="open")
            for number in (1, 2):
                last = db.get_named_collection_backups(number, limit=1)
                if last:
                    last[0].created_at = datetime.now() - timedelta(hours=1)
            db.db.commit()
            before = {
                number: {b.id for b in db.get_named_collection_backups(number, 100)}
                for number in (1, 2)
            }

        # One watchdog iteration, then emulate normal task cancellation.
        with patch("collection_scheduler.asyncio.sleep", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(collection_backup_watchdog(interval_seconds=900))

        with Database() as db:
            for number in (1, 2):
                new = [b for b in db.get_named_collection_backups(number, 100)
                       if b.id not in before[number]]
                self.assertEqual(len(new), 1)
                self.assertIn("Автосохранение", new[0].label)
            db.set_setting("collection_open", "0")

    def test_collection_backups_survive_ordinary_three_day_cleanup(self):
        with Database() as db:
            keep = db.create_collection_backup(2, "Сохраняемый")
            remove = db.create_backup("Старый служебный")
            old = datetime.now() - timedelta(days=10)
            keep.created_at = old
            remove.created_at = old
            keep_id, remove_id = keep.id, remove.id
            db.db.commit()
            db.cleanup_old_backups(days=3)
            self.assertIsNotNone(db.get_backup(keep_id))
            self.assertIsNone(db.get_backup(remove_id))


if __name__ == "__main__":
    unittest.main()
