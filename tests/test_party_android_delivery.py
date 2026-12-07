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
from party_android_delivery import approved_url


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
        env=patch.dict(os.environ,{'SCM_PARTY_APK_HOST':'downloads.example.org','SCM_PARTY_APK_DIR':tmp.name+'/apk'}); env.start(); self.addCleanup(env.stop)
        activation=patch.dict(os.environ,{'SCM_RELEASE_OWNER_ID':'1','SCM_RELEASE_ACTIVATION_SHA256':digest('Z'*43)}); activation.start(); self.addCleanup(activation.stop)
        self.call(1,'release_activate',code='Z'*43)
    def call(self,actor_id,action,**data): return self.chat.call(self.tokens[actor_id],action,data)
    def release(self,code=38,**changes):
        raw=b'fixture';checksum=hashlib.sha256(raw).hexdigest();root=Path(os.environ['SCM_PARTY_APK_DIR']);root.mkdir(exist_ok=True);(root/(checksum+'.apk')).write_bytes(raw)
        from party_android_apk import managed_url
        return dict(version_code=code,version_name='0.38.0-alpha',url=managed_url(checksum),sha256=checksum,size=len(raw),notes='Update',confirm=True)|changes
    def register(self,uid,installation='a'*32,push='abc:abcdef_123456789',version_code=38):
        return self.call(uid,'device_register',installation=installation,push_token=push,version_code=version_code)
    def test_release_permissions_and_validation(self):
        for uid in (2,3,4):
            with self.assertRaises(ChatError): self.call(uid,'release_publish',**self.release())
        for changes in ({'confirm':False},{'sha256':'wrong'},{'size':0},{'version_code':True},{'notes':None},{'url':'https://evil.example.org/a.apk'}):
            with self.assertRaises(ChatError): self.call(1,'release_publish',**self.release(**changes))
        self.assertIsNone(self.call(3,'release_latest')['release'])
    def test_latest_and_monotonic(self):
        self.call(1,'release_publish',**self.release())
        self.assertTrue(self.call(3,'release_latest',version_code=37)['update_available'])
        self.assertFalse(self.call(3,'release_latest',version_code=38)['update_available'])
        for code in (37,38):
            with self.assertRaises(ChatError): self.call(1,'release_publish',**self.release(code))
        self.now+=1; self.call(1,'release_publish',**self.release(39,version_name='0.39'))
        self.assertEqual(self.call(3,'release_latest')['release']['version_code'],39)
        self.assertNotIn('publisher',self.call(3,'release_latest')['release'])
    def test_legacy_releases_no_longer_emit_android_update_notifications(self):
        # Android app checks GitHub Releases directly. Old Bothost release rows
        # must not create spurious update notifications after migration.
        self.call(1,'release_publish',**self.release())
        feed=self.call(3,'notifications')['notifications']
        self.assertFalse(any(item.get('kind')=='update' for item in feed))
        self.call(3,'notification_settings_set',updates=False)
        self.assertFalse(any(item.get('kind')=='update' for item in self.call(3,'notifications')['notifications']))

    def test_candidate_is_private_until_owner_promotion(self):
        staged=self.call(1,'release_stage',**self.release())['release']
        self.assertEqual(self.call(1,'release_candidate_latest')['release']['sha256'],staged['sha256'])
        self.assertIsNone(self.call(3,'release_latest')['release'])
        self.assertFalse(any(e['kind']=='update' for e in self.call(3,'notifications')['notifications']))
        for uid in (2,3):
            for action in ('release_candidate_latest','release_promote','release_download_access'):
                with self.assertRaises(ChatError): self.call(uid,action,version_code=38,sha256=staged['sha256'],tested=True,confirm=True)
        with self.assertRaises(ChatError): self.call(1,'release_promote',version_code=38,sha256=staged['sha256'],confirm=True)
        self.call(1,'release_promote',version_code=38,sha256=staged['sha256'],tested=True,confirm=True)
        self.assertEqual(self.call(3,'release_latest')['release']['version_code'],38)
        self.assertIsNone(self.call(1,'release_candidate_latest')['release'])
        self.assertFalse(any(e['kind']=='update' for e in self.call(3,'notifications')['notifications']))

    def test_legacy_storage_is_not_mutated_by_android_chat_actions(self):
        from party_android_apk import managed_url
        directory=Path(os.environ['SCM_PARTY_APK_DIR']);directory.mkdir(exist_ok=True)
        def fixture(code):
            raw=('release-'+str(code)).encode()
            checksum=hashlib.sha256(raw).hexdigest()
            (directory/(checksum+'.apk')).write_bytes(raw)
            return dict(version_code=code,version_name=str(code),url=managed_url(checksum),sha256=checksum,size=len(raw),notes='',confirm=True)
        def promote(r):
            self.call(1,'release_promote',version_code=r['version_code'],sha256=r['sha256'],tested=True,confirm=True)
        def exists(r):
            return (directory/(r['sha256']+'.apk')).exists()
        a=fixture(40);self.call(1,'release_stage',**a);promote(a)
        b=fixture(41);self.call(1,'release_stage',**b)
        self.assertTrue(exists(a));self.assertTrue(exists(b))
        c=fixture(42);self.call(1,'release_stage',**c)
        self.assertTrue(exists(a));self.assertTrue(exists(b));self.assertTrue(exists(c))
        with self.assertRaises(ChatError): self.call(1,'release_download_access',sha256=b['sha256'])
        self.assertEqual(self.call(3,'release_latest',version_code=1)['release']['version_code'],40)
        with self.assertRaises(ChatError): self.call(3,'release_download_access',sha256=c['sha256'])
        promote(c)
        self.assertTrue(exists(a));self.assertTrue(exists(c))
        with self.assertRaises(ChatError): self.call(3,'release_download_access',sha256=a['sha256'])
        self.assertEqual(self.call(3,'release_latest',version_code=1)['release']['version_code'],42)
        self.assertEqual(len(self.call(1,'release_history')['releases']),2)
        unrelated=directory/'notes.txt';unrelated.write_text('keep')
        orphan=directory/('f'*64+'.apk');orphan.write_bytes(b'orphan')
        # Decommissioning must not silently erase legacy APK files or other
        # Bothost data. Cleanup is a separate, explicitly approved operation.
        self.assertTrue(unrelated.exists());self.assertTrue(orphan.exists())
        self.assertTrue(exists(a));self.assertTrue(exists(b));self.assertTrue(exists(c))

    def test_approved_url(self):
        self.assertTrue(approved_url('https://downloads.example.org/a/b.apk'))
        for url in ('http://downloads.example.org/a.apk','https://downloads.example.org.evil/a.apk','https://downloads.example.org@evil.org/a.apk','https://downloads.example.org:443/a.apk','https://downloads.example.org/a.apk?key=1','https://downloads.example.org/../a.apk','https://downloads.example.org/a%2f.apk','https://downloads.example.org//a.apk','https://downloads.example.org/a.apk#x'):
            self.assertFalse(approved_url(url),url)
        with patch.dict(os.environ,{'SCM_PARTY_APK_HOST':''}): self.assertFalse(approved_url('https://downloads.example.org/a.apk'))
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
