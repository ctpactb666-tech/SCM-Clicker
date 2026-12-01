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
from party_android_apk import verify_apk, managed_url


def apk():
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w') as z: z.writestr('AndroidManifest.xml',b'manifest fixture')
    return b.getvalue()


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
    def test_config_disabled(self):
        with patch.dict(os.environ,{'SCM_PARTY_FCM_ENABLED':'0'}): self.assertFalse(configured())


class APKTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_download_history(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from party_android_apk import install_routes
        with tempfile.TemporaryDirectory() as t, patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1','SCM_PARTY_APK_DIR':t+'/apk','SCM_PARTY_APK_HOST':'example.org','SCM_RELEASE_OWNER_ID':'1','SCM_RELEASE_ACTIVATION_SHA256':hashlib.sha256(b'Z'*43).hexdigest()}), patch('party_android_apk.verifier_ready',return_value=True), patch('party_android_apk.verify_signed_release',side_effect=lambda p,c,n:verify_apk(p)):
            engine=create_engine('sqlite:///'+t+'/db'); self.addCleanup(engine.dispose)
            ROOM.metadata.create_all(engine)
            def actor(c,token):
                if token not in ('root','user'): raise ChatError('unauthorized',401)
                return (1,'superadmin','root') if token=='root' else (2,'user','user')
            service=Chat(engine,actor)
            service.call('root','release_activate',{'code':'Z'*43})
            app=web.Application(); install_routes(app,service)
            async with TestClient(TestServer(app)) as client:
                u='/api/party/android/apk/upload?confirm=true&version_code=39&version_name=0.39.0'
                admin={'Authorization':'Bearer root'}; user={'Authorization':'Bearer user'}
                self.assertEqual((await client.post(u,data=apk(),headers=user)).status,403)
                self.assertEqual((await client.post(u,data=b'fake',headers=admin)).status,400)
                self.assertEqual((await client.post(u.replace('confirm=true','confirm=false'),data=apk(),headers=admin)).status,400)
                raw=apk(); response=await client.post(u,data=raw,headers=admin); self.assertEqual(response.status,201)
                release=(await response.json())['release']; self.assertEqual(release['size'],len(raw)); self.assertEqual(release['url'],managed_url(release['sha256']))
                path='/api/party/android/apk/'+release['sha256']+'.apk'
                self.assertEqual((await client.get(path)).status,401)
                self.assertEqual((await client.get(path,headers=user)).status,404)
                response=await client.get(path,headers=admin); self.assertEqual(response.status,200); self.assertEqual(await response.read(),raw)
                self.assertIsNone(service.call('user','release_latest')['release'])
                self.assertEqual((await client.post(u,data=raw,headers=admin)).status,201)
                service.call('root','release_promote',{'version_code':39,'sha256':release['sha256'],'tested':True,'confirm':True})
                response=await client.get(path,headers=user); self.assertEqual(response.status,200); self.assertEqual(await response.read(),raw)
                self.assertEqual((await client.post(u,data=raw,headers=admin)).status,409)
                self.assertEqual(service.call('root','release_history')['releases'][0]['publisher'],1)
                with self.assertRaises(ChatError): service.call('user','release_history')
                Path(t+'/apk/'+release['sha256']+'.apk').write_bytes(b'corrupt')
                self.assertEqual((await client.get(path,headers=user)).status,404)
    async def test_structure(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a.apk'; p.write_bytes(apk()); self.assertTrue(verify_apk(p))
            p.write_bytes(b'not zip'); self.assertFalse(verify_apk(p))
