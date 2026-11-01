"""Regression tests for regular-admin SCM collector changes on two live rounds."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from collector_config import (
    collector_round_token, configured_collector, replace_round_collector,
)
from database import Database
from keyboards import Keyboards
from models import Base


class CollectorAdminEditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="scm-admin-collector-")
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(temp.name, "scm.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        patcher = patch("database.SessionLocal", sessionmaker(bind=engine))
        patcher.start()
        self.addCleanup(patcher.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)
        with Database() as db:
            db.set_setting("collection_open", "1")
            db.set_setting("collection_1_collector_round_token", "DAY-2026")
            db.set_setting("collection_1_collector_nick", "Day Old")
            db.set_setting("collection_1_collector_tag", "#DAY")
            db.set_setting("collection_1_game_invite_published_token", "")
            db.set_setting("max_donat", "10")
            db.configure_collection_slot(
                2, status="open",
                settings_json=json.dumps({
                    "collector_nick": "Night Old",
                    "collector_tag": "#NIGHT",
                    "collector_round_token": "NIGHT-2026",
                    "test_mode": False, "max_ruby": 7,
                    "guest_admission_mode": "e",
                }),
            )

    def test_regular_admin_menu_has_one_edit_button(self):
        menu = Keyboards.admin_manage_scm_reply()
        labels = [b.text for row in menu.keyboard for b in row]
        self.assertEqual(labels.count("✏️ Изменить собирателя"), 1)
        import collector_admin
        self.assertEqual(collector_admin.BUTTON, "✏️ Изменить собирателя")
        choice = collector_admin._choose_keyboard()
        labels = [b.text for row in choice.inline_keyboard for b in row]
        self.assertIn("☀️ Сбор №1", labels)
        self.assertIn("🌙 Сбор №2", labels)

    def test_update_day_without_touching_night_or_other_settings(self):
        with Database() as db:
            result = replace_round_collector(
                db, 1, "New Day Lead", "#D22", expected_token="DAY-2026")
            self.assertEqual(result["slot"], 1)
        with Database() as db:
            self.assertEqual(configured_collector(db, 1)["nick"], "New Day Lead")
            self.assertEqual(configured_collector(db, 1)["tag"], "#D22")
            self.assertEqual(configured_collector(db, 2)["tag"], "#NIGHT")
            self.assertEqual(collector_round_token(db, 1), "DAY-2026")
            self.assertEqual(db.get_setting("max_donat"), "10")

    def test_update_night_keeps_all_unrelated_json_and_day_identity(self):
        with Database() as db:
            replace_round_collector(
                db, 2, "New Night Lead", "N-22", expected_token="NIGHT-2026")
        with Database() as db:
            settings = json.loads(db.get_collection_slot(2).settings_json)
            self.assertEqual(settings["collector_nick"], "New Night Lead")
            self.assertEqual(settings["collector_tag"], "N-22")
            self.assertEqual(settings["collector_round_token"], "NIGHT-2026")
            self.assertEqual(settings["max_ruby"], 7)
            self.assertEqual(settings["guest_admission_mode"], "e")
            self.assertEqual(configured_collector(db, 1)["tag"], "#DAY")

    def test_stale_confirmation_cannot_change_new_round(self):
        with Database() as db:
            db.set_setting("collection_1_collector_round_token", "NEW-DAY")
            with self.assertRaisesRegex(ValueError, "изменился"):
                replace_round_collector(
                    db, 1, "Wrong Name", "WRONG", expected_token="DAY-2026")
            self.assertEqual(configured_collector(db, 1)["tag"], "#DAY")
            record = db.get_collection_slot(2)
            values = json.loads(record.settings_json)
            values["collector_round_token"] = "NEW-NIGHT"
            db.configure_collection_slot(2, settings_json=json.dumps(values))
            with self.assertRaisesRegex(ValueError, "изменился"):
                replace_round_collector(
                    db, 2, "Wrong Night", "WRONG", expected_token="NIGHT-2026")
            self.assertEqual(configured_collector(db, 2)["tag"], "#NIGHT")

    def test_closed_round_cannot_replace_collector(self):
        with Database() as db:
            db.set_setting("collection_open", "0")
            db.configure_collection_slot(2, status="closed")
            for slot, token in ((1, "DAY-2026"), (2, "NIGHT-2026")):
                with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, "закрыт"):
                    replace_round_collector(
                        db, slot, "Not Allowed", "TAG", expected_token=token)

    def test_published_invitations_are_protected(self):
        with Database() as db:
            db.set_setting("collection_1_game_invite_published_token", "DAY-2026")
            record = db.get_collection_slot(2)
            values = json.loads(record.settings_json)
            values["game_invitation"] = {"sent": 1}
            db.configure_collection_slot(2, settings_json=json.dumps(values))
            for slot, token in ((1, "DAY-2026"), (2, "NIGHT-2026")):
                with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, "опубликованы"):
                    replace_round_collector(
                        db, slot, "Blocked Name", "BAD", expected_token=token)
            self.assertEqual(db.get_setting("collection_1_collector_tag"), "#DAY")
            self.assertEqual(json.loads(db.get_collection_slot(2).settings_json)["collector_tag"], "#NIGHT")

    def test_validation_rejects_partial_or_invalid_data(self):
        from collector_config import parse_collector_step
        with Database() as db:
            for input_text in ("SingleNick", "N | tag", "Nick | ", "Nick | tag | more"):
                with self.subTest(input_text=input_text), self.assertRaises(ValueError):
                    nick, tag = parse_collector_step(input_text)
                    replace_round_collector(
                        db, 1, nick, tag, expected_token="DAY-2026")
            self.assertEqual(configured_collector(db, 1)["tag"], "#DAY")


if __name__ == "__main__":
    unittest.main()
