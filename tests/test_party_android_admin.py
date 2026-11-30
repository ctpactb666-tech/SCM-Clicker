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

class NativeAdminTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine)); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.role='admin'; self.actor=55; self.uid=1234567
        self.s=Collections(self.engine,lambda c,t:(self.actor,self.role,'Staff'))
        with Database() as db:
            for k,v in {'collection_open':'1','collection_test_mode':'0','collection_1_collector_round_token':'day1','max_donat':'4','max_ruby':'4','max_guest':'2','max_tickets':'20','min_tickets_override':'1','min_ruby_override':'200','price_per_ticket':'110','guest_admission_mode':'legacy','dynamic_admin_ids':'55'}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps({'collector_round_token':'night1','max_donat':4,'max_ruby':4,'max_guest':2,'max_tickets':20,'min_tickets':1,'min_ruby':200,'ticket_price':110,'ruby_price':1,'guest_admission_mode':'legacy'}))
            db.add_participant(dict(user_id=self.uid,name='Member',game_nickname='Nick',game_tag='TAG',role=ParticipantRole.PENDING))
    def call(self,action,**data): return self.s.call('test',action,data)
    def deny(self,status_code,action,**data):
        with self.assertRaises(ChatError) as cm: self.call(action,**data)
        self.assertEqual(cm.exception.status,status_code,str(cm.exception))
    def add(self,slot=1,**kw):
        return dict(dict(slot=slot,round='day1' if slot==1 else 'night1',uid=self.uid,tag='TAG',role='donat',amount=2,confirm=True,reason='Оплата проверена отдельно',external_payment_confirmed=True),**kw)
    def change(self,slot=1,**kw):
        return dict(dict(slot=slot,round='day1' if slot==1 else 'night1',code='price_per_ticket',previous=110,value=150,confirm=True),**kw)
    def test_registered_both_rounds_and_audit(self):
        self.assertEqual(self.call('find_participant',slot=1,tag='tag')['rows'][0]['uid'],self.uid)
        self.call('manual_add',**self.add(2)); self.call('manual_add',**self.add(1))
        self.deny(409,'manual_add',**self.add(1))
        with Database() as db:
            self.assertEqual(db.get_participant(self.uid).tickets,2)
            self.assertEqual(db.get_collection_entry(2,self.uid).tickets,2)
        self.assertEqual(len(self.call('audit')['audit']),2)
    def test_unregistered_no_collision_and_reuse(self):
        a=self.call('manual_add',**self.add(2,uid=None,tag='NEW',nick='New',new_unregistered=True))
        b=self.call('manual_add',**self.add(1,uid=None,tag='NEW2',nick='New2',new_unregistered=True))
        self.assertNotEqual(a['uid'],b['uid']); self.assertTrue(a['unregistered'])
        self.deny(409,'manual_add',**self.add(1,uid=None,tag='NEW',nick='New',new_unregistered=True))
        self.call('manual_add',**self.add(1,uid=a['uid'],tag='NEW'))
        with Database() as db:
            p=db.get_participant(a['uid']); self.assertEqual(p.name,'Без регистрации'); self.assertTrue(p.external_member)
    def test_manual_guards(self):
        self.deny(400,'manual_add',**self.add(external_payment_confirmed=False))
        self.deny(409,'manual_add',**self.add(round='old'))
        self.deny(409,'manual_add',**self.add(tag='OTHER'))
        self.role='user'; self.deny(403,'manual_add',**self.add()); self.deny(403,'settings',slot=1)
        self.role='admin'; self.deny(409,'manual_add',**self.add(amount=21))
        self.assertEqual(self.call('audit')['audit'],[])
    def test_pending_receipt_protected(self):
        with Database() as db:
            p=db.get_participant(self.uid); p.pending_role=ParticipantRole.DONAT; p.receipt_status='pending'; p.receipt_file_id='receipt'; db.db.commit()
        self.deny(409,'manual_add',**self.add())
        with Database() as db: self.assertEqual(db.get_participant(self.uid).receipt_file_id,'receipt')
    def test_independent_prices_and_stale(self):
        self.call('threshold',**self.change(2)); self.assertEqual(self.call('settings',slot=1)['values']['price_per_ticket'],110)
        self.assertEqual(self.call('settings',slot=2)['values']['price_per_ticket'],150)
        self.deny(409,'threshold',**self.change(2)); self.deny(409,'threshold',**self.change(round='old'))
        self.call('threshold',**self.change(value=170)); self.assertEqual(self.call('settings',slot=1)['values']['price_per_ticket'],170)
    def test_reducing_capacity_preserves_admission(self):
        for slot in (1,2):
            self.call('manual_add',**self.add(slot))
            self.deny(409,'threshold',**self.change(slot,code='max_tickets',previous=20,value=1))
            self.assertEqual(self.call('settings',slot=slot)['values']['max_tickets'],20)
    def test_disabled_guests(self):
        with Database() as db: db.set_setting('guest_admission_mode','e')
        self.deny(409,'manual_add',**self.add(role='guest',amount=1))
    def test_revoked_actor(self):
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        self.deny(403,'manual_add',**self.add()); self.deny(403,'threshold',**self.change())
    def guest_change(self,slot,mode='e',cost=200,limit=2,auto=False):
        return dict(slot=slot,round='day1' if slot==1 else 'night1',previous=self.call('settings',slot=slot)['guest_config'],value=dict(mode=mode,cost=cost,limit=limit,auto=auto),confirm=True)
    def test_guest_modes_and_cost_independent(self):
        for slot in (1,2):
            self.call('guest_config',**self.guest_change(slot,mode='none',cost=0,limit=0))
            self.call('guest_config',**self.guest_change(slot,mode='random',cost=0,auto=True))
            self.call('guest_config',**self.guest_change(slot))
        self.call('guest_config',**self.guest_change(2,cost=500))
        self.assertEqual(self.call('settings',slot=1)['guest_config']['cost'],200)
        self.assertEqual(self.call('settings',slot=2)['guest_config']['cost'],500)
    def test_guest_mode_guards(self):
        data=self.guest_change(1)
        self.deny(409,'guest_config',**dict(data,round='old'))
        self.deny(400,'guest_config',**dict(data,confirm=False))
        self.deny(400,'guest_config',**dict(data,value=dict(data['value'],auto=True)))
        self.call('guest_config',**data)
        self.deny(409,'guest_config',**data)
        with Database() as db: db.set_setting('collection_test_mode','1')
        self.deny(409,'guest_config',**self.guest_change(1,cost=400))
        self.role='user'; self.deny(403,'guest_config',**data)
    def test_guest_preserves_existing(self):
        for slot in (1,2):
            self.call('manual_add',**self.add(slot,role='guest',amount=1))
            self.deny(409,'guest_config',**self.guest_change(slot))
            self.assertEqual(len(self.call('roster',slot=slot)['participants']),1)
    def test_guest_revoked_and_drawn(self):
        data=self.guest_change(1)
        with Database() as db: db.set_setting('randomizer_triggered','1')
        self.deny(409,'guest_config',**self.guest_change(1))
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        self.deny(403,'guest_config',**data)

    def round_action(self,slot,**kw):
        return dict(dict(slot=slot,round='day1' if slot==1 else 'night1',confirm=True,manual_refunds_ack=True,reason='Отмена по решению администрации'),**kw)
    def test_cancel_round_isolated_and_audited(self):
        for slot in (1,2): self.call('manual_add',**self.add(slot))
        self.call('cancel_round',**self.round_action(1))
        self.deny(409,'cancel_round',**self.round_action(1))
        with Database() as db:
            self.assertFalse(db.is_collection_roster_open(1));self.assertTrue(db.is_collection_roster_open(2))
            self.assertEqual(db.get_collection_entry(2,self.uid).tickets,2)
        self.call('cancel_round',**self.round_action(2))
        self.deny(409,'cancel_round',**self.round_action(2))
        self.assertEqual([a['action'] for a in self.call('audit')['audit'][:2]],['cancel_round','cancel_round'])
    def test_cancel_round_guards(self):
        for slot in (1,2):
            self.deny(400,'cancel_round',**self.round_action(slot,manual_refunds_ack=False))
            self.deny(409,'cancel_round',**self.round_action(slot,round='old'))
        self.role='user';self.deny(403,'cancel_round',**self.round_action(1));self.role='admin'
        with Database() as db: db.set_setting('rating_primary_round_counted','1')
        self.deny(409,'cancel_round',**self.round_action(1))
        with Database() as db:
            raw=json.loads(db.get_collection_slot(2).settings_json);raw['game_invitation']={'active':True};db.configure_collection_slot(2,settings_json=json.dumps(raw))
        self.deny(409,'cancel_round',**self.round_action(2))
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        self.deny(403,'cancel_round',**self.round_action(2));self.assertEqual(self.call('audit')['audit'],[])
    def test_finish_requires_approved_roster(self):
        self.deny(409,'finish_round',**self.round_action(1));self.deny(409,'finish_round',**self.round_action(2))
        with Database() as db:
            db.register_collection_two(self.uid,'donat',2,require_identity=True)
            db.submit_collection_receipt(2,self.uid,'proof',require_identity=True)
        self.deny(409,'finish_round',**self.round_action(2))
        with Database() as db: db.review_collection_receipt(2,self.uid,True)
        self.assertEqual(self.call('finish_round',**self.round_action(2))['status'],'finished')
        self.deny(409,'finish_round',**self.round_action(2))
        with Database() as db:
            self.assertTrue(db.is_collection_roster_open(1));self.assertEqual(db.get_user_badge_stats(self.uid).times_donat,1)
    def test_cancel_missing_payment_rolls_back(self):
        from models import Participant
        with Database() as db:
            p=db.get_participant(self.uid);p.role=ParticipantRole.GUEST;p.is_guest=True;p.guest_via_plus=True;db.db.commit()
        self.deny(409,'cancel_round',**self.round_action(1))
        with Database() as db:
            self.assertTrue(db.is_collection_roster_open(1))
            self.assertEqual(db.get_participant(self.uid).role,ParticipantRole.GUEST)
        self.assertEqual(self.call('audit')['audit'],[])

    def prepare_draw(self,slot):
        self.call('guest_config',**self.guest_change(slot,mode='random',cost=0,limit=1))
        with Database() as db:
            for uid in (self.uid,self.uid+1):
                if db.get_participant(uid) is None:
                    db.add_participant(dict(user_id=uid,name='Candidate',game_nickname='Candidate',game_tag='TAG2',role=ParticipantRole.PENDING))
                if slot==1:
                    db.get_participant(uid).is_guest=True;db.db.commit()
                else:
                    db.register_collection_two(uid,'guest',require_identity=True)

    def test_random_draw_both_slots_and_repeat(self):
        for slot in (1,2):
            self.prepare_draw(slot)
            data=self.round_action(slot)
            self.deny(409,'random_draw',**dict(data,round='old'))
            result=self.call('random_draw',**data)
            self.assertEqual(len(result['winners']),1)
            self.deny(409,'random_draw',**data)
            self.assertEqual(len([r for r in self.call('roster',slot=slot)['participants'] if r['confirmed']]),1)
        self.assertEqual([a['action'] for a in self.call('audit')['audit']].count('random_draw'),2)

    def test_random_draw_access_and_mode(self):
        self.deny(409,'random_draw',**self.round_action(1))
        self.prepare_draw(1)
        self.deny(400,'random_draw',**self.round_action(1,confirm=False))
        self.role='user';self.deny(403,'random_draw',**self.round_action(1));self.role='admin'
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        self.deny(403,'random_draw',**self.round_action(1))
        with Database() as db: self.assertEqual(len(db.get_guests()),0)

    def test_primary_finish_after_invite(self):
        from datetime import datetime,timedelta,timezone
        self.call('manual_add',**self.add(1)); self.call('manual_add',**self.add(2))
        self.deny(409,'finish_round',**self.round_action(1))
        with Database() as db: db.record_primary_game_invitation('day1')
        self.deny(409,'finish_round',**self.round_action(1))
        with Database() as db:
            batch=json.loads(db.get_setting('collection_1_game_invitation','{}'))
            batch['posted_at']=(datetime.now(timezone.utc)-timedelta(minutes=6)).isoformat()
            db.set_setting('collection_1_game_invitation',json.dumps(batch))
        self.deny(409,'finish_round',**self.round_action(1,round='old'))
        with Database() as db:
            p=db.get_participant(self.uid);p.receipt_status='processing';db.db.commit()
        self.deny(409,'finish_round',**self.round_action(1))
        with Database() as db:
            p=db.get_participant(self.uid);p.receipt_status='approved';db.db.commit()
        result=self.call('finish_round',**self.round_action(1))
        self.assertEqual(result['ratings_credited'],1)
        self.deny(409,'finish_round',**self.round_action(1))
        with Database() as db:
            self.assertFalse(db.is_collection_roster_open(1));self.assertTrue(db.is_collection_roster_open(2))
            self.assertEqual(db.get_user_badge_stats(self.uid).times_donat,1)
        self.assertEqual(self.call('audit')['audit'][0]['action'],'finish_round')

    def prepare_launch(self):
        with Database() as db:
            db.change_collection_status(2,'closed'); db.change_collection_status(2,'draft')
            raw=json.loads(db.get_collection_slot(2).settings_json)
            raw.update(start_time='20:00',announcement_text='SCM Party',collector_nick='Collector',collector_tag='TAG',payment_details='Test payment',guest_admission_mode='random',randomizer_triggered=True,game_invitation={'old':True})
            db.configure_collection_slot(2,chat_id=-100123456789,topic_id=51,settings_json=json.dumps(raw))
        return self.call('open_preview',slot=2)['revision']

    def test_launch_prepared_second_round(self):
        from party_android_launch import commit
        rev=self.prepare_launch()
        self.call('manual_add',**self.add(1))
        plan=self.call('open_round',slot=2,revision=rev,confirm=True)
        result=commit(plan,12345)
        self.assertEqual(result['round'],'12345')
        with Database() as db:
            self.assertTrue(db.is_collection_roster_open(2))
            self.assertEqual(db.android_round_token(2),'12345')
            self.assertEqual(db.get_participant(self.uid).tickets,2)
            raw=json.loads(db.get_collection_slot(2).settings_json)
            self.assertFalse(raw['randomizer_triggered']);self.assertNotIn('game_invitation',raw)
        with self.assertRaises(ChatError): commit(plan,12346)
        self.assertEqual(self.call('audit')['audit'][0]['action'],'open_round')

    def test_launch_guards(self):
        from party_android_launch import commit
        rev=self.prepare_launch()
        self.deny(400,'open_round',slot=2,revision=rev,confirm=False)
        self.deny(409,'open_round',slot=2,revision='stale',confirm=True)
        self.deny(409,'open_preview',slot=1)
        self.role='user';self.deny(403,'open_preview',slot=2);self.role='admin'
        plan=self.call('open_round',slot=2,revision=rev,confirm=True)
        with Database() as db: db.configure_collection_slot(2,topic_id=52)
        with self.assertRaises(ChatError) as cm: commit(plan,12345)
        self.assertEqual(cm.exception.status,409)
        rev=self.call('open_preview',slot=2)['revision']
        plan=self.call('open_round',slot=2,revision=rev,confirm=True)
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        with self.assertRaises(ChatError) as cm: commit(plan,12346)
        self.assertEqual(cm.exception.status,403)
        with Database() as db: self.assertEqual(db.get_collection_slot(2).status,'draft')
