"""Regression tests: self-deletion, both collection slots, search and bans."""
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import clicker_api
from database import Database
from models import Base, ParticipantRole, ParticipationHistory, CollectionEntry


USER_ID = 957731402


class BotUsersModerationTests(unittest.TestCase):
    def setUp(self):
        # These are destructive moderation tests. NEVER use DATABASE_URL or
        # CLICKER_DATABASE_URL from the hosting environment.
        temp = tempfile.TemporaryDirectory(prefix="scm-moderation-")
        self.addCleanup(temp.cleanup)
        bot_engine = create_engine("sqlite:///" + os.path.join(temp.name, "bot.sqlite3"))
        clicker_engine = create_engine("sqlite:///" + os.path.join(temp.name, "clicker.sqlite3"))
        self.addCleanup(bot_engine.dispose)
        self.addCleanup(clicker_engine.dispose)
        Base.metadata.create_all(bot_engine)
        clicker_api.Base.metadata.create_all(clicker_engine)
        bot_sessions = patch("database.SessionLocal", sessionmaker(bind=bot_engine))
        clicker_sessions = patch("clicker_api.SessionLocal", sessionmaker(bind=clicker_engine))
        bot_sessions.start()
        clicker_sessions.start()
        self.addCleanup(bot_sessions.stop)
        self.addCleanup(clicker_sessions.stop)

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

    def test_admin_wizard_registers_negative_no_id_only_with_explicit_marker(self):
        with Database() as db:
            created = db.register_primary_manual_participant({
                'user_id': -101, 'name': 'Без регистрации',
                'game_nickname': 'AdminGuest', 'game_tag': 'AG-101',
                'role': ParticipantRole.PENDING, 'external_member': True,
            })
            self.assertEqual(created.user_id, -101)
            self.assertEqual(created.game_nickname, 'AdminGuest')
            self.assertEqual(created.game_tag, 'AG-101')
            self.assertTrue(created.external_member)
            for invalid in (
                {'user_id': -102, 'name': 'Other', 'external_member': True},
                {'user_id': -103, 'name': 'Без регистрации', 'external_member': False},
                {'user_id': -USER_ID, 'name': 'Без регистрации', 'external_member': True},
            ):
                with self.subTest(invalid=invalid), self.assertRaisesRegex(
                        ValueError, 'Некорректный ID'):
                    db.register_primary_manual_participant({
                        **invalid, 'game_nickname': 'Invalid',
                        'game_tag': 'INVALID', 'role': ParticipantRole.PENDING,
                    })
            self.assertIsNotNone(db.get_participant(-101))
            self.assertIsNone(db.get_participant(-102))

    def test_admin_directory_lists_real_profiles_and_separate_no_id_players(self):
        import handlers
        with Database() as db:
            db.add_participant({
                'user_id': -1, 'name': 'Без регистрации',
                'game_nickname': 'Zahar', 'game_tag': 'ZA-11',
                'role': ParticipantRole.PENDING, 'external_member': True,
            })
            db.add_participant({
                'user_id': -2, 'name': 'Без регистрации',
                'game_nickname': 'Maria', 'game_tag': 'MA-22',
                'role': ParticipantRole.GUEST, 'external_member': True,
            })
            db.add_participant({
                'user_id': 999001234, 'name': 'External with ID',
                'game_nickname': 'AdminAdded', 'game_tag': 'AA-33',
                'role': ParticipantRole.PENDING, 'external_member': True,
            })
            db.add_participant({
                'user_id': 5, 'name': 'Real user 5',
                'game_nickname': 'RealFive', 'game_tag': 'REAL-5',
                'role': ParticipantRole.PENDING,
            })
            db.create_second_profile(USER_ID, 'Second profile', '',
                                     'Second-Name', 'SECOND-44')
            no_id, current, pages, total = db.get_admin_user_directory_page(
                "no_registration", 0, per_page=1)
            self.assertEqual((current, pages, total), (0, 3, 3))
            self.assertIn(no_id[0].user_id, (-1, -2, 999001234))
            page_two, current, _, _ = db.get_admin_user_directory_page(
                "no_registration", 1, per_page=1)
            self.assertEqual(current, 1)
            self.assertEqual(len({no_id[0].user_id, page_two[0].user_id}), 2)
            telegram, _, _, total = db.get_admin_user_directory_page(
                "telegram", 0, per_page=10)
            self.assertEqual(total, 2)
            self.assertEqual({p.user_id for p in telegram}, {
                5, -USER_ID,
            })
            self.assertEqual(
                db.get_admin_user_directory_page("no_registration", 999)[1], 0
            )
            with self.assertRaises(ValueError):
                db.get_admin_user_directory_page("bad", 0)
            with self.assertRaises(ValueError):
                db.get_admin_user_directory_page("telegram", -1)

        plain, markup = handlers.build_admin_bot_directory_page("no_registration", 0)
        self.assertIn("Ник", plain)
        self.assertIn("Тег", plain)
        self.assertIn("Без Telegram ID", plain)
        self.assertIn("1/1", plain)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertTrue(any(x.startswith("admin_directory_delete:") for x in callbacks))
        self.assertIn("AdminAdded", plain)
        self.assertIn("AA-33", plain)
        plain, markup = handlers.build_admin_bot_directory_page("telegram", 0)
        self.assertIn("Second-Name", plain)
        self.assertNotIn("AdminAdded", plain)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn(f"admin_user_view_{USER_ID}", callbacks)

    def test_directory_scoped_search_by_id_nick_and_tag_paginated(self):
        from handlers import build_admin_bot_directory_page
        with Database() as db:
            for uid, nickname, tag, manual in (
                (900001, 'RegisteredAlpha', 'TAG-R', False),
                (900002, 'RegisteredBeta', 'TAG-R', False),
                (900003, 'ManualAlpha', 'TAG-M', True),
                (900004, 'ManualBeta', 'TAG-M', True),
                (-5, 'NoIDAlpha', 'TAG-N', True),
                (-6, 'NoIDBeta', 'TAG-N', True),
            ):
                db.add_participant({
                    'user_id': uid,
                    'name': 'Без регистрации' if uid < 0 else nickname,
                    'game_nickname': nickname, 'game_tag': tag,
                    'role': ParticipantRole.PENDING, 'external_member': manual,
                })
            cases = [
                ('telegram', 'TAG-R', {900001, 900002}),
                ('telegram', 'RegisteredAlpha', {900001}),
                ('telegram', '900001', {900001}),
                ('no_registration', 'TAG-M', {900003, 900004}),
                ('no_registration', 'ManualAlpha', {900003}),
                ('no_registration', '900003', {900003}),
                ('no_registration', 'TAG-N', {-5, -6}),
                ('no_registration', 'NoIDAlpha', {-5}),
                ('no_registration', '-5', {-5}),
                ('no_registration', '5', {-5}),
                ('no_registration', '@TAG-M', {900003, 900004}),
            ]
            for section, query, expected in cases:
                with self.subTest(section=section, query=query):
                    rows, _, _, count = db.get_admin_user_directory_page(
                        section, 0, per_page=10, query=query)
                    self.assertEqual({p.user_id for p in rows}, expected)
                    self.assertEqual(count, len(expected))
            rows, _, pages, count = db.get_admin_user_directory_page(
                'no_registration', 0, per_page=1, query='TAG-M')
            self.assertEqual((pages, count, len(rows)), (2, 2, 1))
            other, page, _, _ = db.get_admin_user_directory_page(
                'no_registration', 1, per_page=1, query='TAG-M')
            self.assertEqual(page, 1)
            self.assertNotEqual(other[0].user_id, rows[0].user_id)
            for section in ('telegram', 'no_registration'):
                no_results, page, total_pages, total = db.get_admin_user_directory_page(
                    section, 0, query='NONEXISTENT')
                self.assertEqual((no_results, page, total_pages, total), ([], 0, 1, 0))
                with self.assertRaises(ValueError):
                    db.get_admin_user_directory_page(section, 0, query='')
                with self.assertRaises(ValueError):
                    db.get_admin_user_directory_page(section, 0, query='x'*81)
            # Literal LIKE wildcard: a percent does not mean 'all players'.
            self.assertEqual(db.get_admin_user_directory_page(
                'telegram', 0, query='%')[3], 0)
            self.assertEqual(db.get_admin_user_directory_page(
                'no_registration', 0, query='_')[3], 0)

        plain, markup = build_admin_bot_directory_page(
            'no_registration', 0, query='TAG-M', search_mode=True)
        self.assertIn('TAG-M', plain)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn('admin_directory_search:no_registration', callbacks)
        self.assertIn('admin_directory_page:no_registration:0', callbacks)
        for section in ('telegram', 'no_registration'):
            plain, markup = build_admin_bot_directory_page(section, 0)
            callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
            self.assertIn(f'admin_directory_search:{section}', callbacks)

    def test_delete_no_id_player_never_deletes_real_telegram_id_or_other_no_id(self):
        with Database() as db:
            db.configure_collection_slot(1, status='open', chat_id=-100111, topic_id=111)
            db.configure_collection_slot(2, status='open', chat_id=-100222, topic_id=222)
            for uid, name, external in (
                (-5, 'Без регистрации', True),
                (-6, 'Без регистрации', True),
                (5, 'Real Telegram user 5', False),
                (-7, 'SECOND ACCOUNT NOT NO-ID', True),
            ):
                db.add_participant({
                    'user_id': uid, 'name': name,
                    'game_nickname': f'Nick{uid}', 'game_tag': f'Tag{uid}',
                    'role': ParticipantRole.PENDING, 'external_member': external,
                })
            # Legacy no-ID rows are fixtures for deletion, not user signups.
            from models import CollectionEntry
            db.db.add_all([
                CollectionEntry(collection_id=db.get_collection_slot(1).id, user_id=-5,
                                role='donat', tickets=3, total_price=300, receipt_status='approved'),
                CollectionEntry(collection_id=db.get_collection_slot(2).id, user_id=-5,
                                role='guest', is_guest=True, receipt_status='not_required'),
            ])
            db.db.commit()
            db.db.add(ParticipationHistory(
                user_id=-5, event_name='test', event_date='2026-10-26',
                role=ParticipantRole.GUEST))
            db.db.commit()
            for forbidden in (5, -1000000, -USER_ID, 0):
                with self.subTest(forbidden=forbidden):
                    with self.assertRaises(ValueError):
                        db.delete_synthetic_bot_user(forbidden)
            with self.assertRaisesRegex(ValueError, "не принадлежит"):
                db.delete_synthetic_bot_user(-7)
            self.assertTrue(db.delete_synthetic_bot_user(-5))
            self.assertFalse(db.delete_synthetic_bot_user(-5))
            self.assertIsNone(db.get_participant(-5))
            self.assertIsNone(db.get_collection_entry(1, -5))
            self.assertIsNone(db.get_collection_entry(2, -5))
            self.assertEqual(db.db.query(ParticipationHistory).filter_by(user_id=-5).count(), 0)
            self.assertIsNotNone(db.get_participant(5))
            self.assertIsNotNone(db.get_participant(-6))
            self.assertIsNotNone(db.get_participant(-7))

    def test_synthetic_deletion_preserves_pending_topup_receipts_and_expires_unpaid(self):
        from models import CollectionTopup
        with Database() as db:
            db.configure_collection_slot(2, status='open', chat_id=-100222, topic_id=222)
            db.add_participant({
                'user_id': -55, 'name': 'Без регистрации',
                'game_nickname': 'FiftyFive', 'game_tag': 'No55',
                'role': ParticipantRole.PENDING, 'external_member': True,
            })
            slot_id = db.get_collection_slot(2).id
            pending = CollectionTopup(
                collection_id=slot_id, user_id=-55, request_key='synthetic-review-55',
                role='donat', quantity=3, unit_price=100,
                total_price=300, status='pending_review',
                receipt_file_id='pending-user-payment',
            )
            db.db.add(pending)
            db.db.commit()
            with self.assertRaisesRegex(ValueError, 'проверьте ожидающий чек'):
                db.delete_synthetic_bot_user(-55)
            self.assertIsNotNone(db.get_participant(-55))
            saved = db.db.query(CollectionTopup).filter_by(user_id=-55).one()
            self.assertEqual(saved.status, 'pending_review')
            saved.status = 'awaiting_receipt'
            db.db.commit()
            self.assertTrue(db.delete_synthetic_bot_user(-55))
            saved = db.db.query(CollectionTopup).filter_by(user_id=-55).one()
            self.assertEqual(saved.status, 'expired')
            self.assertIsNone(db.get_participant(-55))

    def test_legacy_delete_action_routes_negative_synthetic_id_safely(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import handlers

        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=42),
            data="admin_remove_-5",
            answer=AsyncMock(),
        )
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "show_synthetic_user_delete_warning",
                           new_callable=AsyncMock) as warning):
            asyncio.run(handlers.admin_remove_participant(callback))
            warning.assert_awaited_once_with(callback, 5)
            callback.answer.assert_not_called()

    def test_clicker_ban_sync_and_passive_income_stopped(self):
        from datetime import datetime, timedelta
        from handlers import _sync_clicker_ban
        from clicker_api import SessionLocal as ClickerSession, ClickerAccount, regen
        with Database() as db:
            db.set_user_blocked(USER_ID, 777, True, reason="Тест")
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
        with Database() as db:
            db.set_user_blocked(USER_ID, 777, False)
        _sync_clicker_ban(USER_ID, False)
        session = ClickerSession()
        try:
            self.assertFalse(session.query(ClickerAccount).filter_by(user_id=USER_ID).one().banned)
        finally:
            session.close()

    def test_stale_sync_cannot_override_bot_decision_or_local_only_ban(self):
        from account_sanction import sync_clicker
        from clicker_api import SessionLocal as ClickerSession, ClickerAccount
        from models import Settings
        with Database() as db:
            db.set_user_blocked(USER_ID,777,True,reason="Тест")
        sync_clicker(USER_ID,False)
        with ClickerSession() as session:
            self.assertTrue(session.query(ClickerAccount).filter_by(user_id=USER_ID).one().banned)
        with Database() as db:
            db.set_user_blocked(USER_ID,777,False)
        sync_clicker(USER_ID,True)
        with ClickerSession() as session:
            account = session.query(ClickerAccount).filter_by(user_id=USER_ID).one()
            self.assertFalse(account.banned)
            account.banned=True
            session.commit()
        sync_clicker(USER_ID,False)
        with ClickerSession() as session:
            self.assertTrue(session.query(ClickerAccount).filter_by(user_id=USER_ID).one().banned)
        with Database() as db:
            self.assertIsNone(db.db.query(Settings).filter_by(key=f"manual_sanction_pending:{USER_ID}").first())


if __name__ == '__main__':
    unittest.main()
