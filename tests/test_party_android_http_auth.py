import os
import unittest
from unittest.mock import patch, Mock
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import party_android_auth as auth

class HttpAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_telegram_login_remains_available_when_device_gate_is_off(self):
        from tests.test_party_android_device_flow import DeviceFlowTests
        fixture=DeviceFlowTests(methodName='test_end_to_end_new_device_requires_old_key_and_code')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        challenge,secret,_=fixture.store.begin()
        fixture.store.claim(challenge,42,'gen');fixture.store.approve(challenge,42,'gen')
        app=web.Application();auth.install_routes(app)
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1','SCM_TRUSTED_DEVICE_LOGIN_ENABLED':'0'}), \
             patch.object(auth,'store',fixture.store),patch.object(auth,'validate',return_value=(42,'',300)):
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/api/party/android/auth/exchange',json={'challenge':challenge,'device_secret':secret})
                self.assertEqual(response.status,200)
                result=await response.json()
                self.assertEqual(result['status'],'approved')
                self.assertEqual(fixture.store.identity(result['access_token'])[0],42)

    async def test_first_device_enrollment_is_reachable_in_new_strict_mode(self):
        service=Mock();service.enroll_start.return_value={'purpose':'enroll'}
        app=web.Application();auth.install_routes(app)
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1','SCM_DEVICE_SECURITY_REQUIRED':'1','SCM_TRUSTED_DEVICE_LOGIN_ENABLED':'1'}), \
             patch('party_android_device_login.DeviceLogin',return_value=service):
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/api/party/android/auth/device/enroll/start',
                    json={'public_key':'key'},headers={'Authorization':'Bearer '+'a'*43})
                self.assertEqual(response.status,200)
                service.enroll_start.assert_called_once_with('a'*43,'key')

    async def test_telegram_exchange_restricts_second_phone_until_code(self):
        from tests.test_party_android_device_flow import DeviceFlowTests,sign
        fixture=DeviceFlowTests(methodName='test_end_to_end_new_device_requires_old_key_and_code')
        fixture.setUp();self.addCleanup(fixture.doCleanups)
        challenge,secret,_=fixture.store.begin()
        fixture.store.claim(challenge,42,'gen');fixture.store.approve(challenge,42,'gen')
        app=web.Application();auth.install_routes(app)
        def verify(token):
            return (42,'',300) if fixture.store.identity(token) else (None,'unauthorized',0)
        with patch.dict(os.environ,{'SCM_PARTY_ANDROID_ENABLED':'1','SCM_TRUSTED_DEVICE_LOGIN_ENABLED':'1'}), \
             patch.object(auth,'store',fixture.store),patch.object(auth,'validate',side_effect=verify), \
             patch('party_android_device_flow.DeviceFlow',return_value=fixture.flow):
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/api/party/android/auth/exchange',json={'challenge':challenge,'device_secret':secret,'public_key':fixture.new_public})
                self.assertEqual(response.status,200)
                limited=await response.json()
                self.assertEqual(limited['status'],'device_confirmation_required')
                self.assertNotIn('access_token',limited)
                response=await client.get('/api/party/android/home',headers={'Authorization':'Bearer '+limited['pair_token']})
                self.assertEqual(response.status,401)
                response=await client.post('/api/party/android/auth/security/pair_start',json={'pair_token':limited['pair_token'],'public_key':fixture.new_public})
                proof=await response.json();self.assertEqual(response.status,200)
                response=await client.post('/api/party/android/auth/security/request',json={'request_id':proof['request_id'],'public_key':fixture.new_public,'signature':sign(proof,fixture.new_private)})
                self.assertEqual(response.status,200)
                self.assertEqual((await response.json())['status'],'approval_required')

    async def test_passwordless_http_proof_is_one_use_and_obeys_block(self):
        from tests.test_party_android_device_login import DeviceLoginTests
        from party_android_trusted_devices import TrustedDevices
        fixture=DeviceLoginTests(methodName='test_password_alone_does_not_create_new_session')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with fixture.store._write() as conn:
            TrustedDevices(fixture.store).enroll_authorized_in_transaction(
                conn,42,fixture.generation,fixture.public,'Verified phone')
        app=web.Application(); auth.install_routes(app)
        with patch.dict(os.environ, {'SCM_PARTY_ANDROID_ENABLED':'1','SCM_TRUSTED_DEVICE_LOGIN_ENABLED':'1'}), \
             patch('party_android_device_login.DeviceLogin', return_value=fixture.bridge):
            async with TestClient(TestServer(app)) as client:
                response=await client.post('/api/party/android/auth/device/trusted_start',json={'uid':42,'public_key':fixture.public})
                self.assertEqual(response.status,200)
                challenge=await response.json()
                payload={'request_id':challenge['request_id'],'public_key':fixture.public,'signature':fixture.sign(challenge)}
                fixture.reason='blocked'
                self.assertEqual((await client.post('/api/party/android/auth/device/complete',json=payload)).status,403)
                fixture.reason=''
                response=await client.post('/api/party/android/auth/device/complete',json=payload)
                self.assertEqual(response.status,200)
                self.assertEqual(fixture.store.identity((await response.json())['access_token'])[0],42)
                self.assertEqual((await client.post('/api/party/android/auth/device/complete',json=payload)).status,401)

    async def test_passwordless_device_start_is_gated_and_dispatched(self):
        service=Mock()
        service.start_trusted_without_password.return_value={'status':'challenge','uid':42}
        app=web.Application(); auth.install_routes(app)
        with patch.dict(os.environ, {'SCM_PARTY_ANDROID_ENABLED':'1','SCM_TRUSTED_DEVICE_LOGIN_ENABLED':'0'}), \
             patch('party_android_device_login.DeviceLogin', return_value=service):
            async with TestClient(TestServer(app)) as client:
                path='/api/party/android/auth/device/trusted_start'
                response=await client.post(path,json={'uid':42,'public_key':'key'})
                self.assertEqual(response.status,503)
                service.start_trusted_without_password.assert_not_called()
                with patch.dict(os.environ, {'SCM_TRUSTED_DEVICE_LOGIN_ENABLED':'1'}):
                    response=await client.post(path,json={'uid':42,'public_key':'key'})
                    self.assertEqual(response.status,200)
                    self.assertEqual((await response.json())['status'],'challenge')
                    service.start_trusted_without_password.assert_called_once_with(42,'key')

    async def test_health_and_auth_route(self):
        with patch.dict(os.environ, {'SCM_PARTY_ANDROID_ENABLED':'0','BOT_USERNAME':'SCM_test_bot'}):
            app=web.Application(); auth.install_health_route(app)
            async with TestClient(TestServer(app)) as client:
                r=await client.get('/api/party/android/health')
                self.assertEqual(r.status,503)
                self.assertFalse((await r.json())['enabled'])
        with patch.dict(os.environ, {'SCM_PARTY_ANDROID_ENABLED':'1','BOT_USERNAME':'SCM_test_bot'}):
            app=web.Application(); auth.install_health_route(app); auth.install_routes(app)
            async with TestClient(TestServer(app)) as client:
                r=await client.get('/api/party/android/health')
                self.assertEqual(r.status,200)
                self.assertTrue((await r.json())['auth_ready'])
                self.assertFalse((await (await client.get('/api/party/android/health')).json())['release_ready'])
                self.assertEqual((await client.get('/api/party/android/home')).status,401)

    async def test_retired_apk_routes_are_not_installed(self):
        from party_android_chat import install_routes as install_chat_routes
        with patch.dict(os.environ, {'SCM_PARTY_ANDROID_ENABLED':'1','BOT_USERNAME':'SCM_test_bot'}):
            app=web.Application()
            install_chat_routes(app)
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.post('/api/party/android/apk/upload',data=b'no-apk')).status,404)
                self.assertEqual((await client.get('/api/party/android/apk/'+'a'*64+'.apk')).status,404)
