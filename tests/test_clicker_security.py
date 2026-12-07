"""Security regressions for SCM Clicker HTTP auth, CORS and overload handling."""
import asyncio
import hashlib
import hmac
import json
import time
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
import clicker_api as api

TEST_TOKEN = "unit-test-secret"


def signed_init(user_id=123456, auth_date=None, extra=None):
    d = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "user": json.dumps({"id": user_id, "first_name": "Tester"}),
    }
    d.update(extra or {})
    check = "\n".join(f"{k}={d[k]}" for k in sorted(d))
    secret = hmac.new(b"WebAppData", TEST_TOKEN.encode(), hashlib.sha256).digest()
    d["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(d)


def request(path="/api/click", method="POST", origin=None, cookies=None):
    headers = {}
    if origin is not None:
        headers["Origin"] = origin
    return SimpleNamespace(
        path=path, method=method, headers=headers, cookies=cookies or {},
        remote="127.0.0.2",
    )


class ClickerSecurityTests(unittest.TestCase):
    def setUp(self):
        api._RATE_BUCKETS.clear()

    def test_every_admin_endpoint_rejects_unauthenticated_requests(self):
        """No admin handler may read/write the database before authenticating."""
        names = (
            "admin_dashboard",
            "admin_users", "admin_user_adjust", "admin_user_set_banned",
            "admin_user_set_admin", "admin_catalog", "admin_upgrades", "admin_upgrade_save",
            "admin_upgrade_toggle", "admin_upgrade_levels",
            "admin_upgrade_level_save", "admin_upgrade_level_delete",
            "admin_settings",
            "admin_settings_save", "admin_tours", "admin_tour_save",
            "admin_tour_toggle", "admin_tasks", "admin_task_save",
            "admin_task_toggle", "admin_security",
        )
        with (
            patch.object(api, "BOT_TOKEN", TEST_TOKEN),
            patch.object(api, "SessionLocal") as sessions,
            patch.object(api, "_bot_db") as bot_sessions,
        ):
            for name in names:
                with self.subTest(endpoint=name):
                    req = request("/api/admin/" + name)
                    with self.assertRaises(web.HTTPUnauthorized):
                        asyncio.run(getattr(api, name)(req))
            sessions.assert_not_called()
            bot_sessions.assert_not_called()

    def test_signed_regular_user_cannot_adjust_balances_or_change_admin_roles(self):
        async def run():
            req = request("/api/admin/users/adjust")
            req.headers["X-Telegram-Init-Data"] = signed_init(user_id=123456)
            req.json = AsyncMock(return_value={
                "user_id": 999999, "field": "e_balance", "value": 999999999,
            })
            db = MagicMock()
            session = MagicMock()
            session.return_value = db
            with (
                patch.object(api, "BOT_TOKEN", TEST_TOKEN),
                patch.object(api, "SessionLocal", session),
                patch("game_profile_access.BotSessionLocal") as bot_sessions,
                patch.object(api, "get_role_info", return_value=(None, set())),
                patch.object(api, "core_delta") as balance_change,
                patch.object(api, "account") as account_lookup,
            ):
                bot_sessions.return_value.__enter__.return_value.query.return_value.filter_by.return_value.first.return_value = None
                response = await api.admin_user_adjust(req)
                self.assertEqual(response.status, 403)
                balance_change.assert_not_called()
                account_lookup.assert_not_called()
                db.commit.assert_not_called()
            req.json = AsyncMock(return_value={"user_id": 999999, "role": "admin"})
            with (
                patch.object(api, "BOT_TOKEN", TEST_TOKEN),
                patch.object(api, "SessionLocal", session),
                patch("game_profile_access.BotSessionLocal") as bot_sessions,
                patch.object(api, "is_super_admin", return_value=False),
                patch.object(api, "_save_admin_roles") as save_roles,
            ):
                bot_sessions.return_value.__enter__.return_value.query.return_value.filter_by.return_value.first.return_value = None
                response = await api.admin_user_set_admin(req)
                self.assertEqual(response.status, 403)
                save_roles.assert_not_called()
                db.commit.assert_not_called()
        asyncio.run(run())

    def test_worker_configuration_is_safe_for_invalid_hosting_values(self):
        self.assertFalse(hasattr(api, "DEV_USER_ID"))
        examples = {"invalid": 16, "": 16, "0": 1, "-50": 1, "8": 8, "10000": 64}
        for env_value, expected in examples.items():
            with self.subTest(value=env_value):
                with patch.dict(api.os.environ, {"CLICKER_DB_WORKERS": env_value}):
                    self.assertEqual(api._configured_db_workers(), expected)

    def test_telegram_signature_timestamp_and_identity(self):
        with patch.object(api, "BOT_TOKEN", TEST_TOKEN):
            self.assertEqual(api.valid_init(signed_init())["id"], 123456)
            self.assertIsNone(api.valid_init(signed_init(auth_date=int(time.time()) - 86401)))
            self.assertIsNone(api.valid_init(signed_init(auth_date=int(time.time()) + 301)))
            self.assertIsNone(api.valid_init(signed_init(user_id=-3)))
            self.assertIsNone(api.valid_init(signed_init(user_id="not-an-integer")))
            self.assertIsNone(api.valid_init(signed_init() + "&auth_date=1"))
            self.assertIsNone(api.valid_init(signed_init() + "changed"))
            # A previously valid Telegram signature must not authenticate
            # a changed user or an additional unsigned field.
            valid = signed_init(user_id=123456)
            tampered = valid.replace("123456", "123457")
            self.assertIsNone(api.valid_init(tampered))
            self.assertIsNone(api.valid_init(valid + "&role=admin"))
            unsigned = urllib.parse.parse_qs(valid)
            unsigned.pop("hash")
            self.assertIsNone(api.valid_init(urllib.parse.urlencode(unsigned, doseq=True)))

            self.assertIsNone(api.valid_init("a" * 20000))

    def test_signed_session_expiry_and_no_dev_identity(self):
        with patch.object(api, "BOT_TOKEN", TEST_TOKEN):
            good = request(cookies={api.SESSION_COOKIE: api._session_token(123456)})
            self.assertEqual(api._session_user(good), 123456)
            future = request(cookies={api.SESSION_COOKIE: api._session_token(123456, int(time.time()) + 600)})
            self.assertIsNone(api._session_user(future))
            expired = request(cookies={api.SESSION_COOKIE: api._session_token(123456, int(time.time()) - api.SESSION_TTL - 2)})
            self.assertIsNone(api._session_user(expired))
            with patch.dict(api.os.environ, {"DEBUG": "true", "CLICKER_DEV_USER_ID": "123456"}):
                with self.assertRaises(web.HTTPUnauthorized):
                    api.auth(request())

    def test_rejects_untrusted_origin_and_cookie_post_without_origin(self):
        async def handler(_):
            return web.Response(status=200)
        with patch.dict(api.os.environ, {"MINIAPP_ALLOWED_ORIGINS": "https://trusted.example"}):
            trusted = request(origin="https://trusted.example")
            response = asyncio.run(api.cors_middleware(trusted, handler))
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], "https://trusted.example")
            with self.assertRaises(web.HTTPForbidden):
                asyncio.run(api.cors_middleware(request(origin="https://attacker.example"), handler))
            with self.assertRaises(web.HTTPForbidden):
                asyncio.run(api.cors_middleware(request(cookies={api.SESSION_COOKIE: "forged"}), handler))

    def test_client_error_and_click_rate_limits(self):
        errors = request("/api/client-error")
        for number in range(25):
            self.assertTrue(api.check_api_rate_limit(errors, now=100 + number / 100))
        self.assertFalse(api.check_api_rate_limit(errors, now=105))
        self.assertTrue(api.check_api_rate_limit(errors, now=162))
        click = request("/api/click")
        for number in range(120):
            self.assertTrue(api.check_api_rate_limit(click, now=200 + number / 100))
        self.assertFalse(api.check_api_rate_limit(click, now=205))

    def test_avatar_rate_limit_cannot_be_bypassed_with_new_user_ids(self):
        # Dynamic avatar IDs must share one bucket per calling principal.
        first = request("/api/avatar/100")
        second = request("/api/avatar/200")
        for index in range(150):
            path = first if index % 2 else second
            self.assertTrue(api.check_api_rate_limit(path, now=300 + index / 100))
        self.assertFalse(api.check_api_rate_limit(request("/api/avatar/999"), now=305))
        self.assertTrue(api.check_api_rate_limit(request("/api/avatar/999"), now=362))

    def test_private_upload_paths_are_not_publicly_served(self):
        async def handler(_):
            return web.Response(status=200)
        for path in ("/assets/private/secret.txt", "/assets/uploads/private/secret.jpg"):
            with self.subTest(path=path):
                with self.assertRaises(web.HTTPNotFound):
                    asyncio.run(api.cors_middleware(request(path, method="GET"), handler))

    def test_invalid_avatar_id_rejected_before_remote_fetch(self):
        with patch.object(api, "BOT_TOKEN", TEST_TOKEN):
            for value in ("0", "-123", str(2**63), "not-an-id"):
                with self.subTest(value=value):
                    result = asyncio.run(api.avatar(SimpleNamespace(match_info={"user_id": value})))
                    self.assertEqual(result.status, 404)

    def test_malformed_or_non_object_json_is_rejected_before_handler(self):
        for bad_value in (ValueError("bad json"), [1, 2], None):
            with self.subTest(value=repr(bad_value)):
                req = request("/api/transfer")
                req.can_read_body = True
                req.content_type = "application/json"
                req.content_length = 50
                req.json = AsyncMock(side_effect=bad_value) if isinstance(bad_value, Exception) else AsyncMock(return_value=bad_value)
                handler = AsyncMock(return_value="unsafe")
                with self.assertRaises(web.HTTPBadRequest):
                    asyncio.run(api._offload(handler)(req))
                handler.assert_not_awaited()

    def test_transfer_input_rejects_overflows_malformed_numbers_and_boolean_flags(self):
        self.assertEqual(
            api.parse_transfer_input({"amount": "123", "recipient_id": "345", "recipient": "@tester"}),
            (123, 345, "tester"),
        )
        for bad in (
            {"amount": "not-number", "recipient_id": "345"},
            {"amount": True, "recipient_id": 345},
            {"amount": 1, "recipient_id": False},
            {"amount": -1, "recipient_id": 345},
            {"amount": 0, "recipient_id": 345},
            {"amount": 2**63, "recipient_id": 345},
            {"amount": 1, "recipient_id": 2**63},
            {"amount": 1, "recipient": "x" * 65},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    api.parse_transfer_input(bad)

    def test_untrusted_user_cannot_adjust_or_ban_other_accounts(self):
        async def run(handler, payload):
            req = request("/api/admin/users/adjust")
            req.json = AsyncMock(return_value=payload)
            db = MagicMock()
            with (
                patch.object(api, "admin_guard", return_value=(123456, {"id": 123456})),
                patch.object(api, "SessionLocal", return_value=db),
                patch.object(api, "has_perm", return_value=False),
                patch.object(api, "account") as account,
                patch.object(api, "core_delta") as delta,
            ):
                result = await handler(req)
            self.assertEqual(result.status, 403)
            account.assert_not_called()
            delta.assert_not_called()
            db.commit.assert_not_called()
            db.close.assert_called_once()

        asyncio.run(run(api.admin_user_adjust, {"user_id": 999, "field": "e_balance", "value": 9999999}))
        asyncio.run(run(api.admin_user_set_banned, {"user_id": 999, "banned": True}))

    def test_non_superadmin_cannot_grant_administrator_privileges(self):
        async def run():
            req = request("/api/admin/users/set-admin")
            req.json = AsyncMock(return_value={"user_id": 123456, "role": "admin"})
            db = MagicMock()
            with (
                patch.object(api, "admin_guard", return_value=(123456, {"id": 123456})),
                patch.object(api, "SessionLocal", return_value=db),
                patch.object(api, "is_super_admin", return_value=False),
                patch.object(api, "_save_admin_roles") as save_roles,
            ):
                result = await api.admin_user_set_admin(req)
            self.assertEqual(result.status, 403)
            save_roles.assert_not_called()
            db.commit.assert_not_called()
            db.close.assert_called_once()
        asyncio.run(run())

    def test_transfer_request_id_is_required_and_cannot_be_reused_for_different_details(self):
        for bad in ({}, {"request_id": None}, {"request_id": "short"}, {"request_id": "invalid space"}, {"request_id": 12345678}):
            with self.subTest(data=bad):
                with self.assertRaises(ValueError):
                    api.parse_transfer_request_key(bad)
        self.assertEqual(api.parse_transfer_request_key({"request_id": "safe_key_123"}), "safe_key_123")
        receipt = SimpleNamespace(receiver_id=999, debit_amount=100)
        session = MagicMock()
        session.query.return_value.filter_by.return_value.first.return_value = receipt
        with self.assertRaises(ValueError):
            api.find_transfer_receipt(session, 123, "safe_key_123", 998, 100)
        with self.assertRaises(ValueError):
            api.find_transfer_receipt(session, 123, "safe_key_123", 999, 101)
        self.assertIs(api.find_transfer_receipt(session, 123, "safe_key_123", 999, 100), receipt)

    def test_transfer_cannot_override_authenticated_sender(self):
        async def run():
            req = request("/api/transfer")
            req.json = AsyncMock(return_value={
                "sender_id": 999, "user_id": 999, "amount": 10,
                "recipient_id": 456, "request_id": "safe_key_123",
            })
            with (
                patch.object(api, "auth", return_value=(123, {"id": 123})),
                patch.object(api, "SessionLocal") as session,
                patch.object(api, "profile", return_value=SimpleNamespace(user_id=123)),
            ):
                result = await api.transfer(req)
            self.assertEqual(result.status, 400)
            session.return_value.close.assert_called_once()
        asyncio.run(run())

    def test_transfer_requires_unique_well_formed_request_id(self):
        with self.assertRaisesRegex(ValueError, "request_id"):
            api.parse_transfer_request_key({"amount": 100})
        for key in ("short", "with spaces", "x" * 81, 12345678, True):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    api.parse_transfer_request_key({"request_id": key})
        self.assertEqual(
            api.parse_transfer_request_key({"request_id": "transfer_123456"}),
            "transfer_123456",
        )

    def test_transfer_receipt_replay_must_match_original_recipient_and_amount(self):
        receipt = SimpleNamespace(receiver_id=777, debit_amount=100)
        db = MagicMock()
        db.query.return_value.filter_by.return_value.first.return_value = receipt
        self.assertIs(api.find_transfer_receipt(db, 123, "transfer_123456", 777, 100), receipt)
        for recipient, amount in ((778, 100), (777, 101)):
            with self.subTest(recipient=recipient, amount=amount):
                with self.assertRaises(ValueError):
                    api.find_transfer_receipt(db, 123, "transfer_123456", recipient, amount)

    def test_transfer_without_auth_never_opens_balance_database(self):
        async def run():
            req = request("/api/transfer")
            req.json = AsyncMock(return_value={
                "recipient_id": 777, "amount": 100, "request_id": "transfer_123456",
            })
            with (
                patch.object(api, "auth", side_effect=web.HTTPUnauthorized()),
                patch.object(api, "SessionLocal") as session,
                patch.object(api, "_bot_db") as bot_session,
            ):
                with self.assertRaises(web.HTTPUnauthorized):
                    await api.transfer(req)
                session.assert_not_called()
                bot_session.assert_not_called()
        asyncio.run(run())

    def test_transfer_lock_rejects_unsupported_database_and_invalid_sender(self):
        db = MagicMock()
        db.get_bind.return_value.dialect.name = "mysql"
        for invalid in (0, -1, True, 2**63, "123"):
            with self.subTest(sender=invalid):
                with self.assertRaises(ValueError):
                    api.locked_transfer_balance(db, invalid)
        with self.assertRaises(RuntimeError):
            api.locked_transfer_balance(db, 123)
        db.execute.assert_not_called()

    def test_transfer_lock_uses_postgresql_sender_advisory_lock(self):
        db = MagicMock()
        db.get_bind.return_value.dialect.name = "postgresql"
        db.query.return_value.filter.return_value.scalar.return_value = 150
        with patch.object(api, "core_chat_id", return_value=None), patch('party_android_recovery_barrier.guard_writes'):
            self.assertEqual(api.locked_transfer_balance(db, 123), 150)
        self.assertIn("pg_advisory_xact_lock", str(db.execute.call_args.args[0]))
        self.assertEqual(db.execute.call_args.args[1], {"uid": 123})

    def test_transfer_lock_uses_sqlite_write_transaction(self):
        db = MagicMock()
        db.get_bind.return_value.dialect.name = "sqlite"
        db.connection.return_value.connection.driver_connection.in_transaction = False
        db.query.return_value.filter.return_value.scalar.return_value = 80
        with patch.object(api, "core_chat_id", return_value=None), patch('party_android_recovery_barrier.guard_writes'):
            self.assertEqual(api.locked_transfer_balance(db, 123), 80)
        self.assertIn("BEGIN IMMEDIATE", str(db.execute.call_args.args[0]))

    def test_transfer_history_recovery_is_idempotent(self):
        receipt = SimpleNamespace(
            sender_id=123, request_key="transfer_123456",
            receiver_id=777, credited_amount=70, commission_amount=30,
        )
        db = MagicMock()
        db.query.return_value.filter_by.return_value.first.return_value = None
        self.assertTrue(api.mirror_committed_transfer(db, 123, "transfer_123456", receipt))
        self.assertEqual(db.add.call_count, 2)
        db.commit.assert_called_once()
        existing = SimpleNamespace(receiver_id=777, amount=70, commission=30)
        db.query.return_value.filter_by.return_value.first.return_value = existing
        db.add.reset_mock()
        db.commit.reset_mock()
        self.assertFalse(api.mirror_committed_transfer(db, 123, "transfer_123456", receipt))
        db.add.assert_not_called()
        db.commit.assert_not_called()

    def test_transfer_history_recovery_rejects_mismatched_receipts(self):
        receipt = SimpleNamespace(
            sender_id=123, request_key="transfer_123456",
            receiver_id=777, credited_amount=70, commission_amount=30,
        )
        db = MagicMock()
        with self.assertRaises(ValueError):
            api.mirror_committed_transfer(db, 999, "transfer_123456", receipt)
        with self.assertRaises(ValueError):
            api.mirror_committed_transfer(db, 123, "different_key", receipt)
        db.query.return_value.filter_by.return_value.first.return_value = SimpleNamespace(
            receiver_id=777, amount=71, commission=30,
        )
        with self.assertRaises(ValueError):
            api.mirror_committed_transfer(db, 123, "transfer_123456", receipt)
        db.commit.assert_not_called()

    def test_transfer_history_recovery_can_retry_after_local_commit_failure(self):
        receipt = SimpleNamespace(
            sender_id=123, request_key="transfer_123456",
            receiver_id=777, credited_amount=70, commission_amount=30,
        )
        db = MagicMock()
        db.query.return_value.filter_by.return_value.first.return_value = None
        db.commit.side_effect = [RuntimeError("local database temporarily unavailable"), None]
        with self.assertRaisesRegex(RuntimeError, "temporarily unavailable"):
            api.mirror_committed_transfer(db, 123, "transfer_123456", receipt)
        db.rollback()
        self.assertTrue(api.mirror_committed_transfer(db, 123, "transfer_123456", receipt))
        self.assertEqual(db.commit.call_count, 2)

    def test_multipart_upload_is_not_moved_to_another_event_loop(self):
        req = request("/api/admin/upload")
        req.can_read_body = True
        req.content_type = "multipart/form-data"
        handler = AsyncMock(return_value="uploaded")
        result = asyncio.run(api._offload(handler)(req))
        self.assertEqual(result, "uploaded")
        handler.assert_awaited_once_with(req)

    def test_parallel_clicks_for_same_account_run_serially(self):
        active = 0
        maximum = 0
        async def handler(_):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.03)
            active -= 1
            return "done"
        async def run():
            req1 = request("/api/click")
            req2 = request("/api/click")
            for req in (req1, req2):
                req.can_read_body = False
                req.content_type = ""
            with patch.object(api, "_session_user", return_value=123456):
                return await asyncio.gather(api._offload(handler)(req1), api._offload(handler)(req2))
        self.assertEqual(asyncio.run(run()), ["done", "done"])
        self.assertEqual(maximum, 1)


if __name__ == "__main__":
    unittest.main()
