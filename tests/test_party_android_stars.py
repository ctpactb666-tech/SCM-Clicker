import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from party_android_chat import ROOM,ChatError
from party_android_stars import create,checkout,paid,overview,invoice_details,refunded

class StarsTests(unittest.TestCase):
    def test_payment_binding_and_deduplication(self):
        engine=create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        ROOM.metadata.tables['party_android_stars'].create(engine)
        with engine.begin() as c,patch.dict('os.environ',{'BOT_USERNAME':'SCM_test_bot'}):
            with self.assertRaises(ChatError):create(c,3,100,{'amount':9,'confirm':True})
            with self.assertRaises(ChatError):create(c,3,100,{'amount':100,'confirm':False})
            payload=create(c,3,100,{'amount':250,'confirm':True})['url'].split('start=')[1]
            self.assertIsNone(invoice_details(c,payload,4,101))
            self.assertEqual(invoice_details(c,payload,3,101),250)
            self.assertFalse(checkout(c,payload,4,250,'XTR','q',101))
            self.assertFalse(checkout(c,payload,3,250,'USD','q',101))
            self.assertFalse(paid(c,payload,3,250,'XTR','charge',102))
            self.assertTrue(checkout(c,payload,3,250,'XTR','q',101))
            self.assertFalse(checkout(c,payload,3,250,'XTR','q2',101))
            self.assertTrue(paid(c,payload,3,250,'XTR','charge',102))
            self.assertTrue(paid(c,payload,3,250,'XTR','charge',102))
            self.assertEqual(overview(c,3)[0]['status'],'paid')
            self.assertTrue(refunded(c,payload,3,250,'XTR','charge'))
            self.assertEqual(overview(c,3)[0]['status'],'refunded')
