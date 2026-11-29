"""Verify the startup source fingerprint distinguishes Bothost deployments."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from aiohttp.web_log import AccessLogger

from bot import _DEPLOY_SOURCE_FILES, deployment_source_fingerprint


class DeploymentFingerprintTests(unittest.TestCase):
    def test_file_content_change_alters_version_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in _DEPLOY_SOURCE_FILES:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("initial file", encoding="utf-8")
            first = deployment_source_fingerprint(root)
            self.assertEqual(len(first), 20)
            self.assertEqual(first, deployment_source_fingerprint(root))
            (root / "database.py").write_text("new database code", encoding="utf-8")
            self.assertNotEqual(first, deployment_source_fingerprint(root))
            # The former eight-file marker missed newly deployed Bank/Poker
            # interfaces even when the user was looking at an old UI.
            (root / "database.py").write_text("initial file", encoding="utf-8")
            (root / "bank.html").write_text("emerald new interface", encoding="utf-8")
            self.assertNotEqual(first, deployment_source_fingerprint(root))
            (root / "bank.html").write_text("initial file", encoding="utf-8")
            (root / "poker.html").write_text("ten-second table UI", encoding="utf-8")
            self.assertNotEqual(first, deployment_source_fingerprint(root))

    def test_missing_critical_module_is_not_reported_as_current(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(FileNotFoundError):
                deployment_source_fingerprint(folder)


class BothostHTTPAccessLogTests(unittest.TestCase):
    def test_successful_requests_not_logged_but_real_http_errors_still_are(self):
        from bot import ImportantHTTPAccessLogger
        import logging
        logger = ImportantHTTPAccessLogger(
            logging.getLogger("aiohttp.access"), '%a "%r" %s'
        )
        request = MagicMock()
        request.path = "/api/click"
        with patch.object(AccessLogger, "log") as parent_log:
            for status in (200, 201, 204, 301):
                logger.log(request, SimpleNamespace(status=status), 0.01)
            parent_log.assert_not_called()
            for status in (400, 401, 403, 404, 429, 500, 503):
                logger.log(request, SimpleNamespace(status=status), 0.01)
            self.assertEqual(parent_log.call_count, 7)

    def test_readiness_reports_optional_startup_failure(self):
        import json
        from clicker_api import make_app
        with patch("bank.install_routes", side_effect=RuntimeError("isolated startup failure")):
            app = make_app()
        route = next(r for r in app.router.routes()
                     if r.method == "GET" and r.resource.canonical == "/api/readiness")
        response = asyncio.run(route.handler(None))
        self.assertEqual(response.status, 503)
        payload = json.loads(response.text)
        self.assertFalse(payload["ready"])
        self.assertFalse(payload["modules"]["bank"])
        self.assertTrue(payload["modules"]["clicker"])

    def test_runtime_health_exposes_deployment_fingerprint(self):
        import json
        import os
        from clicker_api import make_app
        with patch.dict(os.environ, {"SCM_DEPLOY_FINGERPRINT":"testdeployment567890"}):
            app = make_app()
            health = next(
                route for route in app.router.routes()
                if route.method == "GET"
                and getattr(route.resource, "canonical", "") == "/api/health"
            )
            result = asyncio.run(health.handler(None))
            self.assertEqual(
                json.loads(result.text)["source_fingerprint"],
                "testdeployment567890",
            )


if __name__ == "__main__":
    unittest.main()

