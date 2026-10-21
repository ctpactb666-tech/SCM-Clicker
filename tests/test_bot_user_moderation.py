"""Regression tests: self-deletion, both collection slots, search and bans."""
import unittest

from database import Database
from models import init_db, ParticipantRole, ParticipationHistory, CollectionEntry


USER_ID = 957731402


class BotUsersModerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with Database() as db:
            db.delete_user_registration(USER_ID)
            db.set_user_blocked(USER_ID, 777, False)

    def tearDown(self):
        with Database() as db:
            db.delete_user_registration(USER_ID)
            db.set_user_blocked(USER_ID, 777, False)

    def _register_two_profiles(self):
        with Database() as db:
            db.add_participant({
                'user_id': USER_ID, 'name': 'Test Player',
                'username': 'testing_scm', 'game_nickname': 'Kriss_Goldman',
                'game_tag': 'Tag222', 'role': ParticipantRole.PENDING,
            })
            db.create_second_profile(
                USER_ID, 'Test Player Second', 'testing_scm',
                'Second_SCM', 'Tag333'
            )
            db.save_nickname_tag(USER_ID, 'Test Player', 'Kriss_Goldman',
                                 'Tag222', message_id=13579)

    def test_search_nickname_and_tag_across_both_profiles(self):
        self._register_two_profiles()
        with Database() as db:
            self.assertIn(USER_ID, [p.user_id for p in db.search_bot_users('goldman')])
            self.assertIn(-USER_ID, [p.user_id for p in db.search_bot_users('tag333')])
            self.assertIn(USER_ID, [p.user_id for p in db.search_bot_users('tag222')])
            self.assertIn(USER_ID, [p.user_id for p in db.search_bot_users(str(USER_ID))])

    def test_deletion_cleans_both_profile_slots_and_topic_registry(self):
        self._register_two_profiles()
        with Database() as db:
            db.configure_collection_slot(1, status='open', chat_id=-100111, topic_id=111)
            db.configure_collection_slot(2, status='open', chat_id=-100222, topic_id=222)
            db.upsert_collection_entry(1, USER_ID, role='guest', is_guest=True,
                                       receipt_status='not_required')
            db.upsert_collection_entry(2, USER_ID, role='ruby', ruby_amount=2,
                                       receipt_status='not_submitted')
            db.db.add(CollectionEntry(
                collection_id=db.get_collection_slot(2).id,
                user_id=-USER_ID, role='guest', is_guest=True,
                receipt_status='not_required'
            ))
            db.db.add(ParticipationHistory(
                user_id=USER_ID, event_name='test', event_date='2026-10-21',
                role=ParticipantRole.GUEST
            ))
            db.db.commit()
            changed, message_id = db.delete_user_registration(USER_ID)
            self.assertTrue(changed)
            self.assertEqual(message_id, 13579)
            self.assertIsNone(db.get_participant(USER_ID))
            self.assertIsNone(db.get_second_profile(USER_ID))
            self.assertIsNone(db.get_nickname_tag(USER_ID))
            self.assertIsNone(db.get_collection_entry(1, USER_ID))
            self.assertIsNone(db.get_collection_entry(2, USER_ID))
            self.assertIsNone(db.get_collection_entry(2, -USER_ID))
            self.assertEqual(
                db.db.query(ParticipationHistory).filter_by(user_id=USER_ID).count(), 0
            )
            self.assertEqual(db.delete_user_registration(USER_ID), (False, None))

    def test_ban_is_independent_of_deleted_profile(self):
        self._register_two_profiles()
        with Database() as db:
            db.set_user_blocked(USER_ID, 777, True)
            self.assertTrue(db.is_user_blocked(USER_ID))
            db.delete_user_registration(USER_ID)
            self.assertTrue(db.is_user_blocked(USER_ID))
            self.assertIn(USER_ID, [r.user_id for r in db.get_blocked_users()])
            db.set_user_blocked(USER_ID, 777, False)
            self.assertFalse(db.is_user_blocked(USER_ID))

    def test_clicker_ban_sync_and_passive_income_stopped(self):
        from datetime import datetime, timedelta
        from handlers import _sync_clicker_ban
        from clicker_api import SessionLocal as ClickerSession, ClickerAccount, regen
        _sync_clicker_ban(USER_ID, True)
        session = ClickerSession()
        try:
            player = session.query(ClickerAccount).filter_by(user_id=USER_ID).one()
            self.assertTrue(player.banned)
            player.e_balance = 10
            player.auto_per_sec = 3
            player.last_income_at = datetime.utcnow() - timedelta(hours=5)
            session.commit()
            regen(session, player)
            self.assertEqual(player.e_balance, 10)
            self.assertLess((datetime.utcnow() - player.last_income_at).total_seconds(), 5)
            session.commit()
        finally:
            session.close()
        _sync_clicker_ban(USER_ID, False)
        session = ClickerSession()
        try:
            self.assertFalse(session.query(ClickerAccount).filter_by(user_id=USER_ID).one().banned)
        finally:
            session.close()


if __name__ == '__main__':
    unittest.main()
