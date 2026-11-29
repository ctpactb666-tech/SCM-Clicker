"""Read-only combined SCM Bot/Clicker ZIP export regression tests."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, insert

from combined_backup import (
    FORMAT, MANIFEST_MEMBER, SQLITE_MEMBER,
    create_combined_backup, restore_combined_backup_to_empty, validate_combined_backup,
)


class CombinedBackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="scm_test_combined_")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bot_path = self.root / "scm_bot.db"
        self.clicker_path = self.root / "clicker.db"
        self.archive_path = self.root / "export.zip"
        self.engine = create_engine(f"sqlite:///{self.bot_path}")
        self.addCleanup(self.engine.dispose)

        metadata = MetaData()
        self.slots = Table(
            "collection_slots", metadata,
            Column("id", Integer, primary_key=True),
            Column("slot_number", Integer, nullable=False),
            Column("status", String),
        )
        self.entries = Table(
            "collection_entries", metadata,
            Column("id", Integer, primary_key=True),
            Column("collection_id", Integer, nullable=False),
            Column("user_id", Integer, nullable=False),
            Column("receipt_status", String),
            Column("receipt_file_id", String),
        )
        self.settings = Table(
            "settings", metadata,
            Column("id", Integer, primary_key=True),
            Column("key", String),
            Column("value", String),
        )
        metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(self.slots), [
                {"id": 1, "slot_number": 1, "status": "open"},
                {"id": 2, "slot_number": 2, "status": "open"},
            ])
            conn.execute(insert(self.entries), [
                {"id": 1, "collection_id": 1, "user_id": 101},
                {"id": 2, "collection_id": 2, "user_id": 202},
            ])
            conn.execute(insert(self.settings), [{"id": 1, "key": "party_time", "value": "14:00"}])

        self.clicker_writer = sqlite3.connect(self.clicker_path)
        self.addCleanup(self.clicker_writer.close)
        self.clicker_writer.execute("PRAGMA journal_mode=WAL")
        self.clicker_writer.execute(
            "CREATE TABLE clicker_players (user_id INTEGER PRIMARY KEY, taps INTEGER)"
        )
        self.clicker_writer.execute(
            "INSERT INTO clicker_players VALUES (101, 500)"
        )
        self.clicker_writer.commit()

    @property
    def clicker_url(self):
        return f"sqlite:///{self.clicker_path}"

    def test_exports_both_collection_slots_and_wal_consistent_clicker(self):
        manifest = create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        self.assertEqual(FORMAT, manifest["format"])
        self.assertEqual(manifest, validate_combined_backup(self.archive_path))
        self.assertNotIn("DATABASE_URL", json.dumps(manifest))
        self.assertNotIn(str(self.bot_path), json.dumps(manifest))
        self.assertEqual({"collection_slots", "collection_entries", "settings"},
                         {x["name"] for x in manifest["bot"]["tables"]})
        with zipfile.ZipFile(self.archive_path) as bundle:
            entries = next(x for x in manifest["bot"]["tables"] if x["name"] == "collection_entries")
            rows = [json.loads(line) for line in bundle.read(entries["member"]).splitlines()]
            self.assertEqual({101, 202}, {row["user_id"] for row in rows})
            # WAL has not been explicitly checkpointed. The backup must include it.
            copied_db = self.root / "standalone.sqlite3"
            copied_db.write_bytes(bundle.read(SQLITE_MEMBER))
        with sqlite3.connect(copied_db) as conn:
            self.assertEqual(500, conn.execute(
                "SELECT taps FROM clicker_players WHERE user_id=101"
            ).fetchone()[0])

    def test_backup_roundtrip_preserves_distinct_receipt_statuses_and_slots(self):
        # The same user has different payment decisions in two collections.
        with self.engine.begin() as conn:
            conn.execute(self.entries.delete())
            conn.execute(insert(self.entries), [
                {"id": 11, "collection_id": 1, "user_id": 555,
                 "receipt_status": "approved", "receipt_file_id": "approved-file"},
                {"id": 12, "collection_id": 2, "user_id": 555,
                 "receipt_status": "pending", "receipt_file_id": "pending-file"},
            ])
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        restored_engine = self._empty_bot_engine("receipt_isolation_bot.db")
        restored_clicker = self.root / "receipt_isolation_clicker.db"
        restore_combined_backup_to_empty(
            restored_engine, self.archive_path, restored_clicker
        )
        with restored_engine.connect() as conn:
            rows = conn.execute(self.entries.select()).mappings().all()
            self.assertEqual({
                row["collection_id"]: (
                    row["user_id"], row["receipt_status"], row["receipt_file_id"]
                ) for row in rows
            }, {
                1: (555, "approved", "approved-file"),
                2: (555, "pending", "pending-file"),
            })
        with sqlite3.connect(restored_clicker) as conn:
            self.assertEqual(500, conn.execute(
                "SELECT taps FROM clicker_players WHERE user_id=101"
            ).fetchone()[0])

    def test_tampered_member_is_rejected(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        changed = self.root / "tampered.zip"
        with zipfile.ZipFile(self.archive_path) as source, zipfile.ZipFile(changed, "w") as target:
            for member in source.namelist():
                data = source.read(member)
                if member == SQLITE_MEMBER:
                    data = bytes([data[0] ^ 0xff]) + data[1:]
                target.writestr(member, data)
        with self.assertRaisesRegex(ValueError, "checksum"):
            validate_combined_backup(changed)

    def test_missing_clicker_never_creates_empty_database(self):
        self.clicker_writer.close()
        self.clicker_path.unlink()
        with self.assertRaises(FileNotFoundError):
            create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        self.assertFalse(self.archive_path.exists())
        self.assertFalse(self.clicker_path.exists())

    def test_fail_if_destination_already_exists(self):
        self.archive_path.write_text("existing export", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        self.assertEqual("existing export", self.archive_path.read_text(encoding="utf-8"))

    def test_export_never_overwrites_file_created_during_snapshot(self):
        from combined_backup import validate_combined_backup as validate
        def competing_export(path):
            manifest = validate(path)
            self.archive_path.write_bytes(b"existing competing export")
            return manifest
        with patch("combined_backup.validate_combined_backup", side_effect=competing_export):
            with self.assertRaises(FileExistsError):
                create_combined_backup(self.engine,self.clicker_url,self.archive_path)
        self.assertEqual(self.archive_path.read_bytes(),b"existing competing export")

    def _empty_bot_engine(self, name):
        target_engine = create_engine(f"sqlite:///{self.root / name}")
        self.addCleanup(target_engine.dispose)
        self.slots.metadata.create_all(target_engine)
        return target_engine

    def test_offline_restore_only_into_new_empty_databases(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        target_engine = self._empty_bot_engine("restored_bot.db")
        restored_clicker = self.root / "restored_clicker.db"
        restored = restore_combined_backup_to_empty(
            target_engine, self.archive_path, restored_clicker
        )
        self.assertEqual(FORMAT, restored["format"])
        with target_engine.connect() as conn:
            rows = conn.execute(self.slots.select()).mappings().all()
            self.assertEqual({1, 2}, {row["slot_number"] for row in rows})
            self.assertEqual({101, 202}, {
                row["user_id"] for row in conn.execute(self.entries.select()).mappings()
            })
        with sqlite3.connect(restored_clicker) as conn:
            self.assertEqual(500, conn.execute(
                "SELECT taps FROM clicker_players WHERE user_id=101"
            ).fetchone()[0])

    def test_offline_restore_rejects_existing_clicker_without_bot_changes(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        target_engine = self._empty_bot_engine("empty_bot.db")
        existing = self.root / "existing_clicker.db"
        existing.write_bytes(b"leave this file alone")
        with self.assertRaises(FileExistsError):
            restore_combined_backup_to_empty(target_engine, self.archive_path, existing)
        self.assertEqual(b"leave this file alone", existing.read_bytes())
        with target_engine.connect() as conn:
            self.assertEqual(0, len(conn.execute(self.entries.select()).all()))

    def test_offline_restore_rejects_nonempty_bot_and_removes_staging(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        target_engine = self._empty_bot_engine("occupied_bot.db")
        with target_engine.begin() as conn:
            conn.execute(insert(self.settings), [{"id": 99, "key": "protected", "value": "keep"}])
        restored_clicker = self.root / "must_not_exist.db"
        with self.assertRaisesRegex(ValueError, "empty"):
            restore_combined_backup_to_empty(target_engine, self.archive_path, restored_clicker)
        self.assertFalse(restored_clicker.exists())
        with target_engine.connect() as conn:
            self.assertEqual("keep", conn.execute(self.settings.select()).mappings().one()["value"])

    def test_corrupt_archive_cannot_modify_empty_restore_target(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        corrupted = self.root / "corrupt_restore.zip"
        with zipfile.ZipFile(self.archive_path) as source, zipfile.ZipFile(corrupted, "w") as target:
            for member in source.namelist():
                data = source.read(member)
                if member == SQLITE_MEMBER:
                    data = bytes([data[0] ^ 0xff]) + data[1:]
                target.writestr(member, data)
        target_engine = self._empty_bot_engine("corrupt_target_bot.db")
        target_clicker = self.root / "corrupt_target_clicker.db"
        with self.assertRaises(ValueError):
            restore_combined_backup_to_empty(
                target_engine, corrupted, target_clicker
            )
        self.assertFalse(target_clicker.exists())
        with target_engine.connect() as conn:
            self.assertEqual([], conn.execute(self.entries.select()).all())
            self.assertEqual([], conn.execute(self.slots.select()).all())

    def test_restoring_same_archive_twice_must_not_overwrite_existing_data(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        target_engine = self._empty_bot_engine("one_time_bot.db")
        restored_clicker = self.root / "one_time_clicker.db"
        restore_combined_backup_to_empty(target_engine, self.archive_path, restored_clicker)
        with self.assertRaises(FileExistsError):
            restore_combined_backup_to_empty(target_engine, self.archive_path, restored_clicker)

    def test_no_surprise_member_or_zip_traversal(self):
        create_combined_backup(self.engine, self.clicker_url, self.archive_path)
        bad_zip = self.root / "extra.zip"
        with zipfile.ZipFile(self.archive_path) as source, zipfile.ZipFile(bad_zip, "w") as dest:
            for member in source.namelist():
                dest.writestr(member, source.read(member))
            dest.writestr("../unexpected.txt", "unsafe")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            validate_combined_backup(bad_zip)


if __name__ == "__main__":
    unittest.main()
