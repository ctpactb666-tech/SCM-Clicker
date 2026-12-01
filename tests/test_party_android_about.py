import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from party_android_chat import ROOM, Chat, ChatError

class AboutTest(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://')
        ROOM.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        self.chat=Chat(self.engine,lambda conn,token:(int(token),'superadmin' if token=='1' else 'user','Player '+token),lambda:1234)
        p=patch.dict('os.environ',{'SCM_RELEASE_OWNER_ID':'1'});p.start();self.addCleanup(p.stop)
    def call(self,uid,action,**kw): return self.chat.call(str(uid),action,kw)
    def test_owner_edit_and_donation_visibility(self):
        self.assertIn('@Scm_maria',[r['contact'] for r in self.call(2,'about_get')['team']])
        with self.assertRaises(ChatError): self.call(2,'about_save',confirm=True,history='x',team='')
        self.call(1,'about_save',confirm=True,history='History',founded='2026',team='Тестер|123|Test')
        self.assertEqual(self.call(2,'about_get')['founded'],'2026')
        claim=dict(tx='a'*64,amount='1.25',comment='Спасибо',consent=True)
        a=self.call(2,'donation_submit',**claim)
        self.assertEqual(a,self.call(2,'donation_submit',**claim))
        self.assertFalse(self.call(3,'about_get')['donations'])
        self.assertFalse(self.call(3,'about_get')['pending'])
        with self.assertRaises(ChatError): self.call(2,'donation_review',id=a['id'],approve=True,verified=True,confirm=True)
        with self.assertRaises(ChatError): self.call(1,'donation_review',id=a['id'],approve=True,confirm=True)
        self.call(1,'donation_review',id=a['id'],approve=True,verified=True,confirm=True)
        row=self.call(3,'about_get')['donations'][0]
        self.assertEqual(row['amount_nano'],1250000000)
        self.assertNotIn('tx',row)
        with self.assertRaises(ChatError): self.call(3,'donation_submit',**claim)
