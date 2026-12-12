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
