import json
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from models import Base, ParticipantRole, CollectionEntryArchive
from database import Database
from party_android_collections import Collections, AUDIT
from party_android_chat import ChatError

class NativeCollectionsTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine)); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.role='admin'
        self.s=Collections(self.engine, lambda c,t:(55,self.role,'Staff'))
        with Database() as db:
            for k,v in {'collection_open':'1','collection_test_mode':'0','collection_1_collector_round_token':'day1','max_donat':'4','max_ruby':'4','max_guest':'2','max_tickets':'20','min_tickets_override':'1','min_ruby_override':'1','price_per_ticket':'110'}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps({'collector_round_token':'night1','max_donat':4,'max_ruby':4,'max_guest':2,'max_tickets':20,'min_tickets':1,'min_ruby':200,'ticket_price':110,'ruby_price':1,'party_count':80,'sponsor_payment_required':False}))
            db.add_participant({'user_id':1234567,'name':'Sponsor','game_nickname':'S','game_tag':'TAG','role':ParticipantRole.RUBY,'ruby_amount':200,'paid':True,'receipt_status':'approved','receipt_file_id':'old-receipt'})
    def call(self,action,**data): return self.s.call('test',action,data)
    def args(self,**overrides): return dict({'slot':1,'uid':1234567,'role':'ruby','amount':200,'status':'approved','round':'day1','target_round':'night1','confirm':True},**overrides)
    def denied(self,code,action,**args):
        with self.assertRaises(ChatError) as c: self.call(action,**args)
        self.assertEqual(c.exception.status,code)
    def test_scm_stats_matches_bot_and_hides_closed_round_counters(self):
        with Database() as db:
            db.increment_stat('total_revenue', 220)
            db.increment_stat('total_registrations', 2)
        stats=self.call('scm_stats')
        self.assertEqual(stats['sponsors'], 1)
        self.assertEqual(stats['diamonds'], 200)
        self.assertEqual(stats['max_sponsors'], 4)
        self.assertEqual(stats['revenue'], 220)
        self.assertEqual(stats['registrations'], 2)
        with Database() as db:
            db.set_setting('collection_open','0')
        stats=self.call('scm_stats')
        self.assertFalse(stats['collection_open'])
        self.assertEqual((stats['revenue'],stats['registrations']), (0,0))
        self.role='user';self.denied(403,'scm_stats')
    def test_event_directory_groups_paid_purchases_and_restricts_access(self):
        from models import Giveaway, GiveawayParticipant
        with Database() as db:
            event=Giveaway(is_active=True, description='Event', raffle_threshold=5)
            db.db.add(event);db.db.flush()
            db.db.add_all([
                GiveawayParticipant(giveaway_id=event.id,user_id=101,name='First',tickets=2,status='paid'),
                GiveawayParticipant(giveaway_id=event.id,user_id=101,name='Changed',tickets=3,status='paid'),
                GiveawayParticipant(giveaway_id=event.id,user_id=202,name='Waiting',tickets=4,status='pending',receipt_file_id='private-telegram-file'),
                GiveawayParticipant(giveaway_id=event.id,user_id=303,name='Rejected',tickets=1,status='rejected'),
            ]);db.db.commit()
        roster=self.call('event_roster',page=0)
        self.assertEqual(roster['total'],1)
        self.assertEqual((roster['rows'][0]['name'],roster['rows'][0]['tickets'],roster['rows'][0]['eligible']),('First',5,True))
        applications=self.call('event_applications',page=0)
        self.assertEqual([r['status'] for r in applications['rows']],['pending','paid','paid','rejected'])
        self.assertTrue(applications['rows'][0]['has_receipt'])
        self.assertNotIn('private-telegram-file',json.dumps(applications))
        self.denied(400,'event_roster',page=True)
        self.role='user';self.denied(403,'event_roster');self.denied(403,'event_applications')
    def test_event_directory_paginates_and_ignores_inactive_events(self):
        from models import Giveaway, GiveawayParticipant
        with Database() as db:
            old=Giveaway(is_active=False,description='Old');new=Giveaway(is_active=True,description='New')
            db.db.add_all([old,new]);db.db.flush()
            db.db.add_all([GiveawayParticipant(giveaway_id=new.id,user_id=1000+i,name='User',tickets=1,status='paid') for i in range(27)])
            db.db.add(GiveawayParticipant(giveaway_id=old.id,user_id=999,name='Old user',tickets=1,status='paid'))
            db.db.commit()
        first=self.call('event_roster',page=0);last=self.call('event_roster',page=1)
        self.assertEqual((first['total'],len(first['rows']),len(last['rows'])),(27,25,2))
        self.assertTrue(first['has_more']);self.assertFalse(last['has_more'])
    @patch('config.config.ADMIN_IDS',[55])
    def test_event_review_requires_live_staff_and_is_single_use(self):
        from models import Giveaway, GiveawayParticipant
        from party_android_events import event_proof_token
        with Database() as db:
            event=Giveaway(is_active=True,description='Event');db.db.add(event);db.db.flush()
            entry=GiveawayParticipant(giveaway_id=event.id,user_id=1234567,tickets=5,status='pending',receipt_file_id='proof')
            db.db.add(entry);db.db.commit();eid,pid,proof=event.id,entry.id,event_proof_token(entry)
        self.denied(400,'event_review',event_id=eid,id=pid,approve=True)
        self.denied(409,'event_review',event_id=eid+1,id=pid,approve=True,confirm=True)
        self.role='user';self.denied(403,'event_review',event_id=eid,id=pid,approve=True,confirm=True)
        self.role='admin'
        with patch('config.config.ADMIN_IDS',[]):self.denied(403,'event_review',event_id=eid,id=pid,approve=True,confirm=True)
        self.denied(409,'event_review',event_id=eid,id=pid,view_token='old',approve=True,confirm=True)
        with Database() as db:
            row=db.get_giveaway_participant(pid);row.receipt_file_id='replacement';db.db.commit()
        self.denied(409,'event_review',event_id=eid,id=pid,view_token=proof,approve=True,confirm=True)
        with Database() as db:proof=event_proof_token(db.get_giveaway_participant(pid))
        result=self.call('event_review',event_id=eid,id=pid,view_token=proof,approve=True,confirm=True)
        self.assertEqual((result['status'],result['tickets']),('paid',5))
        self.denied(409,'event_review',event_id=eid,id=pid,view_token=proof,approve=False,confirm=True)
        with Database() as db: self.assertEqual(db.get_giveaway_participant(pid).status,'paid')
    @patch('config.config.ADMIN_IDS',[55])
    def test_event_finish_rechecks_pending_and_preserves_participants(self):
        from models import Giveaway, GiveawayParticipant
        with Database() as db:
            event=Giveaway(is_active=True,description='Event',raffle_threshold=2,media_chat_id=123)
            db.db.add(event);db.db.flush()
            db.db.add_all([GiveawayParticipant(giveaway_id=event.id,user_id=101,name='Winner',tickets=2,status='paid'),
                           GiveawayParticipant(giveaway_id=event.id,user_id=102,name='Pending',tickets=1,status='pending')])
            db.db.commit();eid=event.id
        preview=self.call('event_roster',page=0)
        self.assertEqual(preview['pending_count'],1)
        self.denied(409,'event_finish',event_id=eid,pending_count=0,confirm=True)
        self.denied(400,'event_finish',event_id=eid,pending_count=1)
        self.role='user';self.denied(403,'event_finish',event_id=eid,pending_count=1,confirm=True)
        self.role='admin'
        result=self.call('event_finish',event_id=eid,pending_count=1,confirm=True)
        self.assertEqual((result['pending'],result['_eligible_names']),(1,['Winner']))
        self.denied(409,'event_finish',event_id=eid,pending_count=1,confirm=True)
        with Database() as db:
            self.assertFalse(db.get_giveaway(eid).is_active)
            self.assertEqual(len(db.get_giveaway_participants(eid,status='')),2)
    def test_points_list_matches_bot_ledger_and_requires_staff(self):
        from models import PlusPoint
        with Database() as db:
            db.set_setting('welcome_chat_id','12345')
            db.db.add_all([PlusPoint(chat_id=12345,giver_id=1,receiver_id=1234567,amount=10,reason='test'),
                           PlusPoint(chat_id=12345,giver_id=1,receiver_id=2222222,amount=-5,reason='test'),
                           PlusPoint(chat_id=12345,giver_id=1,receiver_id=3333333,amount=4,reason='test'),
                           PlusPoint(chat_id=12345,giver_id=1,receiver_id=3333333,amount=-4,reason='test'),
                           PlusPoint(chat_id=99999,giver_id=1,receiver_id=4444444,amount=100,reason='test')])
            db.db.commit()
        report=self.call('points_list',page=0)
        self.assertEqual([(r['uid'],r['points']) for r in report['rows']],[(1234567,10),(2222222,-5)])
        self.assertEqual(report['total'],2)
        self.denied(400,'points_list',page=True)
        self.role='user';self.denied(403,'points_list')
    def test_points_list_pages_without_duplicate_entries(self):
        from models import PlusPoint
        with Database() as db:
            db.set_setting('welcome_chat_id','12345')
            db.db.add_all([PlusPoint(chat_id=12345,giver_id=1,receiver_id=2000000+i,amount=100-i,reason='test') for i in range(35)])
            db.db.commit()
        first=self.call('points_list',page=0)
        second=self.call('points_list',page=1)
        self.assertEqual(len(first['rows']),30);self.assertEqual(len(second['rows']),5)
        self.assertTrue(first['has_more']);self.assertFalse(second['has_more'])
        self.assertEqual([r['rank'] for r in second['rows']],list(range(31,36)))
        self.assertFalse(set(r['uid'] for r in first['rows']) & set(r['uid'] for r in second['rows']))
    @patch('config.config.ADMIN_IDS',[55])
    def test_collector_edit_is_round_scoped_and_staff_only(self):
        with Database() as db:
            db.set_setting('collection_1_collector_nick','Первый')
            db.set_setting('collection_1_collector_tag','FIRST')
        current=self.call('collector_get',slot=1)
        self.assertEqual(current['round_token'],'day1')
        self.call('collector_set',slot=1,round_token='day1',nick='Новый',tag='NEW',confirm=True)
        self.assertEqual(self.call('collector_get',slot=1)['nick'],'Новый')
        with self.engine.connect() as conn:
            entries=conn.execute(select(AUDIT).where(AUDIT.c.action=='collector')).mappings().all()
        self.assertEqual([(entry['actor'],entry['slot']) for entry in entries],[(55,1)])
        self.denied(409,'collector_set',slot=1,round_token='old',nick='Другой',tag='TAG',confirm=True)
        self.assertEqual(self.call('collector_get',slot=1)['nick'],'Новый')
        self.role='user'
        self.denied(403,'collector_get',slot=1)
        self.denied(403,'collector_set',slot=1,round_token='day1',nick='Чужой',tag='TAG',confirm=True)
    @patch('config.config.ADMIN_IDS',[55])
    def test_collector_second_round_does_not_change_first(self):
        with Database() as db:
            db.set_setting('collection_1_collector_nick','Первый')
            db.set_setting('collection_1_collector_tag','FIRST')
        self.call('collector_set',slot=2,round_token='night1',nick='Второй',tag='SECOND',confirm=True)
        self.assertEqual(self.call('collector_get',slot=2)['nick'],'Второй')
        self.assertEqual(self.call('collector_get',slot=1)['nick'],'Первый')
    @patch('config.config.ADMIN_IDS',[55])
    def test_collector_requires_confirmation_and_preserves_published_round(self):
        with Database() as db:
            db.set_setting('collection_1_collector_nick','Первый')
            db.set_setting('collection_1_collector_tag','FIRST')
        self.denied(400,'collector_set',slot=1,round_token='day1',nick='Новый',tag='NEW')
        with Database() as db:
            db.set_setting('collection_1_game_invite_published_token','day1')
        self.denied(409,'collector_set',slot=1,round_token='day1',nick='Новый',tag='NEW',confirm=True)
        self.assertEqual(self.call('collector_get',slot=1)['nick'],'Первый')
    def test_collector_rechecks_revoked_staff_rights(self):
        with Database() as db:
            db.set_setting('collection_1_collector_nick','Первый')
            db.set_setting('collection_1_collector_tag','FIRST')
        with patch('config.config.ADMIN_IDS',[]):
            self.denied(403,'collector_set',slot=1,round_token='day1',nick='Новый',tag='NEW',confirm=True)
        self.assertEqual(self.call('collector_get',slot=1)['nick'],'Первый')
    @patch('config.config.ADMIN_IDS',[55])
    def test_collector_invalid_or_closed_round_rejected(self):
        self.denied(400,'collector_get',slot=3)
        with Database() as db:
            db.configure_collection_slot(2,status='closed')
        self.denied(409,'collector_set',slot=2,round_token='night1',nick='Второй',tag='TWO',confirm=True)
    def test_native_game_profiles_shared_selection(self):
        from party_android_game_profiles import handle
        with Database() as db:
            self.assertEqual(handle(db,1234567,'game_profiles',{})['active'],1)
            with self.assertRaises(ChatError): handle(db,1234567,'game_profile_create',{'nickname':'Alt','tag':'tag'})
        with Database() as db:
            result=handle(db,1234567,'game_profile_create',{'nickname':'Alt','tag':'ALT_TAG'})
            self.assertEqual(result['active'],2)
            self.assertEqual(db.android_guest_profile(1234567),-1234567)
            self.assertEqual(db.get_second_profile(1234567).game_tag,'ALT_TAG')
        with Database() as db:
            self.assertEqual(handle(db,1234567,'game_profile_switch',{'slot':1})['active'],1)
            self.assertEqual(db.get_active_profile_slot(1234567),'1')
        with Database() as db:
            with self.assertRaises(ChatError): handle(db,1234567,'game_profile_create',{'nickname':'Third','tag':'THIRD'})
    def test_staff_overlay_schedule_uses_current_round_and_moscow_time(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        with Database() as db:
            db.set_setting('party_time','14:00')
            cfg=json.loads(db.get_collection_slot(2).settings_json)
            cfg['start_time']='21:00'
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps(cfg))
        now=datetime(2026,12,2,13,50,tzinfo=ZoneInfo('Europe/Moscow')).timestamp()
        with patch('time.time',return_value=now),patch('config.config.BOT_TIMEZONE','Europe/Moscow'):
            rows=self.call('overlay_schedule')
            self.assertEqual(rows['actor'],55)
            self.assertEqual([e['round'] for e in rows['events']],['day1','night1'])
            self.assertEqual(rows['events'][0]['due_ms'],int(now*1000))
            self.assertEqual(rows['events'][0]['start_ms']-rows['events'][0]['due_ms'],600000)
        self.role='user'
        self.denied(403,'overlay_schedule')

    def test_staff_inbox_not_controlled_by_notifications(self):
        with Database() as db:
            p=db.get_participant(1234567)
            p.receipt_status='pending';p.pending_role=ParticipantRole.RUBY
            db.db.commit()
        self.assertEqual(self.call('staff_inbox')['count'],1)
        self.assertEqual(self.call('staff_inbox')['tasks'][0]['target_uid'],1234567)
        self.role='user'
        self.denied(403,'staff_inbox')
    def test_roster_and_permission(self):
        r=self.call('roster',slot=1); self.assertEqual(r['rounds'],['day1','night1']); self.assertEqual(r['participants'][0]['uid'] if 'uid' in r['participants'][0] else r['participants'][0]['user_id'],1234567)
        self.role='user'; self.denied(403,'roster',slot=1); self.denied(403,'remove',**self.args()); self.denied(403,'audit'); self.assertEqual(self.call('eligibility')['period_days'],14)
    def test_public_roster_no_receipt_or_uid(self):
        self.role='user'
        rows=self.call('public_roster',slot=1)['participants']
        self.assertEqual(rows,[{'nick':'S','tag':'TAG','role':'ruby','staff_role':'user'}])
        self.assertEqual(self.call('public_roster',slot=2)['participants'],[])
        self.denied(400,'public_roster',slot=3)
    def test_round_terms_and_staff_projection(self):
        with Database() as db:
            p=db.get_participant(1234567)
            p.username='test_sponsor'; db.db.commit()
            db.set_setting('dynamic_admin_ids','1234567')
        self.role='user'
        card=self.call('round_details',slot=2)
        self.assertEqual(card['terms']['min_tickets'],1)
        self.assertEqual(card['terms']['min_diamonds'],200)
        self.assertEqual(card['terms']['ticket_price'],110)
        public=self.call('public_roster',slot=1)['participants'][0]
        self.assertEqual(public['staff_role'],'admin')
        self.assertNotIn('username',public)
        self.assertNotIn('user_id',public)
        self.assertNotIn('telegram_uid',public)
        self.role='admin'
        row=self.call('roster',slot=1)['participants'][0]
        self.assertEqual(row['username'],'test_sponsor')
        self.assertEqual(row['telegram_uid'],1234567)
        self.assertEqual(row['staff_role'],'admin')

    def test_staff_contact_private_and_replaceable(self):
        with patch.object(Database,'_android_check_receipt_admin',return_value=None):
            self.assertEqual(self.call('staff_contact_get',uid=1234567)['phone'],'')
            self.denied(400,'staff_contact_set',uid=1234567,phone='1234567')
            self.denied(400,'staff_contact_set',uid=1234567,phone='invalid',confirm=True)
            self.assertEqual(self.call('staff_contact_set',uid=1234567,phone='+7 (900) 123-45-67',confirm=True)['phone'],'+79001234567')
            self.role='user'
            self.denied(403,'staff_contact_get',uid=1234567)
            self.denied(403,'staff_contact_set',uid=1234567,phone='',confirm=True)
            self.assertNotIn('phone',self.call('public_roster',slot=1)['participants'][0])
            self.role='superadmin'
            self.assertEqual(self.call('staff_contact_get',uid=1234567)['phone'],'+79001234567')
            self.call('staff_contact_set',uid=1234567,phone='',confirm=True)
            self.assertEqual(self.call('staff_contact_get',uid=1234567)['phone'],'')
            self.assertNotIn('79001234567',json.dumps(self.call('audit')))

    def test_shortlists_survive_close_and_marks_are_private(self):
        with patch.object(Database,'_android_check_receipt_admin',return_value=None):
            current=self.call('shortlist',slot=1)
            self.assertEqual(current['participants'],[dict(uid=1234567,role='ruby',nick='S',tag='TAG',tickets=0,diamonds=200,done=False)])
            self.call('shortlist_mark',slot=1,round='day1',uid=1234567,done=True)
            with Database() as db:
                db.set_setting('rating_primary_round_counted','1')
                db.close_primary_round()
            saved=self.call('shortlist',slot=1)
            self.assertEqual(saved['status'],'finished')
            self.assertTrue(saved['participants'][0]['done'])
            self.assertEqual(saved['participants'][0]['diamonds'],200)
            self.assertEqual(saved['participants'][0]['tickets'],0)
            self.assertEqual(self.call('shortlist_history',slot=1)['rows'][0]['round_key'],'day1')
            self.call('shortlist_mark',slot=1,round='day1',uid=1234567,done=False)
            self.assertFalse(self.call('shortlist',slot=1)['participants'][0]['done'])
            self.assertEqual(self.call('shortlist',slot=2)['participants'],[])
            self.role='user'
            self.denied(403,'shortlist',slot=1)
            self.denied(403,'shortlist_history',slot=1)
            self.denied(403,'shortlist_mark',slot=1,round='day1',uid=1234567,done=True)

    def test_remove_audit_and_no_duplicate(self):
        result=self.call('remove',**self.args()); self.assertEqual(result['refund'],{'e':0,'pass':False})
        self.denied(409,'remove',**self.args())
        with Database() as db:
            self.assertEqual(db.get_participant(1234567).role,ParticipantRole.PENDING)
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(user_id=1234567).count(),1)
        self.assertEqual(self.call('audit')['audit'][0]['actor'],55)
    @patch('config.config.ADMIN_IDS',[55])
    def test_stale_round_and_confirmation(self):
        self.denied(400,'remove',**self.args(confirm=False)); self.denied(409,'remove',**self.args(round='older')); self.denied(409,'move',**self.args(target_round='older'))
        self.assertEqual(len(self.call('roster',slot=1)['participants']),1); self.assertEqual(self.call('audit')['audit'],[])
    @patch('config.config.ADMIN_IDS',[55])
    def test_move_requires_fresh_receipt(self):
        self.call('move',**self.args())
        with Database() as db:
            entry=db.get_collection_entry(2,1234567); self.assertEqual(entry.receipt_status,'not_submitted'); self.assertIsNone(entry.receipt_file_id)
        self.assertEqual(self.call('audit')['audit'][0]['action'],'move')
    def test_remove_second_preserves_first(self):
        with Database() as db:
            db.register_collection_two(1234567,'ruby',200,display_name='Sponsor')
            db.submit_collection_receipt(2,1234567,'receipt2'); db.review_collection_receipt(2,1234567,True)
        self.call('remove',**self.args(slot=2,round='night1',target_round='day1'))
        with Database() as db:
            self.assertEqual(db.get_participant(1234567).role,ParticipantRole.RUBY); self.assertIsNone(db.get_collection_entry(2,1234567))
    def test_paid_guest_original_refund_and_cooldown_both_rounds(self):
        from models import PlusPoint
        chat=-100987654
        cost=8000
        for slot in (1,2):
            uid=1234700+slot
            with Database() as db:
                for k,v in {'guest_admission_mode':'e','guest_e_cost':str(cost),'plus_redeem_cost':str(cost),'plus_points_chat_id':str(chat),'plus_guest_ratio_percent':'50','plus_guest_extra_slots':'0'}.items(): db.set_setting(k,v)
                settings=json.loads(db.get_collection_slot(2).settings_json); settings.update(guest_admission_mode='e',guest_e_cost=cost)
                db.configure_collection_slot(2,settings_json=json.dumps(settings))
                db.add_participant({'user_id':uid,'name':'Guest','game_nickname':'G','game_tag':str(uid),'role':ParticipantRole.PENDING})
                db.db.add(PlusPoint(chat_id=chat,giver_id=55,receiver_id=uid,amount=24000,reason='admin_grant')); db.db.commit()
                if slot==1: db.redeem_primary_guest_slot(uid,uid,chat,cost,2)
                else: db.redeem_collection_two_e_guest(uid,cost)
                self.assertTrue(db.paid_guest_wait_message(uid))
            row=next(r for r in self.call('roster',slot=slot)['participants'] if r['user_id']==uid)
            args=self.args(slot=slot,uid=uid,role='guest',amount=1,status=row['raw_status'],round='day1' if slot==1 else 'night1')
            self.assertEqual(self.call('remove',**args)['refund'],{'e':cost,'pass':False})
            self.denied(409,'remove',**args)
            with Database() as db:
                self.assertEqual(db.get_user_plus_total(chat,uid),24000)
                self.assertFalse(db.paid_guest_wait_message(uid))

