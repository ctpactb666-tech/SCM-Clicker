import os
import unittest
from unittest.mock import patch, Mock
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import party_android_auth as auth

class HttpAuthTests(unittest.IsolatedAsyncioTestCase):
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
