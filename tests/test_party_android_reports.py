import io
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, UserRatingStats, PlusPoint, CollectionEntryArchive
from database import Database
from party_android_chat import ChatError
from party_android_reports import Reports
from party_android_receipts import Receipts
import game_contributions as money


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.factory=sessionmaker(bind=self.engine)
        for module in ('database','game_contributions'):
            p=patch(module+'.SessionLocal',self.factory); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.uid=7; self.role='user'
        actor=lambda c,t:(self.uid,self.role,'Tester')
        self.service=Reports(self.engine,actor); self.receipts=Receipts(self.engine,actor)
        with self.factory.begin() as db:
            db.add_all([UserRatingStats(user_id=7,name='Mine',times_donat=2,times_guest=1,tickets_total=9),UserRatingStats(user_id=8,name='Other',times_donat=1,times_ruby=1,tickets_total=20,ruby_total=100)])
            db.add(PlusPoint(chat_id=1,giver_id=0,receiver_id=7,amount=-3000,reason='redeem_guest',created_at=datetime.now()-timedelta(days=1)))
            db.flush(); debit=db.query(PlusPoint).one()
            db.add(PlusPoint(chat_id=1,giver_id=0,receiver_id=7,amount=3000,reason='e_refund:'+str(debit.id),created_at=datetime.now()))
            db.add(PlusPoint(chat_id=1,giver_id=0,receiver_id=8,amount=-5000,reason='redeem_guest2',created_at=datetime.now()-timedelta(days=1)))
            db.add(CollectionEntryArchive(id=1,collection_id=0,user_id=7,role='donat',receipt_status='approved',outcome='removed',receipt_file_id='private-proof'))
    def call(self,action,**data): return self.service.call('token',action,data)
    def denied(self,action,status=403,**data):
        with self.assertRaises(ChatError) as e: self.call(action,**data)
        self.assertEqual(e.exception.status,status)
    def test_rating_uses_existing_sort_and_no_telegram_ids(self):
        r=self.call('rating'); self.assertEqual(r['rows'][0]['name'],'Mine'); self.assertEqual(r['mine']['rank'],1)
        self.assertNotIn('uid',r['rows'][0]); self.assertEqual(self.call('rating',category='donat')['mine']['rank'],2)
        self.denied('rating',400,category='invalid')
    def test_guest_reports_require_superadmin(self):
        for role in ('user','admin'):
            self.role=role; self.denied('guest_usage'); self.denied('guest_history',uid=7)
    def test_usage_filters_refunds_and_history(self):
        self.role='superadmin'
        r=self.call('guest_usage'); self.assertEqual(r['totals'],{'e':1,'pass':0,'returned':1})
        from config import config
        self.assertEqual(r['timezone'],config.BOT_TIMEZONE)
        self.assertEqual(self.call('guest_usage',slot=2)['rows'][0]['uid'],8)
        r=self.call('guest_history',uid=7); self.assertTrue(r['rows'][0]['returned']); self.assertTrue(r['rows'][0]['at'].endswith('Z'))
        self.assertEqual(self.call('guest_usage',query='8')['total'],1)
        self.denied('guest_usage',400,days=8); self.denied('guest_usage',400,offset=True)
    @patch('config.config.ADMIN_IDS',[7])
    def test_archive_media_permission_and_missing(self):
        with self.assertRaises(ChatError) as e: self.receipts.call('token','archive_media',{'id':1})
        self.assertEqual(e.exception.status,403)
        self.role='admin'; self.assertEqual(self.receipts.call('token','archive_media',{'id':1}),'private-proof')
        with self.assertRaises(ChatError) as e: self.receipts.call('token','archive_media',{'id':2})
        self.assertEqual(e.exception.status,404)
    def test_bank_reports_real_pdf_and_zip(self):
        from zoneinfo import ZoneInfo
        from pypdf import PdfReader
        money.Base.metadata.create_all(self.engine)
        now=int(datetime.now().timestamp()); stamp=datetime.fromtimestamp(now,ZoneInfo('Europe/Moscow')).date().isoformat()
        with self.factory.begin() as db:
            db.add(money.Collection(id=1,name='SCM Test',package='Package',seller='Seller',recipient='Recipient',currency='RUB',target_minor=1000,terms='Terms',terms_hash='hash',created_by=7,created_at=now))
        with patch.object(money,'director',lambda uid: uid==7):
            self.denied('bank_collection',collection_id=1); self.denied('bank_list')
            self.role='superadmin'
            self.assertEqual(self.call('bank_list')['rows'][0]['id'],1)
            self.assertEqual(self.call('bank_list',before=1)['rows'],[])
            raw,mime,name=self.call('bank_collection',collection_id=1)
            self.assertEqual(mime,'application/pdf'); self.assertTrue(PdfReader(io.BytesIO(raw)).pages)
            raw,mime,name=self.call('bank_period',**{'from':stamp,'to':stamp}); self.assertEqual(mime,'application/zip')
            with zipfile.ZipFile(io.BytesIO(raw)) as z: self.assertEqual(z.namelist(),[f'{stamp}-SCM-1.pdf'])
            self.denied('bank_period',400,**{'from':'2000-01-01','to':stamp})
            self.uid=8; self.denied('bank_collection',collection_id=1)

    def test_round_reports_snapshot_and_topups(self):
        import json
        from models import Backup
        from pypdf import PdfReader
        now=datetime.now(); day=now.date().isoformat()
        primary=[dict(user_id=7,game_nickname='Дилер <тест>',role='donat',tickets=3,total_price=300,receipt_status='approved',receipt_file_id='SECRET-FILE'),dict(user_id=99,role='pending',game_nickname='Неучастник')]
        second={'format':'scm_collection_2_v1','slot_number':2,'entries':[dict(user_id=8,game_nickname='Спонсор',role='ruby',ruby_amount=100)],'topups':[dict(user_id=8,request_key='extra',role='ruby',quantity=10,status='approved',receipt_file_id='SECRET-TOPUP')]}
        with self.factory.begin() as db:
            db.add_all([Backup(id=1,label='Первый',data_json=json.dumps(primary),created_at=now),Backup(id=2,label='Второй',data_json=json.dumps(second),created_at=now),Backup(id=3,label='Неверный',data_json='{}',created_at=now)])
        for role in ('user','admin'):
            self.role=role
            for action in ('round_snapshots','round_snapshot_pdf','round_archive_pdf'): self.denied(action,slot=1,backup_id=1,**{'from':day,'to':day})
        self.role='superadmin'
        self.assertEqual([r['id'] for r in self.call('round_snapshots',slot=1,**{'from':day,'to':day})['rows']],[1])
        self.assertEqual([r['id'] for r in self.call('round_snapshots',slot=2,**{'from':day,'to':day})['rows']],[2])
        self.denied('round_snapshot_pdf',404,slot=2,backup_id=1)
        self.denied('round_snapshot_pdf',404,slot=1,backup_id=3)
        self.denied('round_snapshots',400,slot=True,**{'from':day,'to':day})
        raw,mime,name=self.call('round_snapshot_pdf',slot=1,backup_id=1)
        self.assertEqual(mime,'application/pdf'); self.assertEqual(name,'SCM-slot-1-snapshot-1.pdf')
        t=' '.join(p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages)
        self.assertIn('Дилер <тест>',t); self.assertNotIn('SECRET-FILE',t); self.assertNotIn('Неучастник',t)
        raw,_,_=self.call('round_snapshot_pdf',slot=2,backup_id=2)
        t=' '.join(p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages)
        self.assertIn('Спонсор',t); self.assertIn('extra',t); self.assertNotIn('SECRET-TOPUP',t)

    def test_round_archive_filters_and_limits(self):
        from pypdf import PdfReader
        now=datetime.now(); day=now.date().isoformat()
        with self.factory.begin() as db:
            db.add_all([CollectionEntryArchive(id=2,collection_id=4,user_id=8,role='ruby',game_nickname='ВторойСбор',receipt_status='approved',outcome='finished',archived_at=now),CollectionEntryArchive(id=3,collection_id=0,user_id=9,role='donat',game_nickname='СтараяЗапись',receipt_status='approved',outcome='removed',archived_at=now-timedelta(days=2))])
        self.role='superadmin'
        def report(slot):
            raw,_,_=self.call('round_archive_pdf',slot=slot,**{'from':day,'to':day})
            return ' '.join(p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages)
        t=report(1); self.assertIn('removed',t); self.assertNotIn('ВторойСбор',t); self.assertNotIn('СтараяЗапись',t)
        t=report(2); self.assertIn('ВторойСбор',t); self.assertNotIn('removed',t)
        self.denied('round_archive_pdf',400,slot=1,**{'from':'2000-01-01','to':day})
        with patch('party_android_round_reports.MAX_ROWS',0): self.denied('round_archive_pdf',413,slot=1,**{'from':day,'to':day})
