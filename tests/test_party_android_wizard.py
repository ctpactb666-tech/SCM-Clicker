import json
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, ParticipantRole
from database import Database
from party_android_collections import Collections
from party_android_chat import ChatError
from party_android_launch import commit


class WizardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine));p.start();self.addCleanup(p.stop)
        Database._settings_cache.clear();self.addCleanup(Database._settings_cache.clear)
        self.role='admin'; self.s=Collections(self.engine,lambda c,t:(55,self.role,'Staff'))
        with Database() as db:
            for k,v in {'dynamic_admin_ids':'55','collection_open':'0','welcome_chat_id':'-100123456789','welcome_topic_id':'50','party_time':'12:00','collection_1_collector_round_token':'old'}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='closed',chat_id=-100123456789,topic_id=51,mode='manual',settings_json='{}')
            db.add_participant(dict(user_id=1234567,name='Member',game_nickname='Nick',game_tag='TAG',role=ParticipantRole.PENDING))
        self.raw=dict(mode='manual',start_time='20:30',announcement_text='SCM Party',collector_nick='Collector',collector_tag='COL',max_donat=4,max_ruby=2,max_guest=2,min_tickets=1,min_ruby=200,max_tickets=12,payment_method='sbp',payment_phone='test phone',payment_bank='test bank',payment_comment='test_comment',ticket_price=110,party_count=30,guest_admission_mode='e',guest_e_cost=8000,auto_randomizer_enabled=False)
    def call(self,action,**data): return self.s.call('token',action,data)
    def preview(self,slot=1): return self.call('wizard_preview',slot=slot,settings=self.raw)['revision']
    def request(self,slot,revision,action='open_round'):
        return self.call(action,slot=slot,revision=revision,settings=self.raw,confirm=True)
    def deny(self,status,callback):
        with self.assertRaises(ChatError) as cm: callback()
        self.assertEqual(cm.exception.status,status,str(cm.exception))
    def test_primary_open(self):
        rev=self.preview(); plan=self.request(1,rev)
        with Database() as db:
            self.assertFalse(db.is_collection_roster_open(1));self.assertEqual(db.get_setting('party_time'),'12:00')
        result=commit(plan,12345);self.assertEqual(result['round'],'12345')
        with Database() as db:
            self.assertTrue(db.is_collection_roster_open(1));self.assertEqual(db.get_setting('party_time'),'20:30');self.assertEqual(db.get_setting('party_date'),'Сегодня в 20:30 (МСК)');self.assertEqual(db.get_setting('collection_1_collector_round_token'),'12345');self.assertIn('test\\_comment',db.get_setting('payment_details_sbp'));self.assertEqual(db.get_collection_slot(2).status,'closed');self.assertEqual(db.get_setting('collection_test_mode'),'0');self.assertEqual(db.get_participant(1234567).role,ParticipantRole.PENDING)
        self.deny(409,lambda:commit(plan,12346));self.assertEqual(self.call('audit')['audit'][0]['action'],'open_round')
    def test_primary_stale_and_revoked(self):
        rev=self.preview();plan=self.request(1,rev)
        with Database() as db:db.set_setting('party_time','11:00')
        self.deny(409,lambda:commit(plan,12345));self.deny(409,lambda:self.request(1,rev))
        plan=self.request(1,self.preview())
        with Database() as db:db.set_setting('dynamic_admin_ids','')
        self.deny(403,lambda:commit(plan,12345))
        with Database() as db:self.assertFalse(db.is_collection_roster_open(1))
    def test_no_overwrite_pending(self):
        rev=self.preview();plan=self.request(1,rev)
        with Database() as db:
            p=db.get_participant(1234567);p.pending_role=ParticipantRole.DONAT;p.receipt_status='pending';p.receipt_file_id='receipt';db.db.commit()
        self.deny(409,lambda:commit(plan,12345));self.deny(409,self.preview)
        with Database() as db:self.assertEqual(db.get_participant(1234567).receipt_file_id,'receipt')
    def test_second_draft_and_open(self):
        rev=self.preview(2);self.assertEqual(self.request(2,rev,'wizard_save')['status'],'draft')
        self.deny(409,lambda:self.request(2,rev,'wizard_save'))
        with Database() as db:
            self.assertEqual(db.get_setting('party_time'),'12:00');self.assertFalse(db.is_collection_roster_open(1));self.assertEqual(json.loads(db.get_collection_slot(2).settings_json)['guest_e_cost'],8000)
        rev=self.call('open_preview',slot=2)['revision'];plan=self.call('open_round',slot=2,revision=rev,confirm=True)
        self.assertEqual(commit(plan,12345)['status'],'open')
        self.deny(409,lambda:self.preview(2))
    def test_invalid_options_and_access(self):
        self.role='user';self.deny(403,self.preview);self.role='admin'
        for key,value in [('start_time','24:00'),('payment_method','bad'),('guest_e_cost',0),('max_tickets',0),('mode','unknown'),('auto_randomizer_enabled',True),('max_ruby',0)]:
            prev=self.raw[key];self.raw[key]=value;self.deny(409,self.preview);self.raw[key]=prev
        rev=self.preview();self.raw['ticket_price']=150;self.deny(409,lambda:self.request(1,rev))
    def test_sponsors_only_preserves_payment(self):
        self.raw.update(max_donat=0,min_tickets=0,max_tickets=0,guest_admission_mode='none',max_guest=0,guest_e_cost=0)
        with Database() as db:db.set_setting('payment_method','ip');db.set_setting('party_count','55')
        commit(self.request(1,self.preview()),12345)
        with Database() as db:
            self.assertEqual(db.get_setting('payment_method'),'ip');self.assertEqual(db.get_setting('party_count'),'55');self.assertEqual(db.get_setting('max_donat'),'0')

    def test_test_mode_open_and_convert_both_slots(self):
        self.raw['mode']='test'
        commit(self.request(1,self.preview()),12345)
        self.request(2,self.preview(2),'wizard_save')
        rev=self.call('open_preview',slot=2)['revision']
        commit(self.call('open_round',slot=2,revision=rev,confirm=True),12346)
        with Database() as db:
            self.assertEqual(db._primary_live_setting('collection_test_mode'),'1')
            self.assertEqual(db.get_collection_slot(2).mode,'test')
        self.deny(409,lambda:self.call('test_to_real',slot=1,round='stale',confirm=True))
        self.call('test_to_real',slot=1,round='12345',confirm=True)
        with Database() as db:
            self.assertEqual(db._primary_live_setting('collection_test_mode'),'0')
            self.assertEqual(db.get_collection_slot(2).mode,'test')
        self.call('test_to_real',slot=2,round='12346',confirm=True)
        self.deny(409,lambda:self.call('test_to_real',slot=2,round='12346',confirm=True))
        with Database() as db:
            self.assertEqual(db.get_collection_slot(2).mode,'auto')
