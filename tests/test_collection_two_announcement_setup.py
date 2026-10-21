"""Regression checks for second collection announcement setup and persistence."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from database import Database
from models import init_db


class AnnouncementStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with Database() as db:
            db.configure_collection_slot(1, status="draft", chat_id=-100111, topic_id=101,
                                         settings_json=json.dumps({"announcement": "slot one"}))
            db.configure_collection_slot(2, status="draft", chat_id=-100111, topic_id=102,
                                         settings_json=json.dumps({"ticket_price": 100, "ruby_price": 50}))

    def test_second_announcement_survives_reopening_database(self):
        with Database() as db:
            db.set_collection_two_announcement("Цена_100 [руб] *оплата*")
        with Database() as db:
            self.assertEqual(db.get_collection_two_announcement(), "Цена_100 [руб] *оплата*")
            first = db.get_collection_slot(1)
            self.assertEqual(json.loads(first.settings_json)["announcement"], "slot one")

    def test_empty_and_overlong_announcements_are_rejected(self):
        with Database() as db:
            with self.assertRaises(ValueError):
                db.set_collection_two_announcement("")
            with self.assertRaises(ValueError):
                db.set_collection_two_announcement("a" * 3001)

    def test_open_collection_cannot_change_announcement(self):
        with Database() as db:
            db.configure_collection_slot(2, status="open")
            with self.assertRaises(ValueError):
                db.set_collection_two_announcement("changed")


class WizardAnnouncementTests(unittest.TestCase):
    def test_first_wizard_step_is_announcement(self):
        state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock(),
                                set_state=AsyncMock())
        cb = SimpleNamespace(data="scm2_wizard:auto",
                             from_user=SimpleNamespace(id=1),
                             message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                                     answer=AsyncMock()),
                             answer=AsyncMock())
        with patch.object(handlers, "is_admin", return_value=True):
            asyncio.run(handlers.collection_two_wizard_start(cb, state))
        self.assertEqual(state.set_state.await_count, 1)
        self.assertIn("ШАГ 1/4", cb.message.answer.await_args.args[0])
        self.assertIn("анонса", cb.message.answer.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