class NativeGuestActionsTests(unittest.TestCase):
    def setUp(self):
        from roulette import RouletteBase
        from roulette_features import RouletteInventory
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine); RouletteBase.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine)); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.uid=1234567; self.role='user'; self.chat=-100987654
        self.s=Collections(self.engine,lambda c,t:(self.uid,self.role,'Guest'))
        from models import PlusPoint
        with Database() as db:
            for k,v in {'collection_open':'1','collection_test_mode':'0','collection_1_collector_round_token':'day1','max_guest':'2','guest_admission_mode':'e','guest_e_cost':'8000','plus_redeem_cost':'8000','plus_points_chat_id':str(self.chat)}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps({'collector_round_token':'night1','max_donat':4,'max_ruby':4,'max_guest':2,'max_tickets':20,'min_tickets':1,'min_ruby':200,'ticket_price':110,'ruby_price':1,'party_count':80,'guest_admission_mode':'e','guest_e_cost':8000}))
            for uid in (self.uid, self.uid+1):
                db.add_participant({'user_id':uid,'name':'Guest','game_nickname':'N'+str(uid),'game_tag':'T'+str(uid),'role':ParticipantRole.PENDING})
                db.db.add(PlusPoint(chat_id=self.chat,giver_id=55,receiver_id=uid,amount=24000,reason='admin_grant'))
                db.db.add(RouletteInventory(user_id=uid,request_key=str(uid),prize_id='guest',title='Guest pass',kind='pass',status='active'))
            db.db.commit()
    def call(self,action,**data): return self.s.call('test',action,data)
    def args(self,slot=1,**kw): return dict({'slot':slot,'round':'day1' if slot==1 else 'night1','profile_id':self.uid,'confirm':True},**kw)
    def denied(self,status,action,**kw):
        with self.assertRaises(ChatError) as c: self.call(action,**kw)
        self.assertEqual(c.exception.status,status)
    def balance(self):
        with Database() as db: return db.get_user_plus_total(self.chat,self.uid)
    def test_wallet_independent_of_closed_rounds(self):
        with Database() as db:
            db.set_setting('collection_open','0')
            db.configure_collection_slot(2,status='closed')
        result=self.call('wallet')
        self.assertEqual(result['balance'],24000)
        self.assertEqual(len(result['passes']),1)
        self.assertEqual(self.call('wallet',slot=999,uid=self.uid+1),result)

    def test_offer_and_e_across_rounds(self):
        offer=self.call('guest_offer',slot=1); self.assertEqual(offer['cost'],8000); self.assertEqual(len(offer['passes']),1)
        self.assertEqual(self.call('guest_e',**self.args(cost=8000))['balance'],16000)
        self.denied(409,'guest_e',**self.args(slot=2,cost=8000)); self.assertEqual(self.balance(),16000)
        self.denied(409,'guest_pass',**self.args(slot=2,pass_id=offer['passes'][0]['id']))
        self.role='admin'; self.assertEqual(self.call('audit')['audit'][0]['action'],'guest_e')
    def test_stale_round_wrong_price_and_foreign_profile(self):
        self.denied(409,'guest_e',**self.args(round='old',cost=8000)); self.denied(409,'guest_e',**self.args(slot=2,cost=1)); self.denied(400,'guest_e',**self.args(profile_id=self.uid+1,cost=8000)); self.assertEqual(self.balance(),24000)
    def test_pass_and_refund_both_slots(self):
        from roulette_features import RouletteInventory
        for slot in (1,2):
            self.role='user'; offer=self.call('guest_offer',slot=slot); pid=offer['passes'][0]['id']
            self.denied(409,'guest_pass',**self.args(slot=slot,round='old',pass_id=pid))
            self.assertEqual(self.call('guest_pass',**self.args(slot=slot,pass_id=pid))['charged_e'],0)
            self.denied(409,'guest_pass',**self.args(slot=slot,pass_id=pid)); self.assertEqual(self.balance(),24000)
            self.role='admin'; row=self.call('roster',slot=slot)['participants'][0]
            self.assertEqual(self.call('remove',slot=slot,uid=self.uid,role='guest',amount=1,status=row['raw_status'],round=offer['round'],confirm=True)['refund'],{'e':0,'pass':True})
            with Database() as db: self.assertEqual(db.db.get(RouletteInventory,pid).status,'active')
            self.assertFalse(self.call('eligibility')['wait_message'])
    def test_foreign_pass(self):
        from roulette_features import RouletteInventory
        with Database() as db: other=db.db.query(RouletteInventory).filter_by(user_id=self.uid+1).one().id
        self.denied(409,'guest_pass',**self.args(pass_id=other)); self.assertEqual(self.balance(),24000)
    def test_pending_receipt_not_overwritten(self):
        with Database() as db:
            p=db.get_participant(self.uid); p.pending_role=ParticipantRole.RUBY; p.receipt_status='pending'; p.receipt_file_id='test'; db.db.commit()
        self.assertEqual(self.call('guest_offer',slot=1)['available'],0)
        self.denied(409,'guest_e',**self.args(cost=8000)); self.assertEqual(self.balance(),24000)
    def test_block_both_rounds(self):
        from models import PlusPoint
        target=self.uid+1
        self.denied(403,'block',uid=target,reason='Test',confirm=True)
        with Database() as db:
            p=db.get_participant(target); p.role=ParticipantRole.RUBY; p.ruby_amount=200; db.db.commit()
            db.register_collection_two(target,'ruby',200,display_name='Guest')
            db.submit_collection_receipt(2,target,'receipt'); db.review_collection_receipt(2,target,True)
        self.role='admin'; self.denied(403,'block',uid=target,reason='Test',confirm=True)
        self.role='superadmin'; self.denied(400,'block',uid=target,reason='Test',confirm=False)
        with patch('utils.is_admin',return_value=False), patch('config.config.ADMIN_IDS',[self.uid]):
            self.assertTrue(self.call('block',uid=target,reason='Test',confirm=True)['blocked'])
            self.denied(409,'block',uid=target,reason='Test',confirm=True)
        with Database() as db:
            self.assertTrue(db.is_user_blocked(target)); self.assertEqual(db.get_participant(target).role,ParticipantRole.PENDING); self.assertIsNone(db.get_collection_entry(2,target)); self.assertEqual(db.get_user_plus_total(self.chat,target),0)
        self.assertEqual(self.call('audit')['audit'][0]['action'],'block')
        self.role='admin'; self.denied(403,'unblock',uid=target,reason='Test',confirm=True)
        self.role='superadmin'
        with patch('config.config.ADMIN_IDS',[self.uid, self.uid+2]):
            other=Collections(self.engine,lambda c,t:(self.uid+2,'superadmin','Other'))
            with self.assertRaises(ChatError) as err:
                other.call('test','unblock',dict(uid=target,reason='Test',confirm=True))
            self.assertEqual(err.exception.status,409)
            self.assertFalse(self.call('unblock',uid=target,reason='Test',confirm=True)['blocked'])
            self.denied(409,'unblock',uid=target,reason='Test',confirm=True)
        with Database() as db:
            self.assertFalse(db.is_user_blocked(target))
            self.assertEqual(db.get_user_plus_total(self.chat,target),0)
        self.assertEqual(self.call('audit')['audit'][0]['action'],'unblock')

    def test_cancel_round_e_and_pass_refunds(self):
        from roulette_features import RouletteInventory
        for slot in (1,2):
            self.role='user'
            self.call('guest_e',**self.args(slot=slot,cost=8000))
            other=self.uid+1
            with Database() as db:
                pid=db.db.query(RouletteInventory).filter_by(user_id=other).first().id
                db.set_setting('dynamic_admin_ids',str(self.uid))
            other_service=Collections(self.engine,lambda c,t:(other,'user','Other'))
            other_service.call('test','guest_pass',dict(self.args(slot=slot,pass_id=pid),profile_id=other))
            self.role='admin'
            data=dict(slot=slot,round='day1' if slot==1 else 'night1',confirm=True,manual_refunds_ack=True,reason='Отмена')
            result=self.call('cancel_round',**data);self.denied(409,'cancel_round',**data)
            self.assertEqual({(r['uid'],r['e'],r['pass']) for r in result['refunds']},{(self.uid,8000,False),(other,0,True)})
            self.assertEqual(self.balance(),24000)
            with Database() as db:
                self.assertEqual(db.db.get(RouletteInventory,pid).status,'active')
                self.assertFalse(db.paid_guest_wait_message(self.uid));self.assertFalse(db.paid_guest_wait_message(other))


class CollectionRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_roster_and_unblock_route_allowlist(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from party_android_collections import install_routes
        import os
        app=web.Application(); install_routes(app)
        def fake_call(service,token,action,data):
            self.assertEqual(token,'test-token')
            if action=='public_roster': return {'participants':[{'nick':'S','tag':'TAG','role':'ruby'}]}
            if action in ('collector_get','collector_set','points_list'): return {'ok':True,'action':action}
            raise ChatError('forbidden',403)
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}),patch.object(Collections,'call',fake_call):
            async with TestClient(TestServer(app)) as client:
                headers={'Authorization':'Bearer test-token'}
                roster=await client.post('/api/party/android/collections/public_roster',json={'slot':1},headers=headers)
                self.assertEqual(roster.status,200)
                self.assertEqual((await roster.json())['participants'][0]['tag'],'TAG')
                release=await client.post('/api/party/android/collections/unblock',json={'uid':123},headers=headers)
                self.assertEqual(release.status,403)
                for action in ('collector_get','collector_set','points_list'):
                    response=await client.post('/api/party/android/collections/'+action,json={'slot':1},headers=headers)
                    self.assertEqual(response.status,200)
                    self.assertEqual((await response.json())['action'],action)

class CollectorHttpIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_routes_enforce_roles_and_round_tokens(self):
        import os
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from party_android_collections import install_routes
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        engine=create_engine('sqlite:///'+tmp.name+'/test.db');self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        factory=sessionmaker(bind=engine)
        role=['admin']
        def actor(conn,token):
            if token!='test-token':raise ChatError('unauthorized',401)
            return 55,role[0],'Staff'
        def init(service,unused):service.engine,service.actor=engine,actor
        with patch('database.SessionLocal',factory),patch('config.config.ADMIN_IDS',[55]),patch.object(Collections,'__init__',init),patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}):
            Database._settings_cache.clear()
            self.addCleanup(Database._settings_cache.clear)
            with Database() as db:
                for key,value in {'collection_open':'1','collection_1_collector_round_token':'day',
                    'collection_1_collector_nick':'Первый','collection_1_collector_tag':'FIRST',
                    'welcome_chat_id':'12345'}.items():db.set_setting(key,value)
            app=web.Application();install_routes(app)
            async with TestClient(TestServer(app)) as client:
                base='/api/party/android/collections/'
                headers={'Authorization':'Bearer test-token'}
                get=await client.post(base+'collector_get',json={'slot':1},headers=headers)
                self.assertEqual(get.status,200);self.assertEqual((await get.json())['round_token'],'day')
                update={'slot':1,'round_token':'day','nick':'Второй','tag':'SECOND','confirm':True}
                result=await client.post(base+'collector_set',json=update,headers=headers)
                self.assertEqual(result.status,200)
                stale=await client.post(base+'collector_set',json=dict(update,round_token='old'),headers=headers)
                self.assertEqual(stale.status,409)
                points=await client.post(base+'points_list',json={'page':0},headers=headers)
                self.assertEqual(points.status,200);self.assertEqual((await points.json())['total'],0)
                for action in ('event_roster','event_applications'):
                    response=await client.post(base+action,json={'page':0},headers=headers)
                    self.assertEqual(response.status,200)
                    self.assertFalse((await response.json())['active'])
                role[0]='user'
                for action,body in [('collector_get',{'slot':1}),('collector_set',update),('points_list',{'page':0}),('event_roster',{'page':0}),('event_applications',{'page':0})]:
                    response=await client.post(base+action,json=body,headers=headers)
                    self.assertEqual(response.status,403)
