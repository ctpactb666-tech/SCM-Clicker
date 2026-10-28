"""Regression checks for the Clicker null-profile startup failure.

No credentials, network or live account are needed.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "index.html").read_text(encoding="utf-8")
API = (ROOT / "clicker_api.py").read_text(encoding="utf-8")


class TestClickerStartup(unittest.TestCase):
    def test_empty_profile_rejected_before_rendering_balance(self):
        self.assertIn("function validGameState(s)", HTML)
        self.assertIn("if(!validGameState(s))throw stateUnavailable();", HTML)
        self.assertIn("const fresh=await restoreGameState();", HTML)
        self.assertNotIn("state=await api('/api/me');apply(state)", HTML)

    def test_recovery_uses_only_get_and_auth_without_repeating_payments(self):
        fragment = HTML.split("async function restoreGameState(){", 1)[1].split(
            "\nasync function applyActionState", 1
        )[0]
        self.assertIn("/api/me", fragment)
        self.assertIn("/api/auth/session", fragment)
        self.assertIn("health.service==='scm-clicker'", fragment)
        self.assertNotIn("method:'POST'", fragment)
        self.assertIn("pendingUpgradeRequests.delete(k);", HTML)
        self.assertIn("await applyActionState(d&&d.state);", HTML)

    def test_visible_reconnect_on_failed_start(self):
        self.assertIn('id="startupStatus"', HTML)
        self.assertIn('id="startupRetry"', HTML)
        self.assertIn("function startupStatus(", HTML)
        self.assertIn("startupStatus('⚠️ '+message", HTML)

    def test_server_never_intentionally_returns_null_profile(self):
        fragment = API.split("async def me(req):", 1)[1].split(
            "\ndef dispatch_pending_tap_credits", 1
        )[0]
        self.assertIn("CLICKER_INVALID_PROFILE", fragment)
        self.assertIn('return j({"error": "Не удалось получить профиль SCM Clicker.', fragment)
        self.assertIn("503)", fragment)

    @unittest.skipUnless(shutil.which("node"), "Node.js optional in this environment")
    def test_inline_javascript_parses(self):
        script = HTML.split("<script>\n", 1)[1].rsplit("\n</script>", 1)[0]
        with tempfile.NamedTemporaryFile(suffix=".js", mode="w", encoding="utf-8") as f:
            f.write(script)
            f.flush()
            completed = subprocess.run(
                ["node", "--check", f.name], capture_output=True, text=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()
