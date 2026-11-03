"""SCM MUSIC stays hidden and inaccessible until an SCM root enables it."""
import asyncio
import json
import unittest
from unittest.mock import patch, AsyncMock

from models import init_db, SessionLocal, Settings
from keyboards import Keyboards
from scm_music import (FLAG, _BUTTON_CACHE, ROOT_IDS,
                       public_enabled, public_enabled_for_keyboard,
                       toggle_public, music_state)


def labels(keyboard):
    return [button.text for row in keyboard.keyboard for button in row]


class SCM_MusicAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self._root_snapshot = set(ROOT_IDS)
        ROOT_IDS.clear()
        with SessionLocal() as db:
            row = db.query(Settings).filter_by(key=FLAG).first()
            if row:
                db.delete(row)
                db.commit()
        _BUTTON_CACHE.update(until=0, value=False)

    def tearDown(self):
        ROOT_IDS.clear()
        ROOT_IDS.update(self._root_snapshot)
        with SessionLocal() as db:
            row = db.query(Settings).filter_by(key=FLAG).first()
            if row:
                db.delete(row)
                db.commit()
        _BUTTON_CACHE.update(until=0, value=False)

    def test_default_hidden_and_root_control_only(self):
        with SessionLocal() as db:
            self.assertFalse(public_enabled(db))
        self.assertFalse(public_enabled_for_keyboard())
        self.assertNotIn("🎵 SCM MUSIC", labels(Keyboards.main_keyboard()))
        self.assertNotIn("🎵 SCM MUSIC", labels(Keyboards.main_keyboard(is_admin_user=True)))
        self.assertIn("🎵 Доступ к SCM MUSIC",
                      labels(Keyboards.admin_danger_zone_reply(show_admin_management=True)))
        self.assertNotIn("🎵 Доступ к SCM MUSIC",
                         labels(Keyboards.admin_danger_zone_reply(show_admin_management=False)))
        self.assertIn("🎮 Наши игры", labels(Keyboards.main_keyboard()))
        self.assertIn("🎮 SCM Clicker", labels(Keyboards.games_keyboard(is_admin_user=True)))

    def test_toggle_changes_menu_and_persists(self):
        self.assertTrue(toggle_public())
        self.assertTrue(public_enabled_for_keyboard())
        self.assertIn("🎵 SCM MUSIC", labels(Keyboards.main_keyboard()))
        with SessionLocal() as db:
            self.assertTrue(public_enabled(db))
        self.assertFalse(toggle_public())
        self.assertFalse(public_enabled_for_keyboard())
        self.assertNotIn("🎵 SCM MUSIC", labels(Keyboards.main_keyboard()))

    def test_unsigned_telegram_direct_api_rejected(self):
        request = type("Req", (), {"headers": {}})()
        response = asyncio.run(music_state(request))
        self.assertEqual(response.status, 401)
        self.assertFalse(json.loads(response.text)["ok"])

    def test_signed_user_is_still_blocked_while_off(self):
        request = type("Req", (), {"headers": {"X-Telegram-Init-Data": "test"}})()
        with patch("clicker_api.valid_init", return_value={"id": 9912345}):
            response = asyncio.run(music_state(request))
        self.assertEqual(response.status, 403)

    def test_root_preview_works_even_while_off(self):
        ROOT_IDS.add(9912345)
        request = type("Req", (), {"headers": {"X-Telegram-Init-Data": "test"}})()
        with patch("clicker_api.valid_init", return_value={"id": 9912345, "first_name": "SCM"}):
            response = asyncio.run(music_state(request))
        obj = json.loads(response.text)
        self.assertEqual(response.status, 200)
        self.assertTrue(obj["preview"])
        self.assertFalse(obj["enabled"])
        self.assertEqual(obj["catalog"], [])
        self.assertEqual(obj["playlists"], [])

    def test_enabled_unregistered_is_blocked(self):
        toggle_public()
        request = type("Req", (), {"headers": {"X-Telegram-Init-Data": "test"}})()
        with patch("clicker_api.valid_init", return_value={"id": 9912345}):
            with patch("account_access.access_reason", return_value="Нет регистрации"):
                response = asyncio.run(music_state(request))
        self.assertEqual(response.status, 403)
        self.assertIn("Нет регистрации", json.loads(response.text)["error"])

    def test_membership_required_even_with_registered_identity(self):
        toggle_public()
        with SessionLocal() as db:
            db.add(Settings(key="welcome_chat_id", value="-100123456789"))
            try:
                db.commit()
            except Exception:
                db.rollback()
                setting = db.query(Settings).filter_by(key="welcome_chat_id").first()
                setting.value = "-100123456789"
                db.commit()
        request = type("Req", (), {"headers": {"X-Telegram-Init-Data": "test"}})()
        with patch("clicker_api.valid_init", return_value={"id": 9912345}), \
             patch("account_access.access_reason", return_value=""), \
             patch("roulette_features._membership", new_callable=AsyncMock, return_value=False):
            response = asyncio.run(music_state(request))
        self.assertEqual(response.status, 403)
        self.assertIn("участникам основной группы", json.loads(response.text)["error"])


if __name__ == "__main__":
    unittest.main()
