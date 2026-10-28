"""Verify the startup source fingerprint distinguishes Bothost deployments."""
import tempfile
import unittest
from pathlib import Path

from bot import _DEPLOY_SOURCE_FILES, deployment_source_fingerprint


class DeploymentFingerprintTests(unittest.TestCase):
    def test_file_content_change_alters_version_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in _DEPLOY_SOURCE_FILES:
                (root / name).write_text("initial file", encoding="utf-8")
            first = deployment_source_fingerprint(root)
            self.assertEqual(len(first), 20)
            self.assertEqual(first, deployment_source_fingerprint(root))
            (root / "database.py").write_text("new database code", encoding="utf-8")
            self.assertNotEqual(first, deployment_source_fingerprint(root))

    def test_missing_critical_module_is_not_reported_as_current(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(FileNotFoundError):
                deployment_source_fingerprint(folder)


if __name__ == "__main__":
    unittest.main()
