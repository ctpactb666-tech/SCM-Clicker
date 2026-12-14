import json
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, ParticipantRole
from database import Database
from party_android_collections import Collections
from party_android_chat import ChatError
from config import config


class ManagementTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db');self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine));p.start();self.addCleanup(p.stop)
        p=patch.object(config,'ADMIN_IDS',[55]);p.start();self.addCleanup(p.stop)
        Database._settings_cache.clear();self.addCleanup(Database._settings_cache.clear)
        self.actor=55;self.role='superadmin';self.uid=1234567
        self.s=Collections(self.engine,lambda c,t:(self.actor,self.role,'Staff'))
        with Database() as db:
            for k,v in {'collection_open':'1','collection_1_collector_round_token':'day','party_time':'12:00','party_announce_text':'Day','payment_method':'sbp','payment_details_sbp':'old1','dynamic_admin_ids':'56'}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='open',mode='manual',settings_json=json.dumps(dict(collector_round_token='night',start_time='20:00',announcement_text='Night',payment_method='sbp',payment_details='old2')))
            db.add_participant(dict(user_id=self.uid,name='Member',game_nickname='Nick',game_tag='TAG',role=ParticipantRole.PENDING))
            db.add_participant(dict(user_id=-1,name='Manual',game_nickname='Other',game_tag='OTHER',role=ParticipantRole.PENDING,external_member=True))
    def call(self,action,**kw):return self.s.call('token',action,kw)
    def denied(self,status,action,**kw):
        with self.assertRaises(ChatError) as cm:self.call(action,**kw)
        self.assertEqual(cm.exception.status,status,str(cm.exception))
    def change(self,slot,action,**kw):
        a=self.call('live_settings',slot=slot)
        return self.call(action,slot=slot,round=a['round'],revision=a['revision'],confirm=True,**kw)
    def staff(self,**kw):return dict(dict(uid=self.uid,previous=False,value=True,confirm=True,reason='Test'),**kw)
    def test_directory(self):
        self.assertEqual(self.call('users',query='TAG')['rows'][0]['uid'],self.uid)
        self.assertEqual(self.call('users',section='no_registration')['rows'][0]['uid'],-1)
        self.role='user';self.denied(403,'users')
    def test_staff(self):
        self.call('staff_role',**self.staff());self.assertIn(self.uid,self.call('staff_list')['moderators'])
        self.denied(409,'staff_role',**self.staff())
        self.call('staff_role',**self.staff(previous=True,value=False));self.assertNotIn(self.uid,self.call('staff_list')['moderators'])
        self.denied(409,'staff_role',**self.staff(uid=55))
        self.denied(409,'staff_role',**self.staff(uid=999999))
    def test_moderator_cannot_appoint(self):
        self.actor=56;self.role='admin';self.denied(403,'staff_role',**self.staff());self.denied(403,'staff_list')
    def test_independent_announcement(self):
        a=self.call('live_settings',slot=1)
        self.change(2,'live_announcement',time='21:30',announcement='New night')
        self.assertEqual(self.call('live_settings',slot=1),a)
        with patch('party_android_management.datetime', wraps=datetime) as clock:
            clock.now.return_value=datetime(2026,12,14,12,0)
            self.change(1,'live_announcement',time='13:30',announcement='New day')
        self.denied(409,'live_announcement',slot=1,round=a['round'],revision=a['revision'],confirm=True,time='15:00',announcement='Old')
        with Database() as db:self.assertEqual(db.get_setting('party_date'),'Сегодня в 13:30 (МСК)')
        self.assertEqual(self.call('live_settings',slot=2)['time'],'21:30')
    def test_announcement_rollover(self):
        for hour, day, label in ((12,14,'Сегодня'),(14,15,'Завтра'),(13,15,'Завтра')):
            with self.subTest(hour=hour):
                with patch('party_android_management.datetime', wraps=datetime) as clock:
                    clock.now.return_value=datetime(2026,12,14,hour,30)
                    self.change(1,'live_announcement',time='13:30',announcement='Day')
                with Database() as db:
                    self.assertEqual(db.get_setting('party_date'),f'{label} в 13:30 (МСК)')
                    self.assertEqual(db.get_setting('party_datetime'),datetime(2026,12,day,13,30).isoformat())
    def test_republish_preserves_settings_and_requires_current_authorization(self):
        before={slot:self.call('live_settings',slot=slot) for slot in (1,2)}
        for slot in (1,2):
            with self.subTest(slot=slot):
                a=before[slot]
                self.denied(409,'live_republish',slot=slot,round=a['round'],revision=a['revision'],confirm=False)
                self.denied(409,'live_republish',slot=slot,round='stale',revision=a['revision'],confirm=True)
                self.denied(409,'live_republish',slot=slot,round=a['round'],revision='stale',confirm=True)
                self.assertTrue(self.change(slot,'live_republish')['ok'])
        self.assertEqual(before,{slot:self.call('live_settings',slot=slot) for slot in (1,2)})
        self.role='user'
        self.denied(403,'live_republish',slot=1,round=before[1]['round'],revision=before[1]['revision'],confirm=True)
        self.role='superadmin'
        with Database() as db: db.set_setting('collection_open','0')
        self.denied(409,'live_republish',slot=1,round=before[1]['round'],revision=before[1]['revision'],confirm=True)
    def test_payment(self):
        self.change(2,'live_payment',method='sbp',phone='test phone',bank='test bank')
        self.assertEqual(self.call('live_settings',slot=1)['details'],'old1')
        self.change(1,'live_payment',method='sbp',phone='test1',bank='bank1')
        self.assertNotIn('test1',json.dumps(self.call('audit'),ensure_ascii=False))
        with Database() as db:
            p=db.get_participant(self.uid);p.pending_role=ParticipantRole.DONAT;db.db.commit()
        a=self.call('live_settings',slot=1)
        self.assertTrue(a['can_edit_announcement'])
        self.assertFalse(a['can_edit_payment'])
        self.assertEqual(a['payment_locked_reason'],'Сначала обработайте незавершённые заявки')
        self.denied(409,'live_payment',slot=1,round=a['round'],revision=a['revision'],confirm=True,method='sbp',phone='new',bank='new')
    def test_closed_and_invited(self):
        with Database() as db:db.set_setting('collection_1_game_invite_published_token','day')
        a=self.call('live_settings',slot=1)
        self.assertFalse(a['can_edit_announcement'])
        self.assertFalse(a['can_edit_payment'])
        self.assertEqual(a['locked_reason'],'Приглашение уже опубликовано')
        self.assertEqual(a['details'],'old1')
        self.denied(409,'live_announcement',slot=1,round=a['round'],revision=a['revision'],confirm=True,time='15:00',announcement='Blocked')
        with Database() as db: db.set_setting('collection_open','0')
        a=self.call('live_settings',slot=1)
        self.assertFalse(a['open'])
        self.assertFalse(a['can_edit_payment'])
        self.assertEqual(a['locked_reason'],'Сбор закрыт')
        self.denied(409,'live_payment',slot=1,round=a['round'],revision=a['revision'],confirm=True,method='sbp',phone='new',bank='new')
        with Database() as db:
            from models import CollectionSlot
            db.db.query(CollectionSlot).filter_by(slot_number=2).delete();db.db.commit()
        a=self.call('live_settings',slot=2)
        self.assertFalse(a['open'])
        self.assertEqual(a['locked_reason'],'Сбор не настроен')
        with Database() as db:db.set_setting('dynamic_admin_ids','')
        self.actor=56;self.role='admin';self.denied(403,'live_settings',slot=2)
    def test_external_profile_not_registration(self):
        from models import NicknameRegistry
        from party_android_auth import access
        with Database() as db:
            p=db.get_participant(self.uid);p.external_member=True;db.db.commit()
        self.assertTrue(access(self.uid))
        self.denied(409,'staff_role',**self.staff())
        with Database() as db:
            db.db.add(NicknameRegistry(user_id=self.uid,game_nickname='Registered',game_tag='REG'));db.db.commit()
        self.assertFalse(access(self.uid))
        self.call('staff_role',**self.staff())
    def test_open_notifications(self):
        import time
        from party_android_notifications import live_events,DEFAULTS
        now=int(time.time())
        with Database() as db:
            db._android_collection_audit(55,'open_round',1,0,{'round':'old'})
            db._android_collection_audit(55,'open_round',1,0,{'round':'day'})
            db._android_collection_audit(55,'open_round',2,0,{'round':'night'})
            db.db.commit()
        with self.engine.connect() as c:
            events=live_events(c,self.uid,now+2,DEFAULTS)
            self.assertEqual({e['slot'] for e in events if e['kind']=='collection_opened'},{1,2})
            self.assertFalse(any(e['kind']=='collection_opened' for e in live_events(c,self.uid,now+2,dict(DEFAULTS,collection_opened=False))))
        with Database() as db: db.set_setting('collection_open','0')
        with self.engine.connect() as c:
            self.assertEqual({e['slot'] for e in live_events(c,self.uid,now+2,DEFAULTS) if e['kind']=='collection_opened'},{2})
