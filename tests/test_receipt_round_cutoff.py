"""Production deadline logic, independent of ORM installation and Telegram."""
import ast
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

source = ast.parse((Path(__file__).resolve().parents[1] / 'database.py').read_text())
database = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == 'Database')
methods = [n for n in database.body if isinstance(n, ast.FunctionDef) and
           n.name in ('_receipt_cutoff_reached', '_ensure_collection_receipt_window')]
module = ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(
    name='ReceiptWindow', bases=[], keywords=[], body=methods, decorator_list=[])], type_ignores=[]))
exec(compile(module, 'database.py', 'exec'))


class ReceiptRoundCutoff(unittest.TestCase):
    def setUp(self):
        self.window = ReceiptWindow()
        self.posted = '2026-11-16T10:25:00+00:00'

    def test_before_deadline(self):
        self.assertFalse(self.window._receipt_cutoff_reached(self.posted, now=datetime.fromisoformat('2026-11-16T13:29:59+03:00')))

    def test_exact_deadline(self):
        self.assertTrue(self.window._receipt_cutoff_reached(self.posted, now=datetime.fromisoformat('2026-11-16T13:30:00+03:00')))

    def test_1337_late_receipt(self):
        self.assertTrue(self.window._receipt_cutoff_reached(self.posted, now=datetime.fromisoformat('2026-11-16T13:37:00+03:00')))

    def test_timezone_equivalence(self):
        self.assertTrue(self.window._receipt_cutoff_reached('2026-11-16T13:25:00+03:00', now=datetime.fromisoformat('2026-11-16T10:37:00+00:00')))

    def settings(self, token, published, batch):
        values = {'collection_1_collector_round_token':token,
                  'collection_1_game_invite_published_token':published,
                  'collection_1_game_invitation':json.dumps(batch)}
        self.window._primary_live_setting = lambda key, default: values.get(key, default)

    def test_previous_round_does_not_close_new_round(self):
        self.settings('new', 'old', {'token':'old', 'posted_at':self.posted})
        self.window._ensure_collection_receipt_window(1)

    def test_primary_flag_still_open_cannot_bypass_cutoff(self):
        self.settings('current', 'current', {'token':'current', 'posted_at':self.posted})
        self.window._receipt_cutoff_reached = lambda posted: True
        with self.assertRaisesRegex(ValueError, 'завершён'):
            self.window._ensure_collection_receipt_window(1)

    def test_second_collection_has_separate_cutoff(self):
        slot = SimpleNamespace(settings_json=json.dumps({'game_invitation':{
            'group_message_id':42, 'group_posted_at':self.posted}}))
        self.window._receipt_cutoff_reached = lambda posted: True
        with self.assertRaisesRegex(ValueError, '№2 завершён'):
            self.window._ensure_collection_receipt_window(2, slot)


if __name__ == '__main__':
    unittest.main(verbosity=2)
