import unittest,tempfile,json,time
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base,ParticipantRole
from database import Database
from party_android_payment import Payments
from party_android_chat import ChatError

class PaymentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine)); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.uid=1234567; self.service=Payments(self.engine,lambda c,t:(self.uid,'user','D'))
        with Database() as db:
            for k,v in {'collection_open':'1','collection_test_mode':'0','collection_1_collector_round_token':'day1','max_donat':'4','max_ruby':'4','max_guest':'2','max_tickets':'20','min_tickets_override':'1','min_ruby_override':'1','price_per_ticket':'110','payment_method':'card','payment_details_card':'test details'}.items(): db.set_setting(k,v)
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps({'collector_round_token':'night1','max_donat':4,'max_ruby':4,'max_guest':2,'max_tickets':20,'min_tickets':1,'min_ruby':200,'ticket_price':110,'ruby_price':1,'payment_details':'test second'}))
            db.add_participant({'user_id':self.uid,'name':'Dealer','game_nickname':'D','game_tag':'TAG','role':ParticipantRole.PENDING})
    def args(self,slot,role='donat',amount=2): return dict(slot=slot,round='day1' if slot==1 else 'night1',profile=self.uid,role=role,amount=amount)
    def call(self,action,data,file_id=None):return self.service.call('test',action,data,file_id)
    def begin(self,slot,role='donat',amount=2):
        data=self.args(slot,role,amount); q=self.call('quote',data); self.assertNotIn('details',q); return self.call('begin',dict(data,price=q['price'],consent=True))
    def test_dealer_both(self):
        for slot in (1,2):
            d=self.begin(slot); self.assertEqual(d['price'],220); self.assertTrue(d['details']); self.assertGreater(d['deadline'],time.time()); self.assertEqual(self.call('upload_check',d)['draft'],d['draft'])
            self.assertEqual(self.call('upload_commit',d,'proof'+str(slot))['status'],'pending')
            with self.assertRaises(ChatError):self.call('upload_commit',d,'newproof')
        with Database() as db:
            p=db.get_participant(self.uid); self.assertEqual(p.role,ParticipantRole.PENDING); self.assertEqual(p.pending_tickets,2)
            self.assertEqual(db.get_collection_entry(2,self.uid).receipt_status,'pending')
    def test_evening_quote_reuses_ticket_capacity_and_preserves_receipt_reservations(self):
        other=7654321
        with Database() as db:
            db.add_participant({'user_id':other,'name':'Other dealer','game_nickname':'Other','game_tag':'OTHER','role':ParticipantRole.PENDING})
            db.register_collection_two(other,'donat',19,require_identity=True)
            db.submit_collection_receipt(2,other,'reserved-proof',require_identity=True)
        with patch.object(Database,'_second_proven_ticket_total',side_effect=AssertionError('quote must not rescan tickets')):
            self.assertEqual(self.call('quote',self.args(2,amount=1))['price'],110)
            with self.assertRaises(ChatError):
                self.call('quote',self.args(2,amount=2))
            self.assertEqual(self.call('quote',self.args(2,'ruby',200))['price'],0)
        with Database() as db:
            db.review_collection_receipt(2,other,False)
        self.assertEqual(self.call('quote',self.args(2,amount=2))['price'],220)

    def test_paid_roles_cannot_overlap_in_same_collection(self):
        for slot in (1,2):
            d=self.begin(slot,'donat',2)
            with self.assertRaises(ChatError):self.begin(slot,'ruby',200)
            self.call('upload_commit',d,'role-proof-'+str(slot))
            with self.assertRaises(ChatError):self.begin(slot,'ruby',200)

    def test_native_receipt_visible_in_shared_moderator_queue(self):
        from party_android_receipts import Receipts
        staff=Receipts(self.engine,lambda c,t:(55,'admin','Moderator'))
        with Database() as db: db.set_setting('dynamic_admin_ids','55')
        for slot in (1,2):
            draft=self.begin(slot)
            file_id='android-proof-'+str(slot)
            self.call('upload_commit',draft,file_id)
            pending=staff.call('staff-test','pending',{'slot':slot})
            row=next(row for row in pending['receipts'] if row['uid']==self.uid)
            self.assertEqual(row['status'],'pending')
            args={'slot':slot,'uid':self.uid,'round':pending['round'],'receipt_token':row['receipt_token']}
            self.assertEqual(staff.call('staff-test','media',args),file_id)
            with Database() as db:
                if slot==1:
                    self.assertEqual(db.get_participant(self.uid).receipt_file_id,file_id)
                else:
                    self.assertEqual(db.get_collection_entry(2,self.uid).receipt_file_id,file_id)
        # Repeated upload must never overwrite the existing proof.
        with self.assertRaises(ChatError):self.call('upload_commit',draft,'duplicate-proof')

    def test_sponsor_no_charge(self):
        for slot in (1,2):
            d=self.begin(slot,'ruby',200); self.assertEqual(d['price'],0); self.assertEqual(d['details'],''); self.assertEqual(self.call('upload_commit',d,'sponsor'+str(slot))['status'],'pending')
    def test_consent_price_and_profile(self):
        for slot in (1,2):
            data=self.args(slot)
            for changes in ({'consent':False,'price':220},{'consent':True,'price':1},{'consent':True,'price':220,'profile':self.uid+1},{'consent':True,'price':220,'round':'old'}):
                with self.assertRaises(ChatError):self.call('begin',dict(data,**changes))
    def test_stale_and_timeout(self):
        a=self.begin(1); b=self.begin(2)
        with Database() as db:
            db.set_setting('primary_payment_started:'+str(self.uid),str(time.time()-301))
            from datetime import datetime,timedelta
            db.get_collection_entry(2,self.uid).joined_at=datetime.now()-timedelta(minutes=6); db.db.commit()
        for d in (a,b):
            with self.assertRaises(ChatError):self.call('upload_commit',d,'late')
    def test_participation_state_and_primary_retry(self):
        for slot in (1,2):
            args=self.args(slot)
            before=self.call('state',args)
            self.assertEqual(before['state'],'new')
            self.assertTrue(before['can_dealer'])
            self.assertFalse(before['can_topup'])
            draft=self.begin(slot)
            self.assertEqual(self.call('state',args)['state'],'draft')
            self.call('upload_commit',draft,'proof'+str(slot))
            review=self.call('state',args)
            self.assertEqual(review['state'],'review')
            self.assertFalse(review['can_dealer'])
            self.assertFalse(review['can_resume'])
        with Database() as db: db.reject_payment(self.uid)
        retry=self.call('state',self.args(1))
        self.assertEqual(retry['state'],'rejected')
        self.assertTrue(retry['can_resume'])
        replacement=self.call('draft',self.args(1))
        self.assertIsNone(replacement['deadline'])
        self.assertEqual(self.call('upload_commit',replacement,'fixed')['status'],'pending')

    def test_rejected_second_can_resubmit(self):
        d=self.begin(2); self.call('upload_commit',d,'proof')
        with Database() as db: db.review_collection_receipt(2,self.uid,False)
        replacement=self.call('draft',self.args(2)); self.assertNotEqual(d['draft'],replacement['draft']); self.assertEqual(self.call('upload_commit',replacement,'new-proof')['status'],'pending')
    def test_no_requisites_without_consent_and_no_reset(self):
        d=self.begin(1); self.assertNotIn('details',self.call('draft',self.args(1)))
        with self.assertRaises(ChatError):self.begin(1)
        self.assertEqual(self.call('draft',self.args(1))['draft'],d['draft'])
    def test_changed_round_after_upload_check(self):
        d=self.begin(1); self.call('upload_check',d)
        with Database() as db: db.set_setting('collection_1_collector_round_token','next')
        with self.assertRaises(ChatError):self.call('upload_commit',d,'wrong-round')
        with Database() as db:self.assertFalse(db.get_participant(self.uid).receipt_file_id)
    def test_receipt_caption_has_only_selected_role(self):
        from party_android_receipts import receipt_amount_caption
        dealer=receipt_amount_caption(dict(role='donat',tickets=4,diamonds=0,price=480))
        self.assertIn('Билеты: 4',dealer)
        self.assertNotIn('Алмазы',dealer)
        sponsor=receipt_amount_caption(dict(role='ruby',tickets=0,diamonds=400,price=0))
        self.assertIn('Алмазы: 400',sponsor)
        self.assertNotIn('Билеты',sponsor)
        self.assertNotIn('₽',sponsor)

    def test_installed_aiogram_bot_context_contract(self):
        import asyncio
        from aiogram import Bot
        async def exercise():
            # Real installed aiogram, no Telegram network requests.
            async with Bot(token='123456:TEST_TOKEN').context() as bot:
                self.assertIsInstance(bot,Bot)
        asyncio.run(exercise())

    def test_receipt_http_route_commits_before_success_and_reports_failure_stage(self):
        import asyncio, io
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from PIL import Image
        from party_android_payment import install_routes

        staging_deleted=[]
        cleanup_started=asyncio.Event()
        cleanup_release=asyncio.Event()
        class FakeBot:
            @asynccontextmanager
            async def context(self): yield self
            async def send_document(self,chat_id,document,**kwargs):
                return SimpleNamespace(document=SimpleNamespace(file_id='http-proof'),message_id=100)
            async def send_photo(self,chat_id,photo,**kwargs):
                return SimpleNamespace(photo=[SimpleNamespace(file_id='http-proof')],message_id=100)
            async def delete_message(self,chat_id,message_id):
                cleanup_started.set()
                await cleanup_release.wait()
                staging_deleted.append((chat_id,message_id));return True
            async def send_message(self,*args,**kwargs): return True

        d=self.begin(2)
        buf=io.BytesIO()
        Image.new('RGB',(32,32)).save(buf,format='PNG')
        raw=buf.getvalue()

        async def exercise():
            with patch('party_android_payment.Payments',return_value=self.service), patch('party_android_auth.enabled',return_value=True), patch('aiogram.Bot',return_value=FakeBot()), patch('party_android_payment.notify_admins',new=AsyncMock(return_value=1)):
                app=web.Application()
                install_routes(app)
                query={k:str(d[k]) for k in ('slot','profile','round','draft')}
                url='/api/party/android/payment/upload'
                headers={'Authorization':'Bearer test','Content-Type':'application/octet-stream'}
                async with TestClient(TestServer(app)) as client:
                    with patch.object(FakeBot,'send_photo',new=AsyncMock(side_effect=RuntimeError('test network error'))):
                        failed=await client.post(url,params=query,data=raw,headers=headers)
                        self.assertEqual(failed.status,502)
                        problem=await failed.json()
                        self.assertEqual(problem['phase'],'telegram_storage')
                        self.assertEqual(len(problem['trace']),12)
                        self.assertTrue(all(ch in '0123456789abcdef' for ch in problem['trace']))
                    self.assertEqual(self.call('state',d)['state'],'draft')
                    try:
                        ok=await asyncio.wait_for(client.post(url,params=query,data=raw,headers=headers),3)
                        self.assertEqual(ok.status,201)
                        self.assertEqual((await ok.json())['status'],'pending')
                        self.assertEqual(self.call('state',d)['state'],'review')
                        await asyncio.wait_for(cleanup_started.wait(),3)
                        self.assertEqual(staging_deleted,[])
                        duplicate=await asyncio.wait_for(client.post(url,params=query,data=raw,headers=headers),3)
                        self.assertEqual(duplicate.status,409)
                        self.assertEqual((await duplicate.json())['phase'],'draft_check')
                    finally:
                        cleanup_release.set()
                self.assertEqual(staging_deleted,[(self.uid,100)])
        asyncio.run(exercise())

    def test_media_validation(self):
        from party_android_payment import validate_media
        from PIL import Image
        import io
        buf=io.BytesIO(); Image.new('RGB',(32,32)).save(buf,format='PNG')
        self.assertEqual(validate_media(buf.getvalue()),'image/png')
        for data in (b'<html>',b'\x89PNG\r\n\x1a\n',b'%PDF-1.7'):
            with self.assertRaises(Exception):validate_media(data)


class ReceiptUploadBodyTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_over_default_aiohttp_limit(self):
        from party_android_payment import read_upload_body
        class Stream:
            async def iter_chunked(self, size):
                for _ in range(32):
                    yield b'x'*65536
        raw=await read_upload_body(Stream(),2*1024*1024)
        self.assertEqual(len(raw),2*1024*1024)
        with self.assertRaises(ChatError):
            await read_upload_body(Stream(),1024)
    async def test_truncated_body(self):
        from party_android_payment import read_upload_body
        class Stream:
            async def iter_chunked(self, size):
                yield b'abc'
        with self.assertRaises(ChatError):
            await read_upload_body(Stream(),4)
