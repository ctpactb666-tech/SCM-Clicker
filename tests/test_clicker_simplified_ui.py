"""SCM Clicker gameplay only: no friends, gifts, roster or achievements."""
import asyncio
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import clicker_api as api


class ClickerSimplifiedUiTests(unittest.TestCase):
    def test_main_miniapp_removes_gifts_role_and_peer_transfer(self):
        source = (Path(__file__).resolve().parent.parent / "index.html").read_text("utf-8")
        for banned in (
            'id="gifts"', 'data-user="gifts"', 'data-view="admin-gifts"',
            'id="profileBotStatus"', 'Ожидает выбора роли',
            'id="recipient"', '/api/gifts', '/api/transfer',
            'id="myGiftsShowcase"', 'id="friendPendingCard"',
            'id="statFriends"', 'id="achievementList"', 'id="gatherList"',
            'loadFriendsList()', '/api/achievements', '/api/friends',
            'id="quickTasks"', 'class="rightcol"', 'loadTasksQuick',
            'bindChatInput', 'voiceRecorder', 'sendCommissionPercent',
            'giftgrid{', 'giftcard{', '.private-user{', '.profile-action-btn{',
            '.ach-tile{', '.mini-nav{',
        ):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, source)
        for removed in (
            'syncToMainBot()', 'id="syncMainBotCard"', 'id="botSyncAction"',
            'id="syncMainBotButton"', "loadRating('week'", "loadRating('month'",
            '>Недельный</button>', '>Месячный</button>', '>Всего</button>',
        ):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, source)
        for kept in (
            'id="statTaps"', 'id="statEarned"', 'id="statRank"',
            'id="taskGrid"',
            "openUser('rating')", "openUser('upgrades')",
            "loadRating()", "/api/leaderboard?period=all",
            'Общий рейтинг', 'Игроки и администраторы · только Е за ручные и автоматические тапы',
        ):
            with self.subTest(kept=kept):
                self.assertIn(kept, source)

    def test_clicker_profile_api_does_not_restore_pending_role_label(self):
        import inspect
        source = inspect.getsource(api.payload)
        self.assertNotIn("Ожидает выбора роли", "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#")))
        self.assertIn("'pending':''", source)

    def test_mobile_bottom_tabs_are_four_equal_safe_area_buttons(self):
        import re
        source = (Path(__file__).resolve().parent.parent / "index.html").read_text("utf-8")
        match = re.search(r'<nav class="bottom" id="bottomNav"[^>]*>(.*?)</nav>',
                          source, flags=re.S)
        self.assertIsNotNone(match)
        buttons = re.findall(r'<button[^>]+data-user="([^"]+)"[^>]*>', match.group(1))
        self.assertEqual(buttons, ["clicker", "upgrades", "profile", "rating"])
        self.assertEqual(match.group(1).count('class="bottom-label"'), 4)
        self.assertIn("grid-template-columns:repeat(4,minmax(0,1fr))", source)
        self.assertNotIn("grid-template-columns:repeat(5,1fr);position:fixed", source)
        self.assertIn("height:calc(82px + var(--safe-bottom))", source)
        self.assertIn("padding:10px 10px calc(104px + var(--safe-bottom))", source)
        self.assertIn(".bottom.admin-hidden{display:none}", source)
        self.assertIn("@media(max-width:360px)", source)
        self.assertIn("aria-current=\"page\"", match.group(1))
        self.assertIn("b.removeAttribute('aria-current')", source)

    def test_avatar_fallback_and_opaque_script_logs_are_nonfatal(self):
        source = (Path(__file__).resolve().parent.parent / "index.html").read_text("utf-8")
        self.assertIn("const avatarFailures=new Map()",source)
        self.assertIn("if(!Number.isSafeInteger(id)||id<=0||(avatarFailures.get(id)||0)>Date.now())",source)
        self.assertIn("avatarFailures.set(${id},Date.now()+60000)",source)
        self.assertIn('class="avatar-fallback"',source)
        self.assertIn("const opaque=e.message==='Script error.'&&!e.error&&!e.lineno",source)
        self.assertIn("opaque?'opaque-script':'error'",source)

        async def check_logged(payload,expected_method):
            req=SimpleNamespace(json=AsyncMock(return_value=payload))
            with (patch.object(api.log,"warning") as warn,
                  patch.object(api.log,"error") as error):
                response=await api.client_error(req)
                self.assertEqual(response.status,200)
                (warn if expected_method=="warning" else error).assert_called_once()
                (error if expected_method=="warning" else warn).assert_not_called()

        asyncio.run(check_logged({"kind":"opaque-script","message":"Script error."},
                                 "warning"))
        asyncio.run(check_logged({"kind":"error","message":"ReferenceError"},
                                 "error"))

    def test_player_profile_navigation_remains_available_without_social_features(self):
        source = (Path(__file__).resolve().parent.parent / "index.html").read_text("utf-8")
        # Both rating entries and the player directory still link to profiles.
        self.assertIn("async function openPlayerProfile(userId, fromView='players')", source)
        self.assertIn("function closePlayerProfile(){openUser(playerProfileReturnView)}", source)
        self.assertIn("'/api/players/profile?user_id='", source)
        self.assertIn('id="playerProfileBody"', source)
        # Removal of gifts/friends/achievements must not leave dangling buttons.
        for retired in ("loadFriendsList()", "achievementList", "gatherList"):
            with self.subTest(retired=retired):
                self.assertNotIn(retired, source)

    def test_no_gift_or_peer_transfer_routes_or_mutating_gift_admin_routes(self):
        app = api.make_app()
        routes = {(r.method, r.resource.canonical): r.handler
                  for r in app.router.routes()}
        for method, path in (
            ("GET", "/api/gifts"),
            ("POST", "/api/gifts/buy"),
            ("GET", "/api/gifts/history"),
            ("POST", "/api/gifts/favorite"),
            ("POST", "/api/admin/gifts/save"),
            ("POST", "/api/admin/gifts/toggle"),
            ("POST", "/api/admin/upload"),
            ("GET", "/api/admin/gift-library"),
            ("POST", "/api/rate"),
            ("POST", "/api/subscribe"),
            ("POST", "/api/upload/voice"),
            ("GET", "/api/tours"),
            ("POST", "/api/tours/join"),
            ("GET", "/api/admin/tours"),
            ("POST", "/api/admin/tours/save"),
            ("POST", "/api/admin/tours/toggle"),
            ("GET", "/api/friends"),
            ("POST", "/api/friends/add"),
            ("GET", "/api/friends/pending"),
            ("POST", "/api/friends/respond"),
            ("POST", "/api/friends/remove"),
            ("GET", "/api/achievements"),
            ("POST", "/api/achievements/activate"),
            ("GET", "/api/admin/achievements"),
            ("POST", "/api/admin/achievements/save"),
            ("POST", "/api/admin/achievements/delete"),
        ):
            with self.subTest(route=path):
                self.assertNotIn((method, path), routes)
        self.assertIn(("POST", "/api/bot/sync"), routes)
        self.assertIn(("GET", "/api/tasks"), routes)
        self.assertIn(("GET", "/api/players"), routes)
        self.assertIn(("GET", "/api/players/profile"), routes)
        self.assertIn(("POST", "/api/transfer"), routes)
        # Historical clients receive an explicit rejection, not an E transfer.
        self.assertEqual(
            getattr(routes[("POST", "/api/transfer")], "__wrapped__", None),
            api.peer_transfers_disabled,
        )

    def test_old_peer_transfer_cannot_call_ledger(self):
        with (patch.object(api, "auth", return_value=(111, {})),
              patch.object(api, "core_delta") as debit,
              patch.object(api, "_bot_db") as db):
            resp = asyncio.run(api.peer_transfers_disabled(object()))
            self.assertEqual(resp.status, 410)
            self.assertIn("отключены", json.loads(resp.text)["error"])
            debit.assert_not_called()
            db.assert_not_called()

    def test_sync_retries_existing_events_without_creating_e(self):
        pending = [{"delivered": 1, "remaining": 0},
                   {"delivered": 0, "remaining": 0}]
        fake_session = MagicMock()
        with (patch.object(api, "auth", return_value=(111, {"id": 111})),
              patch.object(api, "SessionLocal", return_value=fake_session),
              patch.object(api, "account", return_value=SimpleNamespace(banned=False)),
              patch.object(api, "banned_error", return_value=None),
              patch.object(api, "dispatch_pending_tap_credits",
                           side_effect=pending) as deliver,
              patch.object(api, "core_balance", return_value=25130),
              patch.object(api, "payload", return_value={"e": 25130}),
              patch.object(api, "core_delta") as raw_credit):
            first = json.loads(asyncio.run(api.sync_to_main_bot(object())).text)
            second = json.loads(asyncio.run(api.sync_to_main_bot(object())).text)
        self.assertEqual((first["delivered"], second["delivered"]), (1, 0))
        self.assertEqual(first["bot_balance"], 25130)
        self.assertTrue(first["already_shared"])
        self.assertEqual(second["remaining"], 0)
        self.assertEqual(deliver.call_count, 2)
        raw_credit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
