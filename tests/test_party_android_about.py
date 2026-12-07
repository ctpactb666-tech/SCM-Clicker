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
    def test_history_wallet_and_moderator_exclusion(self):
        data=self.call(2,'about_get')
        self.assertEqual(data['founded'],'Август 2026')
        self.assertEqual(data['wallet_link'],'https://t.me/walt')
        self.assertIn('Уверенно в будущее',data['history'])
        self.assertGreater(len(data['history']),1000)
        self.call(1,'about_save',confirm=True,history='Custom history',founded='',team='Тестер|123|Test\nМодератор|456|Staff')
        data=self.call(1,'about_get')
        self.assertEqual(data['history'],'Custom history')
        self.assertEqual(data['founded'],'Август 2026')
        self.assertEqual([r['contact'] for r in data['team']],['123'])
        self.assertNotIn('Модератор',data['team_raw'])
        from party_android_about import LEGACY_HISTORY,HISTORY
        from sqlalchemy import update
        with self.engine.begin() as conn:
            table=ROOM.metadata.tables['party_android_about']
            conn.execute(update(table).where(table.c.key=='history').values(value=LEGACY_HISTORY))
            conn.execute(update(table).where(table.c.key=='team').values(value='Тестер|123|Test\nМодератор|456|Staff'))
        self.assertEqual(self.call(2,'about_get')['history'],HISTORY)
        self.assertEqual([r['contact'] for r in self.call(2,'about_get')['team']],['123'])
    def test_about_owner_configuration(self):
        from party_android_about import owner_id
        with patch.dict('os.environ',{'SCM_ABOUT_OWNER_ID':'2','SCM_RELEASE_OWNER_ID':'1'}):
            self.assertEqual(owner_id(),2)
        with patch.dict('os.environ',{'SCM_ABOUT_OWNER_ID':'invalid','SCM_RELEASE_OWNER_ID':'1'}):
            self.assertIsNone(owner_id())

    def test_owner_edit_and_donation_visibility(self):
        self.assertIn('@Scm_maria',[r['contact'] for r in self.call(2,'about_get')['team']])
        with self.assertRaises(ChatError): self.call(2,'about_save',confirm=True,history='x',team='')
        self.call(1,'about_save',confirm=True,history='History',founded='2026',team='Тестер|123|Test')
        self.assertEqual(self.call(2,'about_get')['founded'],'2026')
        invoice=self.call(2,'donation_invoice',amount='1.25',consent=True,anonymous=False)
        self.assertFalse(self.call(3,'about_get')['donations'])
        self.assertEqual(self.call(2,'about_get')['own'][0]['status'],'pending')
        with self.assertRaises(ChatError): self.call(1,'donation_review',id=1,approve=True,verified=True,confirm=True)
        with self.assertRaises(ChatError): self.call(2,'donation_comment',memo=invoice['memo'],comment='unpaid')
        from party_android_ton import settle, confirmed_credit, raw_address, WALLET
        tx=dict(account=raw_address(WALLET),hash='a'*64,now=1235,mc_block_seqno=100,emulated=False,
            description={'aborted':False,'compute_ph':{'success':True}},out_msgs=[],total_fees='1000',
            account_state_before={'balance':'1000000000'},account_state_after={'balance':'2249999000'},
            in_msg={'source':'0:'+'b'*64,'destination':WALLET,'bounced':False,'opcode':0,'value':'1250000000',
                    'message_content':{'decoded':{'type':'text_comment','comment':invoice['memo']}}})
        for invalid in [dict(tx,mc_block_seqno=0),dict(tx,emulated=True),dict(tx,description={'aborted':True}),
                        dict(tx,account='0:'+'c'*64),dict(tx,out_msgs=[{}]),dict(tx,account_state_after={'balance':'1000000000'}),
                        dict(tx,in_msg=dict(tx['in_msg'],bounced=True))]:
            self.assertIsNone(confirmed_credit(invalid))
        credit=confirmed_credit(tx)
        self.assertIsNotNone(credit)
        self.assertEqual(settle(self.engine,[dict(credit,gross=1)],1236),0)
        self.assertEqual(settle(self.engine,[credit],1236),1)
        self.assertEqual(settle(self.engine,[credit],1236),0)
        with self.assertRaises(ChatError): self.call(3,'donation_comment',memo=invoice['memo'],comment='other')
        self.call(2,'donation_comment',memo=invoice['memo'],comment='Спасибо')
        row=self.call(3,'about_get')['donations'][0]
        self.assertEqual(row['amount_nano'],1249999000)
        self.assertEqual(row['comment'],'Спасибо')
        self.assertNotIn('tx',row)
        self.assertNotIn('memo',row)
        public=self.call(3,'about_get')['donation_feed'][0]
        self.assertEqual(public['nickname'],'Player 2')
        self.assertEqual(public['comment'],'Спасибо')
        self.assertFalse(public['anonymous'])
        self.assertNotIn('uid',public)
        self.assertNotIn('tx',public)
        self.assertNotIn('memo',public)
