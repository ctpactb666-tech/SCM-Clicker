import unittest

from party_android_collections import broadcast_delivery_result


class BroadcastDeliveryTests(unittest.TestCase):
    def test_complete(self):
        result = broadcast_delivery_result(3, 3, 3, [{'sent': True}])
        self.assertTrue(result['ok'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['failed'], 0)

    def test_recipient_failure(self):
        result = broadcast_delivery_result(2, 3, 3, [{'sent': True}])
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['failed'], 1)

    def test_topic_failure(self):
        result = broadcast_delivery_result(3, 3, 3, [{'sent': True}, {'sent': False}])
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], 'incomplete')

    def test_unprocessed_recipients_not_counted_as_failed(self):
        result = broadcast_delivery_result(1, 2, 5, [])
        self.assertFalse(result['ok'])
        self.assertEqual(result['processed'], 2)
        self.assertEqual(result['failed'], 1)
        self.assertEqual(result['total'], 5)
