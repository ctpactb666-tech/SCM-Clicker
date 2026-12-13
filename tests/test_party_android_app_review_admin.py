import asyncio
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from party_android_app_review import AppReviewError
from party_android_app_review_admin import install_routes


class ReviewAdminRouteTests(unittest.TestCase):
    def test_auth_role_decisions_and_no_request_creation(self):
        class Service:
            calls = []

            def pending(self, actor):
                if actor != 99:
                    raise AppReviewError('forbidden')
                return [{'request_id': 'a' * 32}]

            def decide(self, actor, request_id, decision, reason):
                self.calls.append((actor, request_id, decision, reason))
                if actor != 99:
                    raise AppReviewError('forbidden')
                if request_id != 'a' * 32:
                    raise AppReviewError('invalid_request')
                return {'status': 'approved', 'access_granted': False}

        async def run():
            service = Service()
            def validate(token):
                return (99 if token == 'a' * 43 else 42 if token == 'b' * 43 else None, '', 60)
            with patch('party_android_app_review_admin.AppReviewStore', return_value=service), \
                    patch('party_android_auth.validate', side_effect=validate), \
                    patch('party_android_auth.enabled', return_value=True):
                app = web.Application()
                install_routes(app)
                async with TestClient(TestServer(app)) as client:
                    base = '/api/party/android/security/app-review/'
                    root = {'Authorization': 'Bearer ' + 'a' * 43}
                    user = {'Authorization': 'Bearer ' + 'b' * 43}
                    response = await client.get(base + 'queue')
                    self.assertEqual(response.status, 401)
                    response = await client.get(base + 'queue', headers=user)
                    self.assertEqual(response.status, 403)
                    response = await client.get(base + 'queue', headers=root)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                    self.assertFalse((await response.json())['enforcement_ready'])
                    response = await client.post(base + 'decision', headers=root, json={
                        'request_id': 'a' * 32, 'decision': 'approve', 'reason': 'checked',
                        'actor': 42, 'allow_self': True})
                    result = await response.json()
                    self.assertEqual(response.status, 200)
                    self.assertFalse(result['access_granted'])
                    self.assertFalse(result['enforcement_ready'])
                    self.assertEqual(service.calls[-1], (99, 'a' * 32, 'approve', 'checked'))
                    response = await client.post(base + 'queue', headers=root, json={})
                    self.assertEqual(response.status, 404)
                    response = await client.post(base + 'open', headers=root, json={})
                    self.assertEqual(response.status, 404)
                    response = await client.post(base + 'decision', headers=root, data='x' * 2049)
                    self.assertEqual(response.status, 400)

        asyncio.run(run())
