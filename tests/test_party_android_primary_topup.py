import tempfile, time, unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, ParticipantRole, CollectionEntryArchive, Statistic
from database import Database
from party_android_payment import Payments
from party_android_receipts import Receipts
from party_android_chat import ChatError

class PrimaryTopupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db'); self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        for module in ('database','receipt_discipline'):
            p=patch(module+'.SessionLocal',sessionmaker(bind=self.engine)); p.start(); self.addCleanup(p.stop)
        Database._settings_cache.clear(); self.addCleanup(Database._settings_cache.clear)
        self.uid=1234567; self.staff_role='admin'
        self.pay=Payments(self.engine,lambda c,t:(self.uid,'user','Player'))
        self.staff=Receipts(self.engine,lambda c,t:(55,self.staff_role,'Staff'))
        with Database() as db:
            for k,v in {'collection_open':'1','collection_test_mode':'0','collection_1_collector_round_token':'day1','max_donat':'4','max_ruby':'4','max_guest':'2','max_tickets':'20','min_tickets_override':'2','min_ruby_override':'200','price_per_ticket':'110','payment_method':'card','payment_details_card':'test details','dynamic_admin_ids':'55'}.items(): db.set_setting(k,v)
            db.add_participant(dict(user_id=self.uid,name='Player',game_nickname='Nick',game_tag='TAG',role=ParticipantRole.PENDING))
    def call(self,a,d,file=None): return self.pay.call('test',a,d,file)
    def args(self,**kw): return dict(dict(slot=1,round='day1',profile=self.uid,role='donat',amount=1,topup=True),**kw)
    def initial(self,role='donat'):
        with Database() as db:
            db.set_pending_payment(self.uid,ParticipantRole(role),2 if role=='donat' else 0,200 if role=='ruby' else 0,220 if role=='donat' else 0,'original-proof')
            p,reason=db.approve_payment(self.uid); self.assertIsNotNone(p,reason)
    def begin(self,**kw):
        a=self.args(**kw); q=self.call('quote',a); self.assertNotIn('details',q)
        return self.call('begin',dict(a,price=q['price'],consent=True))
    def review_args(self):
        rows=self.staff.call('test','pending',{'slot':1}); self.assertEqual(len(rows['receipts']),1)
        return dict(rows['receipts'][0],round=rows['round'],confirm=True,approve=True)
    def review(self,a): return self.staff.call('test','review',a)
    def archive(self,db): return db.db.query(CollectionEntryArchive).filter_by(collection_id=0,user_id=self.uid).order_by(CollectionEntryArchive.id).all()
    def test_dealer_delta_and_archive(self):
        self.initial(); d=self.begin(); self.assertEqual(d['price'],110); self.assertTrue(d['topup']); self.assertEqual(d['details'],'test details')
        self.call('upload_commit',d,'extra-proof')
        with Database() as db:
            p=db.get_participant(self.uid); self.assertEqual((p.tickets,p.total_price),(2,220)); self.assertEqual(self.archive(db)[0].receipt_file_id,'original-proof')
        a=self.review_args(); self.assertEqual(self.review(a)['status'],'approved')
        with self.assertRaises(ChatError): self.review(a)
        with Database() as db:
            p=db.get_participant(self.uid); self.assertEqual((p.tickets,p.total_price),(3,330)); rows=self.archive(db)
            self.assertEqual([(r.receipt_file_id,r.tickets,r.total_price,r.outcome) for r in rows],[('original-proof',2,220,'primary_receipt_approved'),('extra-proof',1,110,'primary_topup_approved')])
            self.assertEqual(db.db.query(Statistic).filter_by(key='total_revenue').one().value,330)
        for row in self.staff.call('test','archive',{})['receipts']:
            self.assertIn(self.staff.call('test','archive_media',{'id':row['id']}),('original-proof','extra-proof'))
    def test_sponsor_reject_retry_no_money(self):
        self.initial('ruby'); d=self.begin(role='ruby',amount=50); self.assertEqual((d['price'],d['details']),(0,'')); self.call('upload_commit',d,'bad-diamond')
        a=self.review_args(); self.review(dict(a,approve=False))
        with Database() as db: self.assertEqual(db.get_participant(self.uid).ruby_amount,200)
        d=self.begin(role='ruby',amount=50); self.call('upload_commit',d,'good-diamond'); r=self.review(self.review_args()); self.assertIsNone(r['approval_id'])
        with Database() as db:
            self.assertEqual(db.get_participant(self.uid).ruby_amount,250)
            self.assertEqual([(r.receipt_file_id,r.receipt_status) for r in self.archive(db)],[('original-proof','approved'),('bad-diamond','rejected'),('good-diamond','approved')])
    def test_invalid_role_limit_timer_consent(self):
        with self.assertRaises(ChatError): self.begin()
        self.initial()
        for kw in ({'role':'ruby'},{'amount':19},{'round':'old'},{'profile':self.uid+1},{'topup':False}):
            with self.assertRaises(ChatError): self.begin(**kw)
        with self.assertRaises(ChatError): self.call('begin',dict(self.args(),price=110,consent=False))
        d=self.begin(); self.assertNotIn('details',self.call('draft',self.args()))
        with self.assertRaises(ChatError): self.begin()
        with Database() as db: db.set_setting('primary_payment_started:'+str(self.uid),str(time.time()-301))
        with self.assertRaises(ChatError): self.call('upload_commit',d,'late')
    def test_legacy_proof_preserved_and_shared_telegram_approval(self):
        self.initial()
        with Database() as db:
            db.db.query(CollectionEntryArchive).delete(); db.db.commit()
        d=self.begin(); self.call('upload_commit',d,'extra-proof')
        with Database() as db:
            self.assertEqual(self.archive(db)[0].outcome,'primary_prior_proof'); self.assertEqual(self.archive(db)[0].receipt_file_id,'original-proof')
            p,reason=db.approve_payment(self.uid); self.assertIsNotNone(p,reason); self.assertEqual(p.tickets,3)
        self.assertEqual(self.staff.call('test','pending',{'slot':1})['receipts'],[])
    def test_stale_round_and_revoked_admin(self):
        self.initial(); d=self.begin(); self.call('upload_check',d)
        with Database() as db: db.set_setting('collection_1_collector_round_token','changed')
        with self.assertRaises(ChatError): self.call('upload_commit',d,'late')
        with Database() as db:
            db.set_setting('collection_1_collector_round_token','day1'); db.set_setting('primary_payment_started:'+str(self.uid),str(time.time()-301))
        d=self.begin(); self.call('upload_commit',d,'proof'); a=self.review_args()
        with Database() as db: db.set_setting('dynamic_admin_ids','')
        with self.assertRaises(ChatError): self.review(a)
        with Database() as db: self.assertEqual(db.get_participant(self.uid).tickets,2)
