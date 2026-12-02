import unittest
from unittest.mock import patch
from sqlalchemy import create_engine,insert,update
from party_android_chat import ROOM
from party_android_stars import create,checkout,paid,refunded,table as stars
from party_android_ton import create_invoice,table as ton,overview
from party_android_donation_feed import remember,feed,totals,table as visibility

class DonationFeedTests(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        for t in (stars(),ton(),visibility()):t.create(self.engine)
        p=patch('party_android_donation_feed.root_ids',return_value={99})
        p.start();self.addCleanup(p.stop)
        p=patch.dict('os.environ',{'BOT_USERNAME':'SCM_test_bot'})
        p.start();self.addCleanup(p.stop)

    def test_paid_only_and_privacy(self):
        with self.engine.begin() as c:
            for uid,role,privacy,name in [(1,'user',False,'Visible'),(2,'user',True,'Secret'),(99,'superadmin',False,'Root'),(4,'user',None,'Legacy'),(5,'user',False,'Pending')]:
                p=create(c,uid,100,{'amount':10,'confirm':True})['url'].split('start=')[1]
                if privacy is not None:remember(c,'stars',p,uid,name,role,{'anonymous':privacy})
                if uid==5:continue
                self.assertTrue(checkout(c,p,uid,10,'XTR','q'+str(uid),101))
                self.assertTrue(paid(c,p,uid,10,'XTR','charge'+str(uid),102+uid))
                self.assertTrue(paid(c,p,uid,10,'XTR','charge'+str(uid),102+uid))
                if uid==2:self.assertTrue(refunded(c,p,uid,10,'XTR','charge2'))
            rows=feed(c)
            self.assertEqual(len(rows),3)
            self.assertEqual([r['nickname'] for r in rows if not r['anonymous']],['Visible'])
            self.assertEqual(sum(r['anonymous'] for r in rows),2)
            self.assertEqual(totals(c),{'stars':30,'ton_nano':0,'count':3})
            for row in rows:
                self.assertNotIn('uid',row);self.assertNotIn('charge',row);self.assertNotIn('payload',row)

    def test_ton_hidden_in_both_projections(self):
        with self.engine.begin() as c:
            for uid,anon,name in [(1,False,'Visible'),(2,True,'Hidden'),(99,False,'Root')]:
                p=create_invoice(c,uid,name,100,{'amount':'20','consent':True})['memo']
                remember(c,'ton',p,uid,name,'user',{'anonymous':anon})
                c.execute(update(ton()).where(ton().c.memo==p).values(paid=200+uid,received=19900000000,comment=name))
            rows=feed(c)
            self.assertEqual(len(rows),3)
            self.assertEqual([r['nickname'] for r in rows if not r['anonymous']],['Visible'])
            self.assertTrue(all(not r['comment'] for r in rows if r['anonymous']))
            legacy,own=overview(c,2,500)
            self.assertEqual(sum(r['uid']==0 for r in legacy),2)
            self.assertEqual(len(own),1)
            self.assertEqual(totals(c)['ton_nano'],59700000000)
