import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, UserRatingStats
from database import Database
from party_android_chat import ChatError
from party_android_reports import Reports

class RatingAvatarTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.engine=create_engine('sqlite:///'+temp.name+'/test.db');self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        factory=sessionmaker(bind=self.engine)
        p=patch('database.SessionLocal',factory);p.start();self.addCleanup(p.stop)
        with factory.begin() as s:
            s.add_all([UserRatingStats(user_id=101,name='Ranked',times_donat=3,times_ruby=0,times_guest=0),
                       UserRatingStats(user_id=102,name='Not ranked',times_donat=0,times_ruby=0,times_guest=0)])
            table=Base.metadata.tables['party_chat_profiles']
            s.execute(table.insert(),[{'uid':101,'avatar':'AQID','avatar_version':'a'*32},
                                      {'uid':102,'avatar':'BAUG','avatar_version':'b'*32}])
        self.s=Reports(self.engine,lambda conn,token:(7,'user','Viewer'))
    def call(self,action,**kw):return self.s.call('test',action,kw)
    def test_ranked_avatar_without_exposing_telegram_id(self):
        row=self.call('rating_page',category='all',limit=30)['rows'][0]
        self.assertEqual(row['avatar_version'],'a'*32)
        self.assertNotIn('uid',row);self.assertNotIn('user_id',row)
        self.assertEqual(self.call('rating_avatar',avatar_version='a'*32)['avatar'],'AQID')
    def test_unranked_missing_and_invalid_are_rejected(self):
        for version,status in [('b'*32,404),('c'*32,404),('bad',400)]:
            with self.subTest(version=version),self.assertRaises(ChatError) as err:
                self.call('rating_avatar',avatar_version=version)
            self.assertEqual(err.exception.status,status)
    def test_removed_avatar_is_no_longer_available(self):
        table=Base.metadata.tables['party_chat_profiles']
        with self.engine.begin() as conn:
            conn.execute(table.update().where(table.c.uid==101).values(avatar=None,avatar_version=None))
        self.assertEqual(self.call('rating_page',category='all',limit=30)['rows'][0]['avatar_version'],'')
        with self.assertRaises(ChatError) as err:
            self.call('rating_avatar',avatar_version='a'*32)
        self.assertEqual(err.exception.status,404)
    def test_authentication_is_required_for_avatar(self):
        def unauthenticated(conn, token):
            raise ChatError('unauthorized',401)
        self.s=Reports(self.engine,unauthenticated)
        with self.assertRaises(ChatError) as err:
            self.call('rating_avatar',avatar_version='a'*32)
        self.assertEqual(err.exception.status,401)
    def test_real_normalized_jpeg_roundtrips(self):
        import base64,io
        from PIL import Image
        from party_android_profiles import normalize_avatar
        image=Image.new('RGB',(16,16),(20,110,60));raw=io.BytesIO();image.save(raw,format='PNG')
        encoded,version=normalize_avatar(base64.b64encode(raw.getvalue()).decode('ascii'))
        table=Base.metadata.tables['party_chat_profiles']
        with self.engine.begin() as conn:
            conn.execute(table.update().where(table.c.uid==101).values(avatar=encoded,avatar_version=version))
        row=self.call('rating_page',category='all',limit=30)['rows'][0]
        self.assertEqual(row['avatar_version'],version)
        returned=self.call('rating_avatar',avatar_version=version)['avatar']
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(returned))).format,'JPEG')

class RatingAvatarHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_rating_page_and_avatar_routes(self):
        import os
        from aiohttp import web
        from aiohttp.test_utils import TestClient,TestServer
        from party_android_reports import install_routes
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        engine=create_engine('sqlite:///'+temp.name+'/test.db');self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine);factory=sessionmaker(bind=engine)
        def actor(conn,token):
            if token!='test-token':raise ChatError('unauthorized',401)
            return 7,'user','Viewer'
        def init(service,unused):service.engine,service.actor=engine,actor
        with patch('database.SessionLocal',factory),patch.object(Reports,'__init__',init),patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}):
            with factory.begin() as s:
                s.add(UserRatingStats(user_id=101,name='Ranked',times_donat=3,times_ruby=0,times_guest=0))
                s.execute(Base.metadata.tables['party_chat_profiles'].insert().values(uid=101,avatar='AQID',avatar_version='a'*32))
            app=web.Application();install_routes(app)
            async with TestClient(TestServer(app)) as client:
                base='/api/party/android/reports/';headers={'Authorization':'Bearer test-token'}
                page=await client.post(base+'rating_page',json={'category':'all','limit':30},headers=headers)
                self.assertEqual(page.status,200);row=(await page.json())['rows'][0]
                self.assertEqual(row['avatar_version'],'a'*32);self.assertNotIn('uid',row)
                image=await client.post(base+'rating_avatar',json={'avatar_version':row['avatar_version']},headers=headers)
                self.assertEqual(image.status,200);self.assertEqual((await image.json())['avatar'],'AQID')
                denied=await client.post(base+'rating_avatar',json={'avatar_version':row['avatar_version']})
                self.assertEqual(denied.status,401)
