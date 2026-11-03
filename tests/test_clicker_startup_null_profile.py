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
    def test_profile_request_establishes_session_without_separate_auth_request(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        import clicker_api as api
        state={'user_id':1234,'e':20,'energy':5,'max_energy':1000}
        req=SimpleNamespace(headers={'X-Telegram-Init-Data':'signed'})
        with (patch.object(api,'auth',return_value=(1234,{'id':1234})),
              patch.object(api,'SessionLocal',return_value=MagicMock()),
              patch.object(api,'dispatch_pending_tap_credits',return_value={'remaining':0}),
              patch.object(api,'reconcile_bot_purchases'),
              patch.object(api,'payload',return_value=state),
              patch.object(api,'valid_init',return_value={'id':1234}),
              patch.object(api,'BOT_TOKEN','test-token-only')):
            response=asyncio.run(api.me(req))
            cookie=response.cookies[api.SESSION_COOKIE]
            self.assertTrue(cookie['secure'])
            self.assertTrue(cookie['httponly'])
            self.assertEqual(api._session_user(SimpleNamespace(
                cookies={api.SESSION_COOKIE:cookie.value},headers={})),1234)

    def test_new_account_reads_authoritative_balance_only_once(self):
        from unittest.mock import patch
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        import clicker_api as api
        engine=create_engine('sqlite:///:memory:')
        self.addCleanup(engine.dispose)
        api.Base.metadata.create_all(engine)
        with (sessionmaker(bind=engine)() as db,
              patch.object(api,'profile',return_value=None),
              patch.object(api,'core_balance',return_value=123) as balance):
            row=api.account(db,1234)
            self.assertEqual(row.e_balance,123)
            balance.assert_called_once()

    @unittest.skipUnless(shutil.which('node'), 'Node.js required')
    def test_first_launch_requests_only_profile_and_shows_compact_loading(self):
        code=HTML[HTML.index('let startupInFlight='):HTML.index('function applyAdminPermGating(')]
        harness="""
const assert=require('node:assert/strict');let state=null,calls=[];
const tg={initData:'signed'},document={querySelectorAll:()=>[]};
const startupStatus=()=>{},openUser=()=>{},reportClientError=()=>{};
const api=async path=>{calls.push(path);return {user_id:1,energy:1,max_energy:10,e:10}};
async function restoreGameState(){return api('/api/me')}
function apply(s){state=s}
"""
        result=subprocess.run(['node','-'],input=harness+code+
            "load().then(()=>assert.deepEqual(calls,['/api/me'])).catch(e=>{console.error(e);process.exit(1)})",
            text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn("startupStatus('Загрузка…',true)",HTML)
        self.assertNotIn('Подключение к SCM Clicker и загрузка профиля',HTML)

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
