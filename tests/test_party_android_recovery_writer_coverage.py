"""Migration freeze coverage contract for high-risk wallet/game entry points.

Structural assertions supplement (not replace) the full integration suite.
The runtime lock is exercised against a real SQLite transaction.
"""
import ast
import pathlib
import tempfile
import unittest
from sqlalchemy import create_engine
from party_android_recovery_barrier import BARRIERS,freeze_writes,guard_writes,WriteBarrierError

ROOT=pathlib.Path(__file__).resolve().parents[1]
COVERAGE={
    'clicker_api.py':('_settle_offline_auto_for_user','dispatch_pending_tap_credits'),
    'tap_credit_ledger.py':('post_tap_credit_once',),
    'slots.py':('play',),
    'roulette.py':('spin',),
    'poker.py':('operate','advance_all'),
    'bank.py':('mutate',),
    'bank_finance.py':('operate','settle_monthly_loans'),
    'city.py':('operate','operate_boxing','bout_view','boxing_action','run_over','set_condition','hurt_car','combat_attack'),
    'city_world.py':('attack','tick'),
}

class MigrationWriterCoverageTests(unittest.TestCase):
    def test_writer_functions_use_transactional_guard(self):
        for file, functions in COVERAGE.items():
            tree=ast.parse((ROOT/file).read_text(encoding='utf-8'),filename=file)
            available={node.name:node for node in tree.body
                       if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef))}
            for name in functions:
                with self.subTest(file=file,function=name):
                    self.assertIn(name,available)
                    calls=[n for n in ast.walk(available[name])
                           if isinstance(n,ast.Call)
                           and ((isinstance(n.func,ast.Name) and n.func.id in ('guard_writes','guard_city_accounts'))
                                or (isinstance(n.func,ast.Attribute) and n.func.attr=='guard_city_accounts'))]
                    self.assertTrue(calls,'write-barrier missing from '+file+':'+name)

    def test_frozen_identity_cannot_write_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine=create_engine('sqlite:///'+tmp+'/test.db')
            try:
                BARRIERS.metadata.create_all(engine)
                with engine.begin() as conn:
                    freeze_writes(conn,'a'*32,42,99)
                engine.dispose()
                engine=create_engine('sqlite:///'+tmp+'/test.db')
                with engine.begin() as conn:
                    with self.assertRaisesRegex(WriteBarrierError,'account_frozen'):
                        guard_writes(conn,42)
                    guard_writes(conn,777)
            finally:
                engine.dispose()
