import os
import unittest
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import party_android_auth as auth

class HttpAuthTests(unittest.IsolatedAsyncioTestCase):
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
                self.assertEqual((await client.get('/api/party/android/home')).status,401)
