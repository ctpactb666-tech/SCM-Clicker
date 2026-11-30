import json,tempfile,unittest
from datetime import datetime,timedelta
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base,ParticipantRole,CollectionTopup
from database import Database
from party_android_payment import Payments
from party_android_receipts import Receipts
from party_android_chat import ChatError

class TopupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/test.db');self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        for mod in ('database','receipt_discipline'):
            p=patch(mod+'.SessionLocal',sessionmaker(bind=self.engine));p.start();self.addCleanup(p.stop)
        Database._settings_cache.clear();self.addCleanup(Database._settings_cache.clear)
        self.uid=1234567;self.admin=55;self.role='admin'
        self.p=Payments(self.engine,lambda c,t:(self.uid,'user','Player'))
        self.r=Receipts(self.engine,lambda c,t:(self.admin,self.role,'Staff'))
        with Database() as db:
            db.set_setting('dynamic_admin_ids','55')
            db.configure_collection_slot(2,status='open',mode='auto',settings_json=json.dumps({'collector_round_token':'night1','max_donat':4,'max_ruby':4,'max_guest':2,'max_tickets':20,'min_tickets':1,'min_ruby':200,'ticket_price':110,'ruby_price':1,'payment_details':'test details'}))
            db.add_participant(dict(user_id=self.uid,name='Member',game_nickname='Nick',game_tag='TAG',role=ParticipantRole.PENDING))
            db.register_collection_two(self.uid,'donat',2,require_identity=True)
            db.submit_collection_receipt(2,self.uid,'original-proof',require_identity=True)
            db.review_collection_receipt(2,self.uid,True)
    def args(self,**kw): return dict(dict(slot=2,round='night1',profile=self.uid,quantity=3),**kw)
    def call(self,act,data,file_id=None):return self.p.call('test',act,data,file_id)
    def begin(self,**kw):
        data=self.args(**kw);q=self.call('topup_quote',data)
        self.assertNotIn('details',q)
        return self.call('topup_begin',dict(data,consent=True,price=q['price'],role=q['role'],request_key='unique_request_123456'))
    def staff(self,act,data):return self.r.call('test',act,data)
    def denied(self,status,fn,*args):
        with self.assertRaises(ChatError) as e:fn(*args)
        self.assertEqual(e.exception.status,status,str(e.exception))
    def review_args(self):
        data=self.staff('topup_pending',dict(slot=2))['receipts'][0]
        return dict(data,confirm=True,approve=True)
    def test_lifecycle_and_original(self):
        d=self.begin(); self.assertEqual(d['price'],330);self.assertEqual(d['details'],'test details')
        self.assertEqual(self.begin()['topup_id'],d['topup_id'])
        self.call('topup_upload_check',d);self.call('topup_upload_commit',d,'topup-proof')
        with Database() as db:
            e=db.get_collection_entry(2,self.uid);self.assertEqual(e.tickets,2);self.assertEqual(e.receipt_file_id,'original-proof')
        r=self.review_args(); self.assertEqual(self.staff('topup_media',r),'topup-proof')
        self.assertEqual(self.staff('topup_review',r)['status'],'approved');self.denied(409,self.staff,'topup_review',r)
        with Database() as db:
            e=db.get_collection_entry(2,self.uid);self.assertEqual(e.tickets,5);self.assertEqual(e.total_price,550);self.assertEqual(e.receipt_file_id,'original-proof')
    def test_quote_guards_and_expiry(self):
        self.denied(409,self.call,'topup_quote',self.args(quantity=21))
        self.denied(400,self.call,'topup_quote',self.args(profile=self.uid+1))
        data=dict(self.args(),role='donat',price=1,consent=True,request_key='unique_request_123456')
        self.denied(409,self.call,'topup_begin',data)
        self.denied(400,self.call,'topup_begin',dict(data,price=330,consent=False))
        d=self.begin()
        self.denied(409,self.call,'topup_begin',dict(data,price=330,request_key='different_request_123'))
        with Database() as db:
            db.db.get(CollectionTopup,d['topup_id']).created_at=datetime.now()-timedelta(minutes=6);db.db.commit()
        self.denied(409,self.call,'topup_upload_commit',d,'late')
    def test_reject_replace_and_revoked(self):
        d=self.begin();self.call('topup_upload_commit',d,'proof-a');r=self.review_args()
        self.denied(409,self.staff,'topup_review',dict(r,round='old'))
        self.staff('topup_review',dict(r,approve=False))
        replacement=self.call('topup_mine',self.args())['rows'][0];self.call('topup_upload_commit',replacement,'proof-b')
        self.denied(409,self.staff,'topup_review',r)
        new=self.review_args(); self.role='user';self.denied(403,self.staff,'topup_review',new);self.role='admin'
        with Database() as db:db.set_setting('dynamic_admin_ids','')
        self.denied(403,self.staff,'topup_review',new)
    def test_sponsor_zero(self):
        with Database() as db:
            e=db.get_collection_entry(2,self.uid);e.role='ruby';e.ruby_amount=200;e.tickets=e.total_price=0;db.db.commit()
        d=self.begin(quantity=15);self.assertEqual(d['price'],0);self.assertEqual(d['details'],'');self.call('topup_upload_commit',d,'diamonds')
        r=self.staff('topup_review',self.review_args());self.assertIsNone(r['approval_id'])
        with Database() as db:self.assertEqual(db.get_collection_entry(2,self.uid).ruby_amount,215)
    def test_stale_round_after_upload(self):
        d=self.begin();self.call('topup_upload_check',d)
        with Database() as db:
            slot=db.get_collection_slot(2);raw=json.loads(slot.settings_json);raw['collector_round_token']='new';slot.settings_json=json.dumps(raw);db.db.commit()
        self.denied(409,self.call,'topup_upload_commit',d,'late')
    def test_existing_draft_consent_and_foreign_id(self):
        d=self.begin();args=dict(self.args(),topup_id=d['topup_id'])
        self.assertNotIn('details',self.call('topup_draft',args))
        self.assertEqual(self.call('topup_draft',dict(args,consent=True))['details'],'test details')
        self.denied(404,self.call,'topup_draft',dict(args,topup_id=d['topup_id']+100))
