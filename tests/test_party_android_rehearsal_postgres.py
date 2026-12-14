import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from party_android_rehearsal_restore import restore
from combined_backup import SQLITE_MEMBER


class RestoreDestinationGuardTests(unittest.TestCase):
    def test_existing_database_and_sidecars_are_preserved(self):
        url = "postgresql://localhost/scm_rehearsal_guard_test"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "restored.db"
            for suffix in ("", "-wal", "-shm", "-journal"):
                with self.subTest(suffix=suffix):
                    existing = output.with_name(output.name + suffix)
                    existing.write_bytes(b"existing data")
                    with self.assertRaisesRegex(ValueError, "output_already_exists"):
                        restore(Path(directory) / "missing.zip", url, output)
                    self.assertEqual(existing.read_bytes(), b"existing data")
                    existing.unlink()

    def test_non_rehearsal_database_rejected_before_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for url in ("postgresql://localhost/scm_production",
                        "postgresql://remote.example/scm_rehearsal_test",
                        "postgresql://localhost/scm_rehearsal_test?host=remote.example"):
                with self.subTest(url=url):
                    with self.assertRaisesRegex(ValueError, "isolated_postgresql_required"):
                        restore(root / "missing.zip", url, root / "restored.db")


@unittest.skipUnless(os.getenv("SCM_RESTORE_TEST_URL"), "isolated PostgreSQL fixture required")
class RestorePostgresTests(unittest.TestCase):
    def test_restore_and_rollback(self):
        url = os.environ["SCM_RESTORE_TEST_URL"]
        parsed = make_url(url)
        self.assertEqual(parsed.get_backend_name(), "postgresql")
        self.assertIn(parsed.host, ("localhost", "127.0.0.1", "::1"))
        self.assertEqual(parsed.database, "scm_rehearsal_restore_test")
        self.assertFalse(parsed.query)
        engine = create_engine(url)
        try:
            with engine.begin() as conn:
                conn.exec_driver_sql("CREATE TABLE restore_account (id SERIAL PRIMARY KEY, balance BIGINT NOT NULL)")
                conn.exec_driver_sql("CREATE TABLE restore_ledger (id SERIAL PRIMARY KEY, account_id INTEGER REFERENCES restore_account(id), amount BIGINT NOT NULL)")
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "source.db"
                with sqlite3.connect(source) as db:
                    db.execute("CREATE TABLE wallet (id INTEGER PRIMARY KEY, balance INTEGER)")
                    db.execute("INSERT INTO wallet VALUES (1, 773)")
                def backup(bad):
                    path = root / "backup.zip"
                    with zipfile.ZipFile(path, "w") as archive:
                        def member(name, data):
                            archive.writestr(name, data)
                            return dict(member=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())
                        tables = []
                        for name, row in (
                            ("restore_account", dict(id=41, balance=1009358)),
                            ("restore_ledger", dict(id=9, account_id=999 if bad else 41, amount=773)),
                        ):
                            entry = member("bot/tables/" + name + ".jsonl", (json.dumps(row) + "\n").encode())
                            tables.append(dict(entry, name=name, schema="public", columns=list(row), rows=1))
                        archive.writestr("manifest.json", json.dumps(dict(format="SCM_COMBINED_BACKUP_V1", bot=dict(dialect="postgresql", tables=tables), clicker=member(SQLITE_MEMBER, source.read_bytes()))))
                    return path
                output = root / "restored.db"
                from sqlalchemy.exc import IntegrityError
                with self.assertRaises(IntegrityError):
                    restore(backup(True), url, output)
                self.assertFalse(output.exists())
                with engine.connect() as conn:
                    self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM restore_account").scalar(), 0)
                # Simulate a database trigger silently changing a monetary value.
                with engine.begin() as conn:
                    conn.exec_driver_sql("CREATE FUNCTION restore_corrupt_balance() RETURNS trigger LANGUAGE plpgsql AS $restore$ BEGIN NEW.balance := NEW.balance + 1; RETURN NEW; END; $restore$")
                    conn.exec_driver_sql("CREATE TRIGGER restore_corrupt BEFORE INSERT ON restore_account FOR EACH ROW EXECUTE FUNCTION restore_corrupt_balance()")
                with self.assertRaisesRegex(ValueError, "restored_content_mismatch"):
                    restore(backup(False), url, output)
                self.assertFalse(output.exists())
                with engine.begin() as conn:
                    self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM restore_account").scalar(), 0)
                    self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM restore_ledger").scalar(), 0)
                    conn.exec_driver_sql("DROP TRIGGER restore_corrupt ON restore_account")
                    conn.exec_driver_sql("DROP FUNCTION restore_corrupt_balance()")
                with engine.begin() as conn:
                    conn.exec_driver_sql("CREATE TABLE restore_new_feature (id INTEGER PRIMARY KEY)")
                with self.assertRaisesRegex(ValueError, "schema_table_mismatch"):
                    restore(backup(False), url, output)
                self.assertFalse(output.exists())
                with engine.begin() as conn:
                    conn.exec_driver_sql("INSERT INTO restore_new_feature VALUES (1)")
                with self.assertRaisesRegex(ValueError, "destination_not_empty"):
                    restore(backup(False), url, output, allow_empty_extra_tables=True)
                self.assertFalse(output.exists())
                with engine.begin() as conn:
                    conn.exec_driver_sql("DELETE FROM restore_new_feature")
                self.assertEqual(restore(backup(False), url, output, allow_empty_extra_tables=True)["rows"], 2)
                with engine.connect() as conn:
                    self.assertEqual(conn.exec_driver_sql("SELECT count(*) FROM restore_new_feature").scalar(), 0)
                with engine.begin() as conn:
                    self.assertEqual(conn.exec_driver_sql("SELECT balance FROM restore_account WHERE id=41").scalar(), 1009358)
                    self.assertEqual(conn.exec_driver_sql("SELECT amount FROM restore_ledger WHERE id=9").scalar(), 773)
                    self.assertEqual(conn.exec_driver_sql("INSERT INTO restore_account(balance) VALUES (0) RETURNING id").scalar(), 42)
                self.assertEqual(output.read_bytes(), source.read_bytes())
        finally:
            engine.dispose()
