"""Closed rounds must not leak saved participants into current list screens."""
import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, ParticipantRole, Settings, CollectionSlot
import handlers


class ClosedCollectionRosterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = create_engine('sqlite:///' + tmp.name + '/test.db')
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        sessions = sessionmaker(bind=self.engine)
        p = patch('database.SessionLocal', sessions)
        p.start()
        self.addCleanup(p.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)
        with Database() as db:
            db.set_setting('collection_open', '1')
            db.add_participant(dict(user_id=100001, name='FirstSaved',
                                   game_nickname='FirstSaved', game_tag='FIRST',
                                   role=ParticipantRole.DONAT, tickets=7, paid=True))
            db.configure_collection_slot(2, status='open', chat_id=-100123, topic_id=12,
                settings_json=json.dumps({'ticket_price':100,'ruby_price':1}))
            db.upsert_collection_entry(2, 100002, role='donat', tickets=5,
                total_price=500, receipt_status='approved', receipt_file_id='saved-proof',
                approved_at=datetime.now())
            row = db.get_collection_entry(2,100002)
            row.game_nickname='SecondSaved'
            db.db.commit()

    def test_exact_and_compact_closed_rounds_are_empty_without_deleting_data(self):
        with Database() as db:
            db.set_setting('collection_open','0')
            db.change_collection_status(2,'closed')
            for slot in (1,2):
                for compact in (False,True):
                    text=handlers.format_admin_round_roster(db,slot,compact=compact)
                    self.assertIn('Сбор закрыт',text)
                    self.assertIn('Всего участников: 0',text)
                    self.assertNotIn('Saved',text)
            self.assertEqual(db.get_participant(100001).tickets,7)
            self.assertIsNone(db.get_collection_entry(2,100002))
            self.assertEqual(db.get_collection_two_archive()[0].receipt_file_id,'saved-proof')

    def test_closing_one_round_does_not_hide_the_other(self):
        with Database() as db:
            db.set_setting('collection_open','0')
            self.assertNotIn('FirstSaved',handlers.format_admin_round_roster(db,1,compact=False))
            self.assertIn('SecondSaved',handlers.format_admin_round_roster(db,2,compact=False))
            db.set_setting('collection_open','1')
            db.change_collection_status(2,'closed')
            self.assertIn('FirstSaved',handlers.format_admin_round_roster(db,1,compact=True))
            self.assertNotIn('SecondSaved',handlers.format_admin_round_roster(db,2,compact=True))

    def test_finished_roster_is_available_only_for_explicit_final_publication(self):
        with Database() as db:
            final_text=handlers.collection_two_roster_text(db,include_inactive=True)
            db.change_collection_status(2,'finished')
            self.assertNotIn('SecondSaved',handlers.collection_two_roster_text(db))
            self.assertIn('SecondSaved',final_text)
            self.assertEqual(db.get_collection_entries(2),[])
            self.assertNotIn('SecondSaved',handlers.format_admin_round_roster(db,2,compact=False))

    def test_primary_close_clears_approved_and_unpaid_drafts_preserving_profiles(self):
        from models import Backup
        with Database() as db:
            db.add_participant(dict(user_id=100003,name='Draft',role=ParticipantRole.PENDING,
                                    pending_role=ParticipantRole.RUBY,pending_ruby_amount=300))
            db.close_primary_round()
            for uid in (100001,100003):
                p=db.get_participant(uid)
                self.assertEqual(p.role,ParticipantRole.PENDING)
                self.assertIsNone(p.pending_role)
                self.assertEqual(p.tickets,0)
                self.assertIsNone(p.receipt_file_id)
            self.assertEqual(db.get_participant(100001).game_nickname,'FirstSaved')
            self.assertEqual(db.get_collection_entry(2,100002).tickets,5)
            saved=json.loads(db.db.query(Backup).order_by(Backup.id.desc()).first().data_json)
            self.assertEqual(next(p for p in saved if p['user_id']==100001)['tickets'],7)

    def test_cleanup_repairs_old_closed_rows_once_and_leaves_open_round_alone(self):
        from models import Backup
        with Database() as db:
            self.assertEqual(db.close_primary_round(only_if_closed=True),0)
            self.assertEqual(db.cleanup_closed_collection_two(),0)
            db.set_setting('collection_open','0')
            db.configure_collection_slot(2,status='closed')
            self.assertEqual(db.close_primary_round(only_if_closed=True),1)
            self.assertEqual(db.cleanup_closed_collection_two(),1)
            before=db.db.query(Backup).count()
            self.assertEqual(db.close_primary_round(only_if_closed=True),0)
            self.assertEqual(db.cleanup_closed_collection_two(),0)
            self.assertEqual(db.db.query(Backup).count(),before)

    def test_failed_backup_prevents_clearing_and_closing(self):
        with Database() as db:
            with patch.object(db,'create_backup',side_effect=RuntimeError('disk full')):
                with self.assertRaises(RuntimeError):
                    db.close_primary_round()
            self.assertTrue(db.is_collection_roster_open(1))
            self.assertEqual(db.get_participant(100001).tickets,7)
            with patch.object(db,'create_collection_two_backup',side_effect=RuntimeError('disk full')):
                with self.assertRaises(RuntimeError):
                    db.change_collection_status(2,'closed')
            self.assertTrue(db.is_collection_roster_open(2))
            self.assertEqual(db.get_collection_entry(2,100002).tickets,5)

    def test_live_status_ignores_cached_settings_and_loaded_slot(self):
        with Database() as db:
            self.assertEqual(db.get_setting('collection_open'),'1')
            saved_slot=db.get_collection_slot(2)
            with self.engine.begin() as connection:
                connection.execute(update(Settings).where(Settings.key=='collection_open').values(value='0'))
                connection.execute(update(CollectionSlot).where(CollectionSlot.slot_number==2).values(status='closed'))
            self.assertEqual(saved_slot.status,'open')
            self.assertEqual(db.get_current_collection_roster(1),[])
            self.assertEqual(db.get_current_collection_roster(2),[])

    def test_public_list_and_legacy_final_list_hide_closed_rounds(self):
        with Database() as db:
            db.set_setting('collection_open','0')
            db.change_collection_status(2,'closed')
        message=SimpleNamespace(from_user=SimpleNamespace(id=123), bot=SimpleNamespace())
        sender=AsyncMock(return_value=[1])
        with (patch.object(handlers,'send_long_text',sender),
              patch.object(handlers,'refresh_staff_badges',new_callable=AsyncMock),
              patch.object(handlers,'is_admin',return_value=False),
              patch.object(handlers,'clear_previous_tab_after',new_callable=AsyncMock)):
            asyncio.run(handlers.show_list(message))
        text=sender.await_args.args[1]
        self.assertEqual(text.count('Сбор закрыт'),2)
        self.assertNotIn('Saved',text)
        self.assertNotIn('👑 Супер-админ · 🛡️ Администратор · Ⓜ️ Модератор', text)
        with patch.object(handlers,'get_party_date',return_value='test'):
            self.assertNotIn('FirstSaved',handlers.generate_final_participants_list())


if __name__=='__main__':
    unittest.main()
