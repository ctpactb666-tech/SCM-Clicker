import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from party_android_chat import Chat, ChatError, ROOM, DEVICE, PUSH_LOG
from party_android_store import PENDING, AuthStore
from party_android_push import claim, finish, payload, configured


class PushTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.engine=create_engine('sqlite:///'+t.name+'/test'); self.addCleanup(self.engine.dispose)
        ROOM.metadata.create_all(self.engine); PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.tokens={i:chr(65+i)*43 for i in (1,2,3,4)}
        def actor(conn,token):
            uid=next(i for i,v in self.tokens.items() if v==token)
            return uid,'superadmin' if uid==1 else 'user',f'User {uid}'
        self.chat=Chat(self.engine,actor,lambda:self.now)
        self.installation='a'*32
        self.push_token='abc:abcdef_123456789'
        self.call(3,'device_register',installation=self.installation,push_token=self.push_token,version_code=38)
        self.now+=1
    def call(self,uid,action,**data): return self.chat.call(self.tokens[uid],action,data)
    def actor(self,conn,hash): return 3,'user','Player'
    def claim(self): return claim(self.engine,self.installation,self.now,self.actor)
    def test_dedup_payload_retry(self):
        self.call(4,'send',room='scm',body='private text')
        job=self.claim(); self.assertEqual(job['attempts'],1); self.assertIsNone(self.claim())
        p=payload(job,self.now); self.assertNotIn('private text',str(p)); self.assertNotIn('room',p['message']['data']); self.assertEqual(p['message']['android']['ttl'],'300s')
        finish(self.engine,job,'retry',self.now); self.now+=121
        job=self.claim(); self.assertEqual(job['attempts'],2)
        finish(self.engine,job,'sent',self.now); self.now+=1000; self.assertIsNone(self.claim())
    def test_prefs_and_private_room(self):
        room=self.call(1,'create',kind='private',title='secret',members=[4])['room']
        self.call(4,'send',room=room,body='secret'); self.assertIsNone(self.claim())
        self.call(3,'notification_settings_set',chat=False)
        self.call(4,'send',room='scm',body='hello'); self.assertIsNone(self.claim())
    def test_unregistered_does_not_delete_rotated_token(self):
        self.call(4,'send',room='scm',body='hello'); job=self.claim()
        self.call(3,'device_register',installation=self.installation,push_token='def:abcdef_123456789',version_code=38)
        finish(self.engine,job,'unregistered',self.now)
        with self.engine.connect() as c: self.assertEqual(c.execute(select(DEVICE.c.push_token)).scalar_one(),'def:abcdef_123456789')
        self.now+=1; self.call(4,'send',room='scm',body='next'); job=self.claim()
        finish(self.engine,job,'unregistered',self.now)
        with self.engine.connect() as c: self.assertIsNone(c.execute(select(DEVICE.c.push_token)).first())
    def test_revocation_cleanup(self):
        def deny(c,h): raise ChatError('access_denied',403)
        self.assertIsNone(claim(self.engine,self.installation,self.now,deny))
        with self.engine.connect() as c: self.assertIsNone(c.execute(select(DEVICE)).first())
    def test_real_session_block(self):
        from models import Base, NicknameRegistry, BotUserBlock
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as s:
            s.add(NicknameRegistry(user_id=1001,game_nickname='Real',game_tag='test')); s.commit()
        auth=AuthStore(self.engine); c,p,_=auth.begin(); auth.claim(c,1001); auth.approve(c,1001); _,token,_=auth.exchange(c,p)
        Chat(self.engine).call(token,'device_register',dict(installation='b'*32,push_token='real:abcdef_123456789',version_code=38))
        with Session(self.engine) as s: s.add(BotUserBlock(user_id=1001,admin_id=1)); s.commit()
        self.assertIsNone(claim(self.engine,'b'*32))
        with self.engine.connect() as c: self.assertIsNone(c.execute(select(DEVICE).where(DEVICE.c.installation=='b'*32)).first())
    def test_hms_registration_and_provider_filter(self):
        with patch.dict(os.environ,{'SCM_PARTY_HMS_ENABLED':'1','SCM_PARTY_HMS_APP_ID':'120306847','SCM_PARTY_HMS_CLIENT_SECRET':'test-only'}):
            result=self.call(3,'device_register',installation=self.installation,push_token=self.push_token,version_code=38,push_provider='hms')
            self.assertEqual(result['push_delivery'],'hms_configured')
        self.now+=1
        self.call(4,'send',room='scm',body='private text')
        self.assertIsNone(claim(self.engine,self.installation,self.now,self.actor,enabled_providers={'fcm'}))
        job=claim(self.engine,self.installation,self.now,self.actor,enabled_providers={'hms'})
        self.assertEqual(job['token'],'hms:'+self.push_token)
        self.assertIsNone(self.claim())

    def test_disabled_provider_still_revokes_session(self):
        def deny(c,h): raise ChatError('access_denied',403)
        self.assertIsNone(claim(self.engine,self.installation,self.now,deny,enabled_providers=set()))
        with self.engine.connect() as c: self.assertIsNone(c.execute(select(DEVICE)).first())

    def test_invalid_provider(self):
        with self.assertRaises(ChatError):
            self.call(3,'device_register',installation=self.installation,push_token=self.push_token,version_code=38,push_provider='unknown')

    def test_config_disabled(self):
        with patch.dict(os.environ,{'SCM_PARTY_FCM_ENABLED':'0','SCM_PARTY_HMS_ENABLED':'0'}): self.assertFalse(configured())


