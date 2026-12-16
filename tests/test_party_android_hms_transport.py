import json
import time
import unittest
from unittest.mock import patch
from party_android_push import HMS

class Response:
    def __init__(self,status,body):
        self.status=status
        self.body=body
    async def __aenter__(self): return self
    async def __aexit__(self,*args): return False
    async def json(self,**kwargs): return self.body

class HTTP:
    def __init__(self,*responses):
        self.responses=list(responses)
        self.calls=[]
    def post(self,url,**kwargs):
        self.calls.append((url,kwargs))
        return self.responses.pop(0)

class HMSTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env=patch.dict('os.environ',{'SCM_PARTY_HMS_APP_ID':'120306847','SCM_PARTY_HMS_CLIENT_SECRET':'test-only'})
        env.start()
        self.addCleanup(env.stop)
        self.job=dict(token='hms:test-device-token',event='security:private-request',kind='security',sound=True,expires=time.time()+300)
    async def test_cache_and_payload(self):
        http=HTTP(Response(200,{'access_token':'test-access','expires_in':3600}),Response(200,{'code':'80000000'}),Response(200,{'code':'80000000'}))
        hms=HMS()
        self.assertEqual(await hms.send(http,self.job),'sent')
        self.assertEqual(await hms.send(http,self.job),'sent')
        self.assertEqual(len(http.calls),3)
        body=http.calls[1][1]['json']['message']
        self.assertEqual(body['token'],['test-device-token'])
        self.assertEqual(json.loads(body['data'])['event'],'security_refresh')
        self.assertNotIn('private-request',str(body))
        self.assertFalse(http.calls[1][1]['allow_redirects'])
    async def test_auth_failure_refreshes_cache(self):
        http=HTTP(Response(200,{'access_token':'first','expires_in':3600}),Response(401,{}),Response(200,{'access_token':'second','expires_in':3600}),Response(200,{'code':'80000000'}))
        hms=HMS()
        self.assertEqual(await hms.send(http,self.job),'retry')
        self.assertEqual(await hms.send(http,self.job),'sent')
        self.assertEqual(http.calls[-1][1]['headers']['Authorization'],'Bearer second')
    async def test_ambiguous_response_preserves_registration(self):
        http=HTTP(Response(200,{'access_token':'test','expires_in':3600}),Response(200,{'code':'unknown'}))
        self.assertEqual(await HMS().send(http,self.job),'retry')
    async def test_expired_job_never_sent(self):
        http=HTTP()
        self.job['expires']=time.time()-1
        self.assertEqual(await HMS().send(http,self.job),'failed')
        self.assertEqual(http.calls,[])
    async def test_rate_limit_and_server_error(self):
        http=HTTP(Response(200,{'access_token':'test','expires_in':3600}),Response(429,{}),Response(503,{}))
        hms=HMS()
        self.assertEqual(await hms.send(http,self.job),'retry')
        self.assertEqual(await hms.send(http,self.job),'retry')
