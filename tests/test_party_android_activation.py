import hashlib
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from sqlalchemy import create_engine
from party_android_chat import Chat, ChatError, ROOM

class ActivationTests(unittest.TestCase):
    def test_owner_once_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine=create_engine('sqlite:///'+tmp+'/db')
            self.addCleanup(engine.dispose)
            ROOM.metadata.create_all(engine)
            roles={'owner':(1,'superadmin','owner'),'other':(2,'superadmin','other'),'admin':(3,'admin','admin')}
            with patch.dict(os.environ,{'SCM_RELEASE_OWNER_ID':'1','SCM_RELEASE_ACTIVATION_SHA256':hashlib.sha256(b'Z'*43).hexdigest()}):
                chat=Chat(engine,lambda c,t:roles[t])
                for token in ('other','admin'):
                    with self.assertRaises(ChatError): chat.call(token,'release_activate',{'code':'Z'*43})
                with self.assertRaises(ChatError): chat.call('owner','release_activate',{'code':'X'*43})
                def activate(_):
                    try: return chat.call('owner','release_activate',{'code':'Z'*43})['activated']
                    except ChatError: return False
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertEqual(sorted(pool.map(activate,range(2))),[False,True])
                with patch.dict(os.environ,{'SCM_RELEASE_ACTIVATION_SHA256':''}):
                    self.assertTrue(Chat(engine,lambda c,t:roles[t]).call('owner','release_activation_status')['activated'])
                roles['owner']=(1,'user','owner')
                with self.assertRaises(ChatError): chat.call('owner','release_upload_access')
