import os
import tempfile
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from party_android_chat import Chat, ChatError, ROOM, DEVICE, RELEASE
from party_android_store import PENDING, AuthStore, digest


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/db'); self.addCleanup(self.engine.dispose)
        ROOM.metadata.create_all(self.engine); PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.tokens={i:chr(65+i)*43 for i in range(1,5)}
        def actor(conn,token):
            uid=next((i for i,v in self.tokens.items() if v==token),None)
            if uid is None: raise ChatError('unauthorized',401)
            return uid,{1:'superadmin',2:'admin'}.get(uid,'user'),f'Player {uid}'
        self.chat=Chat(self.engine,actor,lambda:self.now)
        # Initialize shared chat rooms before taking realtime baselines.
        self.call(1,'rooms')
    def call(self,actor_id,action,**data): return self.chat.call(self.tokens[actor_id],action,data)
    def register(self,uid,installation='a'*32,push='abc:abcdef_123456789',version_code=38):
        return self.call(uid,'device_register',installation=installation,push_token=push,version_code=version_code)
    def test_retired_release_catalogue(self):
        self.assertEqual(self.call(3,'release_latest',version_code=1),
                         {'release':None,'update_available':False})
        for action in ('release_publish','release_stage','release_promote','release_activate'):
            with self.assertRaises(ChatError) as denied:
                self.call(1,action)
            self.assertEqual(denied.exception.status,404)

    def test_device_registration_refresh_and_unregister(self):
        self.assertEqual(self.register(3),{'ok':True,'push_delivery':'not_configured'})
        self.register(3,push='def:abcdef_123456789',version_code=39)
        with self.engine.connect() as conn:
            r=conn.execute(select(DEVICE)).mappings().one(); self.assertEqual(r['version_code'],39); self.assertEqual(r['session_hash'],digest(self.tokens[3])); self.assertEqual(r['push_hash'],digest('def:abcdef_123456789'))
        self.call(3,'device_unregister',installation='a'*32)
        self.call(3,'device_unregister',installation='a'*32)
        with self.engine.connect() as conn: self.assertEqual(conn.execute(select(DEVICE)).all(),[])
    def test_device_conflicts(self):
        self.register(3)
        with self.assertRaises(ChatError): self.register(4,push='xyz:abcdef_123456789')
        with self.assertRaises(ChatError): self.register(4,installation='b'*32)
        with self.assertRaises(ChatError): self.call(4,'device_unregister',installation='a'*32)
        with self.assertRaises(ChatError): self.register(3,installation='bad')
        with self.assertRaises(ChatError): self.register(3,push='short')
    def test_realtime_privacy_and_revision(self):
        old3=self.call(3,'realtime_state'); old4=self.call(4,'realtime_state')
        room=self.call(1,'create',kind='private',title='Private',members=[3])['room']
        self.call(1,'send',room=room,body='secret')
        self.assertNotEqual(old3,self.call(3,'realtime_state'))
        self.assertEqual(old4,self.call(4,'realtime_state'))
        old3=self.call(3,'realtime_state')
        self.call(1,'members',room=room,uid=3,add=False)
        self.assertNotEqual(old3,self.call(3,'realtime_state'))
        self.assertEqual(old4,self.call(4,'realtime_state'))
        self.assertEqual(set(old3),{'revision'})
    def test_realtime_updates_and_delete(self):
        first=self.call(3,'realtime_state')
        mid=self.call(4,'send',room='scm',body='hello')['id']
        second=self.call(3,'realtime_state'); self.assertNotEqual(first,second)
        self.call(4,'edit',room='scm',id=mid,body='changed'); third=self.call(3,'realtime_state'); self.assertNotEqual(second,third)
        self.call(4,'delete',room='scm',id=mid); self.assertNotEqual(third,self.call(3,'realtime_state'))
    def test_real_session_revocation(self):
        from models import Base, NicknameRegistry, BotUserBlock
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as s:
            s.add(NicknameRegistry(user_id=1001,game_nickname='Real',game_tag='test')); s.commit()
        auth=AuthStore(self.engine); c,p,_=auth.begin(); auth.claim(c,1001); auth.approve(c,1001); _,token,_=auth.exchange(c,p)
        service=Chat(self.engine)
        service.call(token,'device_register',dict(installation='c'*32,push_token='abc:abcdef_123456789',version_code=38))
        self.assertIn('revision',service.call(token,'realtime_state'))
        self.assertEqual(service.call(token,'release_latest',{'version_code':1}),
                         {'release':None,'update_available':False})
        for action in ('release_publish','release_stage','release_promote',
                       'release_activate','release_activation_status','release_history',
                       'release_upload_access','release_download_access','release_candidate_latest'):
            with self.assertRaises(ChatError) as denied:
                service.call(token,action,{})
            self.assertEqual(denied.exception.status,404)
        with Session(self.engine) as s: s.add(BotUserBlock(user_id=1001,admin_id=1)); s.commit()
        for action in ('realtime_state','release_latest','device_unregister'):
            with self.assertRaises(ChatError): service.call(token,action,dict(installation='c'*32))


class SocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_websocket_refresh_and_auth_recheck(self):
        from aiohttp import web, WSMsgType
        from aiohttp.test_utils import TestClient, TestServer
        from party_android_delivery import install_routes
        class Service:
            state='one'; valid=True
            def call(self,token,action,data):
                if token!='A'*43 or not self.valid: raise ChatError('unauthorized',401)
                return {'revision':self.state}
        service=Service(); app=web.Application(); install_routes(app,service)
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1'}),patch('party_android_delivery.POLL_SECONDS',0.05):
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get('/api/party/android/realtime')).status,401)
                ws=await client.ws_connect('/api/party/android/realtime',headers={'Authorization':'Bearer '+'A'*43})
                self.assertEqual((await ws.receive_json(timeout=2))['type'],'refresh')
                service.state='two'; self.assertEqual(await ws.receive_json(timeout=2),{'type':'refresh'})
                service.valid=False; msg=await ws.receive(timeout=2); self.assertEqual(msg.type,WSMsgType.CLOSE)
                self.assertEqual(msg.data,1008); await ws.close()
