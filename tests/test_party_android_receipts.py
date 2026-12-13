import json
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, ParticipantRole, ReceiptApproval
from database import Database
from party_android_receipts import Receipts, media_type, BoundedBuffer, MAX_MEDIA
from party_android_chat import ChatError

class ReceiptsTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        factory=sessionmaker(bind=self.engine)
        for module in ('database','receipt_discipline'):
            p=patch(module+'.SessionLocal',factory); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.uid=55; self.role='admin'; self.player=1234567
        self.s=Receipts(self.engine,lambda c,t:(self.uid,self.role,'Staff'))
        with Database() as db:
            for k,v in {'collection_open':'1','collection_test_mode':'0','collection_1_collector_round_token':'day1','max_donat':'4','max_ruby':'4','max_guest':'2','max_tickets':'20','min_tickets_override':'1','min_ruby_override':'1','price_per_ticket':'110','dynamic_admin_ids':'55'}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps({'collector_round_token':'night1','max_donat':4,'max_ruby':4,'max_guest':2,'max_tickets':20,'min_tickets':1,'min_ruby':200,'ticket_price':110,'ruby_price':1,'party_count':80}))
            db.add_participant({'user_id':self.player,'name':'Dealer','game_nickname':'D','game_tag':'TAG','role':ParticipantRole.PENDING})
            db.set_pending_payment(self.player,ParticipantRole.DONAT,2,0,220,'first-proof')
            db.register_collection_two(self.player,'donat',2,require_identity=True)
            db.submit_collection_receipt(2,self.player,'second-proof',require_identity=True)
    def call(self,action,**kw): return self.s.call('test',action,kw)
    def args(self,slot):
        result=self.call('pending',slot=slot); row=result['receipts'][0]
        return {'slot':slot,'uid':row['uid'],'round':result['round'],'receipt_token':row['receipt_token'],'confirm':True,'approve':True}
    def denied(self,status,action,**kw):
        with self.assertRaises(ChatError) as e:self.call(action,**kw)
        self.assertEqual(e.exception.status,status)
    @patch('config.config.ADMIN_IDS',[55])
    def test_event_media_checks_current_event_entry_and_staff_role(self):
        from models import Giveaway, GiveawayParticipant
        from party_android_events import event_proof_token
        with Database() as db:
            event=Giveaway(is_active=True,description='Event'); old=Giveaway(is_active=False,description='Old')
            db.db.add_all([event,old]);db.db.flush()
            entry=GiveawayParticipant(giveaway_id=event.id,user_id=self.player,status='pending',receipt_file_id='proof')
            other=GiveawayParticipant(giveaway_id=old.id,user_id=self.player,status='paid',receipt_file_id='old-proof')
            empty=GiveawayParticipant(giveaway_id=event.id,user_id=self.player,status='paid',receipt_file_id='')
            db.db.add_all([entry,other,empty]);db.db.commit()
            eid, pid, oid, empty_id, token = event.id, entry.id, other.id, empty.id, event_proof_token(entry)
        self.assertEqual(self.call('event_media',event_id=eid,id=pid,view_token=token),'proof')
        self.denied(409,'event_media',event_id=eid,id=pid,view_token='old')
        with Database() as db:
            row=db.get_giveaway_participant(pid);row.tickets=9;db.db.commit()
        self.denied(409,'event_media',event_id=eid,id=pid,view_token=token)
        self.denied(404,'event_media',event_id=eid,id=oid)
        self.denied(404,'event_media',event_id=eid,id=empty_id)
        self.denied(400,'event_media',event_id=eid,id=True)
        self.denied(409,'event_media',event_id=eid+100,id=pid)
        self.role='user';self.denied(403,'event_media',event_id=eid,id=pid)
        self.role='admin'
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        with patch('config.config.ADMIN_IDS',[]):self.denied(403,'event_media',event_id=eid,id=pid)
    def test_android_verdict_identifies_authenticated_reviewer(self):
        from party_android_receipts import android_receipt_verdict_text
        for slot in (1,2):
            result=self.call('review',**self.args(slot))
            self.assertEqual(result['reviewer_name'],'Staff')
            self.assertEqual(result['reviewer_role'],'admin')
            self.assertEqual(result['review_source'],'android')
            notice=android_receipt_verdict_text(result)
            self.assertIn(f'Сбор №{slot}',notice)
            self.assertIn('Ваш чек подтверждён',notice)
            self.assertIn('Модератор: Staff · SCM Android',notice)
        rejected=dict(result,status='rejected',reviewer_name='',reviewer_role='superadmin')
        self.assertIn('Администратор: ID 55 · SCM Android',android_receipt_verdict_text(rejected))
        self.assertIn('отклонён',android_receipt_verdict_text(rejected))
        self.assertIn('Докупка №7 подтверждена',android_receipt_verdict_text(dict(result,topup_id=7),topup=True))

    def test_admin_review_both_rounds(self):
        for slot in (1,2):
            args=self.args(slot); self.assertEqual(self.call('media',**args), 'first-proof' if slot==1 else 'second-proof')
            r=self.call('review',**args); self.assertEqual(r['status'],'approved'); self.assertIsNotNone(r['approval_id']); self.denied(409,'review',**args)
        with Database() as db:
            self.assertEqual(db.get_participant(self.player).tickets,2); self.assertEqual(db.get_collection_entry(2,self.player).tickets,2)
            self.assertEqual(db.db.query(ReceiptApproval).count(),2)
            from party_android_collections import AUDIT
            self.assertEqual(len(db.db.execute(AUDIT.select()).all()),2)
    def test_reject_and_stale_replacement(self):
        for slot in (1,2):
            args=self.args(slot); args['approve']=False
            self.assertEqual(self.call('review',**args)['status'],'rejected')
            with Database() as db:
                if slot==1: db.set_pending_payment(self.player,ParticipantRole.DONAT,2,0,220,'new-first')
                else: db.submit_collection_receipt(2,self.player,'new-second')
            self.denied(409,'review',**args)
            self.denied(409,'media',**args)
            self.assertEqual(self.call('pending',slot=slot)['receipts'][0]['status'],'pending')
    def test_receipt_identity_uses_exact_game_profile_and_telegram_name(self):
        rows=self.call('applications')['tasks']
        self.assertEqual({r['slot'] for r in rows},{1,2})
        for row in rows:
            self.assertEqual(row['telegram_name'],'Dealer')
            self.assertEqual(row['game_profile'],1)
            self.assertEqual(row['nick'],'D')
        with Database() as db:
            db.add_participant({'user_id':-self.player,'name':'Dealer','game_nickname':'Alt','game_tag':'ALT','role':ParticipantRole.PENDING})
            db.set_pending_payment(-self.player,ParticipantRole.DONAT,1,0,110,'alt-proof')
        rows=self.call('applications')['tasks']
        alt=next(r for r in rows if r['uid']==-self.player)
        self.assertEqual((alt['telegram_name'],alt['game_profile'],alt['nick'],alt['tag']),('Dealer',2,'Alt','ALT'))

    def test_applications_retained_and_exact_warning(self):
        for slot in (1,2):
            rows=self.call('applications')['tasks']
            self.assertTrue(any(r['slot']==slot and r['status']=='pending' for r in rows))
            args=self.args(slot)
            result=self.call('review',**args)
            row=next(r for r in self.call('applications')['tasks'] if r['slot']==slot and r['status']=='approved')
            self.assertEqual(row['reviewer_id'],55)
            self.assertEqual(row['approval_id'],result['approval_id'])
            self.assertFalse(row['can_warn'])
            media=dict(slot=slot,round=row['round'],uid=row['uid'],decision_id=row['decision_id'],view_token=row['view_token'])
            self.assertEqual(self.call('application_media',**media),'first-proof' if slot==1 else 'second-proof')
            self.denied(409,'application_media',**dict(media,round='old'))
        self.assertEqual(self.call('applications')['count'],0)
        self.role='superadmin';self.uid=99
        from config import config
        with patch.object(config,'ADMIN_IDS',[99]):
            row=self.call('applications')['tasks'][0]
            self.assertTrue(row['can_warn'])
            self.call('warn',approval_id=row['approval_id'],confirm=True)
            row=next(r for r in self.call('applications')['tasks'] if r['approval_id']==row['approval_id'])
            self.assertEqual(row['warning_level'],1)
            self.assertFalse(row['can_warn'])
        with Database() as db: db.set_setting('collection_open','0')
        self.role='admin';self.uid=55
        self.assertTrue(all(r['slot']==2 for r in self.call('applications')['tasks']))
        self.role='user'
        self.denied(403,'applications')
    def test_receipt_history_batches_approval_reads_and_preserves_exact_links(self):
        from sqlalchemy import event
        from models import ReceiptApplicationDecision
        from party_android_application_history import applications
        from config import config
        with Database() as db:
            for n in range(24):
                target=900000+n
                approval=ReceiptApproval(admin_id=55,player_id=target,source="ci")
                db.db.add(approval)
                db.db.flush()
                db.db.add(ReceiptApplicationDecision(
                    slot=1,round_token="day1",user_id=target if n!=23 else -target,
                    receipt_file_id=f"history-{n}",nickname=f"Old {n}",tag="HIST",
                    role="donat",tickets=1,price=110,status="approved",
                    reviewer_id=55,reviewer_name="Saved moderator",reviewer_role="admin",
                    approval_id=approval.id))
            db.db.commit()
        approval_reads=[]
        def count(conn,cursor,statement,parameters,context,executemany):
            if "FROM receipt_approvals" in statement and statement.lstrip().upper().startswith("SELECT"):
                approval_reads.append(statement)
        event.listen(self.engine,"before_cursor_execute",count)
        try:
            with patch.object(config,"ADMIN_IDS",[99]), Database() as db:
                rows=applications(db,"superadmin")["tasks"]
        finally:
            event.remove(self.engine,"before_cursor_execute",count)
        history=[r for r in rows if r.get("decision_id")]
        self.assertEqual(len(history),24)
        self.assertEqual(len(approval_reads),1)
        self.assertEqual(sum(r["can_warn"] for r in history),23)
        mismatched=next(r for r in history if r["uid"]<0)
        self.assertIsNone(mismatched["approval_id"])
        self.assertFalse(mismatched["can_warn"])
        self.assertTrue(all(r["reviewer_name"]=="Saved moderator" for r in history))
        self.assertTrue(all(r["tag"]=="HIST" for r in history))

    def test_telegram_verdict_replaces_pending_in_android_queue(self):
        # The bot's callbacks call these methods with sanction_actor but no
        # android_actor. Both clients must see the same committed decision.
        with Database() as db:
            db.add_participant({'user_id':55,'name':'Review moderator','game_nickname':'Review','game_tag':'ADMIN','role':ParticipantRole.PENDING})
        first=self.args(1)
        second=self.args(2)
        with Database() as db:
            row,reason=db.approve_payment(self.player,expected_token=first['receipt_token'],require_identity=True,sanction_actor=55)
            self.assertIsNotNone(row,reason)
            db.review_collection_receipt(2,self.player,approve=True,expected_receipt_token=second['receipt_token'],require_identity=True,sanction_actor=55)
        result=self.call('applications')
        self.assertEqual(result['count'],0)
        for slot,file in ((1,'first-proof'),(2,'second-proof')):
            rows=[r for r in result['tasks'] if r['slot']==slot]
            self.assertEqual([r['status'] for r in rows],['approved'])
            r=rows[0]
            self.assertEqual(r['reviewer_id'],55)
            self.assertEqual(r['reviewer_name'],'Review moderator')
            self.assertTrue(r['has_receipt'])
            self.assertEqual(self.call('application_media',slot=slot,round=r['round'],uid=r['uid'],decision_id=r['decision_id'],view_token=r['view_token']),file)
            self.assertEqual(self.call('pending',slot=slot)['receipts'],[])

    def test_rejected_application_keeps_file(self):
        args=self.args(1);args['approve']=False
        self.call('review',**args)
        row=next(r for r in self.call('applications')['tasks'] if r['slot']==1)
        self.assertEqual(row['status'],'rejected')
        self.assertEqual(row['reviewer_id'],55)
        self.assertEqual(self.call('application_media',slot=1,round=row['round'],uid=row['uid'],decision_id=row['decision_id'],view_token=row['view_token']),'first-proof')
        with Database() as db: db.set_pending_payment(self.player,ParticipantRole.DONAT,2,0,220,'replacement')
        self.assertEqual({r['status'] for r in self.call('applications')['tasks'] if r['slot']==1},{'pending','rejected'})
    def test_round_and_confirmation(self):
        for slot in (1,2):
            args=self.args(slot); self.denied(409,'review',**dict(args,round='old')); self.denied(400,'review',**dict(args,confirm=False)); self.denied(400,'review',**dict(args,approve='true'))
            self.assertEqual(len(self.call('pending',slot=slot)['receipts']),1)
    def test_private_permissions(self):
        args=self.args(1); self.role='user'; self.uid=self.player
        self.denied(403,'media',**args); self.denied(403,'review',**args); self.denied(403,'pending',slot=1); self.denied(403,'archive'); self.denied(403,'discipline'); self.denied(403,'warn',approval_id=1,confirm=True)
        own=self.call('mine')['receipts']; self.assertEqual({r['slot'] for r in own},{1,2}); self.assertTrue(all('receipt_token' not in r and 'file_id' not in r for r in own))
        self.uid+=1; self.assertEqual(self.call('mine')['receipts'],[])
    def test_own_draft_is_not_reported_as_review(self):
        with Database() as db:
            p=db.get_collection_entry(2,self.player)
            p.receipt_file_id=None
            p.receipt_status='not_submitted'
            db.db.commit()
        self.uid=self.player;self.role='user'
        rows={r['slot']:r for r in self.call('mine')['receipts']}
        self.assertEqual(rows[1]['payment_state'],'review')
        self.assertTrue(rows[1]['has_receipt'])
        self.assertEqual(rows[2]['payment_state'],'draft')
        self.assertFalse(rows[2]['has_receipt'])
        self.assertTrue(rows[2]['can_resume'])

    def test_sponsor_no_discipline(self):
        with Database() as db:
            p=db.get_participant(self.player); p.pending_role=ParticipantRole.RUBY; p.pending_tickets=0; p.pending_ruby_amount=200; p.pending_total_price=0; db.db.commit()
        self.assertIsNone(self.call('review',**self.args(1))['approval_id'])
    def test_warning_superadmin_only(self):
        aid=self.call('review',**self.args(1))['approval_id']; self.denied(403,'warn',approval_id=aid,confirm=True)
        from config import config
        self.uid=99; self.role='superadmin'
        p=patch.object(config,"ADMIN_IDS",[99]); p.start(); self.addCleanup(p.stop)
        self.assertEqual(self.call('warn',approval_id=aid,confirm=True)['level'],1)
        self.assertFalse(self.call('warn',approval_id=aid,confirm=True)['new'])
    def test_revoked_admin_cannot_review(self):
        args=self.args(1)
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        self.denied(403,'review',**args)
        with Database() as db: self.assertEqual(db.get_participant(self.player).receipt_status,'pending')
    def test_archive_metadata(self):
        from models import CollectionEntryArchive
        with Database() as db:
            db.db.add(CollectionEntryArchive(collection_id=0,user_id=self.player,game_nickname='Dealer',role='donat',tickets=2,ruby_amount=0,total_price=220,receipt_file_id='private-proof',receipt_status='approved',outcome='removed')); db.db.commit()
        r=self.call('archive')['receipts'][0]; self.assertEqual(r['slot'],1); self.assertTrue(r['has_receipt']); self.assertNotIn('receipt_file_id',r)
        self.role='user'; self.denied(403,'archive')
    def test_current_receipts_read_only_both_rounds(self):
        for slot in (1,2):
            data=self.call('current',slot=slot)
            row=data['receipts'][0]
            args=dict(slot=slot,uid=row['uid'],round=data['round'],view_token=row['view_token'])
            self.assertEqual(row['status'],'pending')
            self.assertEqual(row['role'],'donat')
            self.assertEqual(row['tickets'],2)
            self.assertEqual(self.call('current_media',**args),'first-proof' if slot==1 else 'second-proof')
            self.denied(409,'current_media',**dict(args,round='old'))
            self.denied(409,'current_media',**dict(args,view_token='0'*64))
            self.denied(400,'review',**args)
            self.call('review',**self.args(slot))
            with Database() as db:
                p=db.get_participant(self.player) if slot==1 else db.get_collection_entry(2,self.player)
                p.receipt_file_id='approved-proof';db.db.commit()
            data=self.call('current',slot=slot)
            row=data['receipts'][0]
            self.assertEqual(row['status'],'approved')
            self.denied(409,'current_media',**args)
            args['view_token']=row['view_token']
            self.assertEqual(self.call('current_media',**args),'approved-proof')
            self.role='user'
            self.denied(403,'current',slot=slot)
            self.denied(403,'current_media',**args)
            self.role='admin'
    def test_media_validation(self):
        self.assertEqual(media_type(b'%PDF-1.7'),'application/pdf')
        with self.assertRaises(ValueError):media_type(b'<html>')
        buf=BoundedBuffer(); buf.seek(MAX_MEDIA)
        with self.assertRaises(ValueError):buf.write(b'x')

class ReceiptDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_event_media_route_rechecks_access_after_download(self):
        import os
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from party_android_receipts import install_routes
        calls=[]
        def fake_call(service,token,action,data):
            calls.append(action)
            if len(calls)>1: raise ChatError('forbidden',403)
            return 'private-file-id'
        async def fake_download(token,file_id):
            self.assertEqual(file_id,'private-file-id')
            return b'\xff\xd8\xffimage','image/jpeg'
        app=web.Application();install_routes(app)
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}), patch.object(Receipts,'call',fake_call), patch('party_android_receipts.fetch_receipt_media',fake_download):
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/api/party/android/receipts/event_media',json={'event_id':1,'id':2},headers={'Authorization':'Bearer token'})
                self.assertEqual(response.status,403)
                self.assertEqual(calls,['event_media','event_media'])
                self.assertNotIn('private-file-id',await response.text())
    async def test_download_without_size_and_with_bounded_stream(self):
        from party_android_receipts import fetch_receipt_media
        class Response:
            status=200
            content_length=None
            def __init__(self,payload=None,raw=b''):
                self.payload=payload; self.raw=raw; self.content=self
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            async def json(self): return self.payload
            async def iter_chunked(self,size):
                yield self.raw
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): pass
            def post(self,url,**kw):
                assert kw['json']=={'file_id':'proof'} and not kw['allow_redirects']
                return Response({'ok':True,'result':{'file_path':'photos/file.jpg'}})
            def get(self,url,**kw):
                assert url.endswith('/photos/file.jpg') and not kw['allow_redirects']
                return Response(raw=b'\xff\xd8\xffsample')
        raw,mime=await fetch_receipt_media('test-token','proof',lambda **kw:Session())
        self.assertEqual(raw,b'\xff\xd8\xffsample')
        self.assertEqual(mime,'image/jpeg')
        class Oversized(Session):
            def get(self,url,**kw):
                response=Response(raw=b'x')
                response.content_length=MAX_MEDIA+1
                return response
        with self.assertRaises(ChatError) as exc:
            await fetch_receipt_media('test-token','proof',lambda **kw:Oversized())
        self.assertEqual(exc.exception.status,413)
