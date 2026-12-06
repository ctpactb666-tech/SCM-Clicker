import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from party_android_rehearsal_restore import restore, validate_member


class RehearsalRestoreTests(unittest.TestCase):
    def test_reject_unsafe_destinations_before_connecting(self):
        for url in (
            "postgresql://localhost/production",
            "postgresql://remote/scm_rehearsal_test",
            "postgresql://localhost/scm_rehearsal_test?host=remote",
            "sqlite:///production.db",
        ):
            with self.subTest(url=url), patch("party_android_rehearsal_restore.create_engine") as engine:
                with self.assertRaisesRegex(ValueError, "isolated_postgresql_required"):
                    restore("unused.zip", url, "unused.db")
                engine.assert_not_called()

    def test_existing_clicker_destination_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "clicker.db"
            output.write_bytes(b"existing")
            with patch("party_android_rehearsal_restore.create_engine") as engine:
                with self.assertRaisesRegex(ValueError, "output_already_exists"):
                    restore("unused.zip", "postgresql://localhost/scm_rehearsal_test", output)
                engine.assert_not_called()
            self.assertEqual(output.read_bytes(), b"existing")

    def test_member_integrity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup.zip"
            payload = b'{"id":1}\n'
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("table.jsonl", payload)
            entry = {"member": "table.jsonl", "size": len(payload),
                     "sha256": hashlib.sha256(payload).hexdigest()}
            with zipfile.ZipFile(path) as archive:
                validate_member(archive, entry)
                for bad in (dict(entry, size=0), dict(entry, sha256="0" * 64)):
                    with self.assertRaisesRegex(ValueError, "backup_integrity_failure"):
                        validate_member(archive, bad)


if __name__ == "__main__":
    unittest.main()
