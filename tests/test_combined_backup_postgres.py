"""PostgreSQL repeatable-read backup and isolated restore integration tests.

Runs only in CI when COMBINED_BACKUP_TEST_DATABASE_URL is configured.
Never connects to the user's production PostgreSQL instance.
"""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile

from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, event, insert, select, text
from sqlalchemy.engine import make_url

from combined_backup import create_combined_backup, restore_combined_backup_to_empty, validate_combined_backup


@unittest.skipUnless(os.getenv("COMBINED_BACKUP_TEST_DATABASE_URL"),
                     "Separate PostgreSQL test service is not configured")
class CombinedBackupPostgreSQLIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base_url = make_url(os.environ["COMBINED_BACKUP_TEST_DATABASE_URL"])
        cls.source_url = base_url.set(database="scm_bundle_source")
        cls.target_url = base_url.set(database="scm_bundle_target")
        cls.admin_engine = create_engine(base_url)
        with cls.admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("CREATE DATABASE scm_bundle_source"))
            conn.execute(text("CREATE DATABASE scm_bundle_target"))
        cls.source = create_engine(cls.source_url)
        cls.target = create_engine(cls.target_url)
        cls.metadata = MetaData()
        cls.slots = Table(
            "collection_slots", cls.metadata,
            Column("id", Integer, primary_key=True),
            Column("slot_number", Integer, nullable=False),
        )
        cls.settings = Table(
            "settings", cls.metadata,
            Column("id", Integer, primary_key=True),
            Column("key", String, nullable=False),
            Column("value", String, nullable=False),
        )
        cls.metadata.create_all(cls.source)
        cls.metadata.create_all(cls.target)
        with cls.source.begin() as conn:
            conn.execute(insert(cls.slots), [
                {"slot_number": 1}, {"slot_number": 2}
            ])
            conn.execute(insert(cls.settings), [{
                "key": "party_time", "value": "14:00"
            }])

    @classmethod
    def tearDownClass(cls):
        for engine in (cls.source, cls.target, cls.admin_engine):
            engine.dispose()

    def test_repeatable_read_and_restore_into_separate_postgresql_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clicker_db = root / "clicker_source.sqlite3"
            with sqlite3.connect(clicker_db) as conn:
                conn.execute("CREATE TABLE balances (user_id INTEGER PRIMARY KEY, e INTEGER)")
                conn.execute("INSERT INTO balances VALUES (13, 100)")
            archive_path = root / "both.zip"
            triggered = []

            def concurrent_writer(conn, cursor, statement, parameters, context, many):
                if triggered or 'FROM settings' not in statement:
                    return
                triggered.append(True)
                # Another transaction writes while the source read-only,
                # REPEATABLE READ snapshot is already established.
                with create_engine(self.source_url).begin() as writer:
                    writer.execute(
                        text("UPDATE settings SET value=:new_value WHERE key=:key"),
                        {"new_value": "21:00", "key": "party_time"},
                    )

            event.listen(self.source, "before_cursor_execute", concurrent_writer)
            try:
                manifest = create_combined_backup(
                    self.source, f"sqlite:///{clicker_db}", archive_path
                )
            finally:
                event.remove(self.source, "before_cursor_execute", concurrent_writer)
            self.assertEqual("postgresql", manifest["bot"]["dialect"])
            self.assertEqual(manifest, validate_combined_backup(archive_path))
            self.assertTrue(triggered, "The concurrent-writer hook never ran")
            with zipfile.ZipFile(archive_path) as z:
                settings_member = next(t["member"] for t in manifest["bot"]["tables"]
                                       if t["name"] == "settings")
                exported_settings = [json.loads(line) for line in z.read(settings_member).splitlines()]
                self.assertEqual("14:00", exported_settings[0]["value"])
            with self.source.connect() as conn:
                self.assertEqual("21:00", conn.execute(select(self.settings.c.value)).scalar())

            clicker_restored = root / "clicker_restored.sqlite3"
            restore_combined_backup_to_empty(self.target, archive_path, clicker_restored)
            with self.target.begin() as conn:
                self.assertEqual({1, 2}, {
                    row[0] for row in conn.execute(select(self.slots.c.slot_number))
                })
                self.assertEqual("14:00", conn.execute(select(self.settings.c.value)).scalar())
                # The source IDs were restored explicitly. Next insert must
                # use the following PostgreSQL sequence value, not collide.
                new_id = conn.execute(
                    insert(self.slots).values(slot_number=3).returning(self.slots.c.id)
                ).scalar_one()
                self.assertGreater(new_id, 2)
            with sqlite3.connect(clicker_restored) as conn:
                self.assertEqual(100, conn.execute("SELECT e FROM balances WHERE user_id=13").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
