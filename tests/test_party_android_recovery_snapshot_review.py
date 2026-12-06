import tempfile
import unittest
from pathlib import Path
from sqlalchemy import create_engine
from party_android_recovery_snapshot_review import open_copy,inspect_copy

class SnapshotReviewTests(unittest.TestCase):
    def test_existing_copy_is_read_only_and_no_user_ids_in_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'primary.db'
            engine=create_engine('sqlite:///'+str(path))
            with engine.begin() as conn:
                conn.exec_driver_sql('CREATE TABLE participants (user_id INTEGER PRIMARY KEY, balance INTEGER)')
                conn.exec_driver_sql('INSERT INTO participants VALUES (42,500)')
            engine.dispose()
            copy=open_copy('sqlite:///'+str(path))
            try:
                result=inspect_copy(copy,42,99,'participants')
                self.assertTrue(result['read_only'])
                self.assertFalse(result['release_allowed'])
                self.assertNotIn('source_uid',result['inventory'])
                self.assertEqual(result['inventory']['bindings'][0]['source_rows'],1)
                with copy.begin() as conn:
                    with self.assertRaises(Exception):
                        conn.exec_driver_sql('UPDATE participants SET balance=0')
            finally:
                copy.dispose()

    def test_remote_or_nonrehearsal_database_rejected(self):
        for url in ('postgresql://localhost/production','postgresql://remote/scm_rehearsal_primary','sqlite:///:memory:'):
            with self.assertRaises(ValueError):
                open_copy(url)
