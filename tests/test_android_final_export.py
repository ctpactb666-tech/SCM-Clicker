import io
import json
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from openpyxl import load_workbook
from models import Base, Participant, ParticipantRole, CollectionEntry
from database import Database
from party_android_chat import ChatError
from party_android_reports import Reports

class FinalExportTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.engine=create_engine('sqlite:///'+temp.name+'/test.db');self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        p=patch('database.SessionLocal',sessionmaker(bind=self.engine));p.start();self.addCleanup(p.stop)
        Database._settings_cache.clear();self.addCleanup(Database._settings_cache.clear)
        self.role='admin';self.service=Reports(self.engine,lambda c,t:(55,self.role,'Staff'))
        with Database() as db:
            db.set_setting('collection_open','1');db.set_setting('collection_1_collector_round_token','day')
            db.configure_collection_slot(2,status='open',settings_json=json.dumps({'collector_round_token':'night'}))
            slot=db.get_collection_slot(2)
            db.db.add_all([Participant(user_id=1111111,name='=SUM(1,1)',game_nickname='Day',game_tag='A',role=ParticipantRole.DONAT,paid=True,tickets=5,total_price=600),
                           Participant(user_id=2222222,name='Pending',game_nickname='Pending',game_tag='B',role=ParticipantRole.PENDING,paid=False),
                           CollectionEntry(collection_id=slot.id,user_id=1111111,display_name='Night',game_nickname='Night',game_tag='N',role='ruby',ruby_amount=400,receipt_status='approved',approved_at=datetime.now()),
                           CollectionEntry(collection_id=slot.id,user_id=3333333,display_name='Pending',game_nickname='Pending',game_tag='P',role='donat',tickets=2,receipt_status='pending'),
                           CollectionEntry(collection_id=slot.id,user_id=4444444,display_name='Night Guest',game_nickname='Guest',game_tag='G',role='guest',is_guest=True,receipt_status='approved',approved_at=datetime.now())])
            db.db.commit()
    def call(self,**kw):return self.service.call('test','final_export',kw)
    def test_json_is_slot_scoped_and_contains_confirmed_participants(self):
        raw,mime,_=self.call(slot=1,round='day',format='json');doc=json.loads(raw)
        self.assertEqual(mime,'application/json');self.assertEqual([x['nickname'] for x in doc['participants']],['Day'])
        self.assertEqual(doc['summary']['total_revenue'],600)
        raw,_,_=self.call(slot=2,round='night',format='json');doc=json.loads(raw)
        self.assertEqual([x['nickname'] for x in doc['participants']],['Night','Guest'])
        self.assertEqual(doc['participants'][0]['diamonds'],400)
        self.assertEqual(doc['participants'][1]['name'],'Night Guest')
    def test_xlsx_names_are_literal_and_staff_only(self):
        raw,mime,_=self.call(slot=1,round='day',format='xlsx')
        self.assertIn('spreadsheetml',mime);sheet=load_workbook(io.BytesIO(raw)).active
        self.assertEqual(sheet['C2'].data_type,'s');self.assertEqual(sheet['C2'].value,"'=SUM(1,1)")
        self.role='user'
        with self.assertRaises(ChatError) as err:self.call(slot=1,round='day',format='json')
        self.assertEqual(err.exception.status,403)
    def test_stale_round_and_invalid_values_are_rejected(self):
        for args,status in [(dict(slot=1,round='old',format='json'),409),(dict(slot=3,round='day',format='json'),400),(dict(slot=1,round='day',format='csv'),400)]:
            with self.subTest(args=args),self.assertRaises(ChatError) as err:self.call(**args)
            self.assertEqual(err.exception.status,status)
    def test_closed_round_is_not_exported_as_current(self):
        with Database() as db:
            db.set_setting('collection_open','0')
            db.configure_collection_slot(2,status='closed')
        for slot,round_token in ((1,'day'),(2,'night')):
            with self.subTest(slot=slot),self.assertRaises(ChatError) as err:
                self.call(slot=slot,round=round_token,format='json')
            self.assertEqual(err.exception.status,409)

class FinalExportRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_binary_export_rechecks_staff_before_sending(self):
        import os
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from party_android_reports import install_routes
        role=['admin']
        def actor(conn,token):return (55,role[0],'Staff')
        def fake_call(service,token,action,data):
            self.assertEqual(action,'final_export')
            return b'{"ok":true}','application/json','roster.json'
        def init(service,engine):service.engine,service.actor=engine,actor
        app=web.Application()
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}),patch.object(Reports,'__init__',init),patch.object(Reports,'call',fake_call):
            install_routes(app)
            async with TestClient(TestServer(app)) as client:
                url='/api/party/android/reports/final_export';headers={'Authorization':'Bearer test-token'}
                allowed=await client.post(url,json={'slot':1},headers=headers)
                self.assertEqual(allowed.status,200);self.assertEqual(await allowed.read(),b'{"ok":true}')
                role[0]='user'
                denied=await client.post(url,json={'slot':1},headers=headers)
                self.assertEqual(denied.status,403)

class FinalExportEndToEndTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_json_and_xlsx_routes_are_staff_only(self):
        import os
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from party_android_reports import install_routes
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        engine=create_engine('sqlite:///'+temp.name+'/test.db');self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine);factory=sessionmaker(bind=engine)
        role=['admin']
        def actor(conn,token):
            if token!='test-token':raise ChatError('unauthorized',401)
            return 55,role[0],'Staff'
        def init(service,unused):service.engine,service.actor=engine,actor
        with patch('database.SessionLocal',factory),patch.object(Reports,'__init__',init),patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}):
            Database._settings_cache.clear();self.addCleanup(Database._settings_cache.clear)
            with Database() as db:
                db.set_setting('collection_open','1');db.set_setting('collection_1_collector_round_token','day')
                db.db.add(Participant(user_id=1111111,name='Player',game_nickname='Nick',game_tag='Tag',role=ParticipantRole.DONAT,paid=True,tickets=5,total_price=600));db.db.commit()
            app=web.Application();install_routes(app)
            async with TestClient(TestServer(app)) as client:
                url='/api/party/android/reports/final_export';headers={'Authorization':'Bearer test-token'}
                req={'slot':1,'round':'day','format':'json'}
                response=await client.post(url,json=req,headers=headers)
                self.assertEqual(response.status,200);self.assertEqual((await response.json())['participants'][0]['nickname'],'Nick')
                response=await client.post(url,json=dict(req,format='xlsx'),headers=headers)
                self.assertEqual(response.status,200);self.assertEqual(load_workbook(io.BytesIO(await response.read())).active['F2'].value,'Nick')
                stale=await client.post(url,json=dict(req,round='old'),headers=headers)
                self.assertEqual(stale.status,409)
                role[0]='user'
                denied=await client.post(url,json=req,headers=headers);self.assertEqual(denied.status,403)
