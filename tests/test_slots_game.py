"""Isolated SQLite integration tests: real transactions, no production credentials."""
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path
from sqlalchemy import create_engine, Column, Integer, BigInteger, String, func, text
from sqlalchemy.orm import declarative_base, sessionmaker
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from slots_math import PAYTABLE, TICKETS, outcome, nominal_rtp

tmp = tempfile.TemporaryDirectory()
engine = create_engine("sqlite:///" + tmp.name + "/slots.db", connect_args={"check_same_thread": False, "timeout": 15})
Local = sessionmaker(bind=engine)
Base = declarative_base()


class Settings(Base):
    __tablename__ = "settings"
    id = Column(Integer, primary_key=True)
    key = Column(String, unique=True)
    value = Column(String)


class Point(Base):
    __tablename__ = "points"
    id = Column(Integer, primary_key=True)
    receiver_id = Column(BigInteger)
    amount = Column(BigInteger)


class NicknameRegistry(Base):
    __tablename__ = "nicknames"
    user_id = Column(BigInteger, primary_key=True)
    game_nickname = Column(String)


Base.metadata.create_all(engine)


def wallet(db, uid):
    return int(db.query(func.coalesce(func.sum(Point.amount), 0)).filter_by(receiver_id=uid).scalar())


def lock_wallet(db, uid):
    db.execute(text("BEGIN IMMEDIATE"))
    return wallet(db, uid)


def delta(_, uid, amount, **kwargs):
    kwargs["bot_db"].add(Point(receiver_id=uid, amount=amount))


models = types.ModuleType("models")
models.SessionLocal, models.engine, models.Settings = Local, engine, Settings
models.NicknameRegistry = NicknameRegistry
roulette = types.ModuleType("roulette")
roulette.is_super = lambda uid: uid == 1
roulette.is_admin = lambda db, uid: uid == 1
roulette._principal = lambda req: req.uid
roulette._wallet_read = wallet
roulette.registered_for_roulette = lambda db, uid: True
api = types.ModuleType("clicker_api")
api.locked_transfer_balance, api.core_delta = lock_wallet, delta
api.j = lambda d, status=200: web.json_response(d, status=status)
api._offload = lambda h: h
spec = importlib.util.spec_from_file_location("slots_test_module", ROOT / "slots.py")
slots = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"models": models, "roulette": roulette, "clicker_api": api}):
    spec.loader.exec_module(slots)
slots.init_slots()


class SlotsTests(unittest.TestCase):
    def setUp(self):
        with Local() as db:
            db.query(slots.SlotsSpin).delete()
            db.query(slots.SlotsPool).delete()
            db.query(Point).delete()
            db.query(Settings).delete()
            db.add(slots.SlotsPool(id=1, cents=0, spins=0))
            db.add_all([Point(receiver_id=uid, amount=10000) for uid in (1, 2, 3)])
            db.commit()

    def play(self, uid=1, key="unique_request_0001", stake=100, ticket=0):
        with patch.dict(sys.modules, {"clicker_api": api}), patch.object(slots.secrets, "randbelow", return_value=ticket):
            return slots.play(uid, {"stake": stake, "request_key": key})

    def test_exact_probability_boundaries(self):
        cursor = 0
        for row in PAYTABLE:
            self.assertEqual(outcome(cursor)[0], row[0])
            self.assertEqual(outcome(cursor + row[1] - 1)[0], row[0])
            cursor += row[1]
        self.assertEqual(cursor, TICKETS)
        self.assertEqual(PAYTABLE[-1][1], 50)
        self.assertAlmostEqual(nominal_rtp(), 104.495)

    def test_independent_random_draw_not_twenty_thousand_counter(self):
        with Local() as db:
            db.get(slots.SlotsPool, 1).spins = 19999
            db.commit()
        result = self.play(ticket=0)
        self.assertEqual(result["won"], 0)
        self.assertEqual(result["jackpot"], 100)

    def test_shared_wallet_and_pool(self):
        r = self.play(stake=500)
        self.assertEqual((r["balance"], r["jackpot"], r["won"]), (9500, 500, 0))

    def test_partial_refund_is_not_profit(self):
        r = self.play(ticket=239950, stake=101)
        self.assertEqual((r["won"], r["net"], r["balance"]), (50, -51, 9949))

    def test_replay_never_debits_twice(self):
        a = self.play(stake=1000)
        b = self.play(stake=1000, ticket=999999)
        self.assertEqual(a["id"], b["id"])
        self.assertTrue(b["replayed"])
        with Local() as db:
            self.assertEqual(db.query(slots.SlotsSpin).count(), 1)
            self.assertEqual(wallet(db, 1), 9000)
            self.assertEqual(db.get(slots.SlotsPool, 1).cents, 100000)

    def test_jackpot_resets_only_paid_whole_e_and_preserves_fraction(self):
        with Local() as db:
            db.get(slots.SlotsPool, 1).cents = 12345
            db.commit()
        r = self.play(stake=100, ticket=999999)
        self.assertEqual(r["won"], 121)
        with Local() as db:
            self.assertEqual(db.get(slots.SlotsPool, 1).cents, 245)
            self.assertEqual(wallet(db, 1), 10021)

    def test_every_paid_outcome_credits_authoritative_wallet(self):
        cursor = 0
        for row in PAYTABLE:
            if row[0] != "jackpot":
                key = "test_payment_" + row[0].ljust(10, "0")
                with self.subTest(outcome=row[0]):
                    with Local() as db:
                        before = wallet(db, 1)
                    r = self.play(key=key, stake=100, ticket=cursor)
                    expected = 100 * row[2] // 10000
                    self.assertEqual(r["won"], expected)
                    self.assertEqual(r["net"], expected - 100)
                    with Local() as db:
                        self.assertEqual(wallet(db, 1), before - 100 + expected)
                        self.assertEqual(db.query(slots.SlotsSpin).filter_by(request_key=key).one().won, expected)
            cursor += row[1]

    def test_only_full_losses_replenish_jackpot(self):
        self.play(key="loss_deposit_0001", stake=100, ticket=0)
        self.play(key="half_deposit_0001", stake=100, ticket=239950)
        self.play(key="even_deposit_0001", stake=100, ticket=589950)
        self.play(key="win_deposit_00001", stake=100, ticket=839950)
        with Local() as db:
            self.assertEqual(db.get(slots.SlotsPool, 1).cents, 10000)

    def test_jackpot_retains_one_percent_and_regular_wins_have_no_fee(self):
        with Local() as db:
            db.get(slots.SlotsPool, 1).cents = 1000000
            db.commit()
        r = self.play(stake=100, ticket=999999)
        self.assertEqual(r["jackpot_gross"], 10000)
        self.assertEqual(r["won"], 9900)
        self.assertEqual(r["jackpot_retained"], 100)
        self.assertEqual(r["symbols"], ["SCM", "SCM", "SCM"])
        with Local() as db:
            self.assertEqual(db.get(slots.SlotsPool, 1).cents, 10000)
        regular = self.play(key="regular_fee_00001", stake=100, ticket=839950)
        self.assertEqual(regular["won"], 200)

    def test_no_balance_no_charge(self):
        with self.assertRaises(ValueError):
            self.play(stake=10001)
        with Local() as db:
            self.assertEqual(wallet(db, 1), 10000)
            self.assertEqual(db.get(slots.SlotsPool, 1).cents, 0)

    def test_gate_and_enable_disable(self):
        with self.assertRaises(PermissionError):
            self.play(uid=2)
        slots.set_public(True)
        self.play(uid=2)
        slots.set_public(False)
        # Existing receipt is readable without another debit even after closing.
        self.assertTrue(self.play(uid=2)["replayed"])
        with self.assertRaises(PermissionError):
            self.play(uid=2, key="different_key_0002")

    def test_legacy_daily_limit_is_ignored_and_replay_stays_idempotent(self):
        with Local() as db:
            db.add(Settings(key=slots.CONFIG, value=json.dumps({**slots.DEFAULT, "daily_limit": 1})))
            db.commit()
        for i in range(205):
            self.play(key="unlimited_key_"+str(i).zfill(5),ticket=589950)
        replay=self.play(key="unlimited_key_00204")
        self.assertTrue(replay['replayed'])
        with Local() as db:
            self.assertEqual(db.query(slots.SlotsSpin).count(),205)
            self.assertEqual(wallet(db,1),10000)
            self.assertEqual(slots.config(db)['daily_limit'],0)

    def test_two_lines_charge_total_and_only_paid_rows_credit(self):
        with patch.dict(sys.modules,{"clicker_api":api}),patch.object(slots.secrets,"randbelow",side_effect=[0,839950]):
            r=slots.play(1,{"stake":100,"lines":2,"request_key":"two_line_request_0001"})
        self.assertEqual((r['stake'],r['line_stake'],r['lines']),(200,100,2))
        self.assertEqual((r['won'],r['net'],r['balance'],r['jackpot']),(200,0,10000,100))
        self.assertEqual([l['row_index'] for l in r['line_results']],[1,0])
        self.assertEqual(r['grid'][0],['🔔']*3)
        self.assertEqual(r['grid'][2],['🔔','🍋','🍒'])
        with Local() as db:
            self.assertEqual(db.query(slots.SlotsSpin).one().stake,200)
            self.assertEqual(wallet(db,1),10000)

    def test_three_lines_sum_wins_and_keep_scm_exclusive_distinct(self):
        with patch.dict(sys.modules,{"clicker_api":api}),patch.object(slots.secrets,"randbelow",side_effect=[239950,839950,989950]):
            r=slots.play(1,{"stake":100,"lines":3,"request_key":"three_line_request_001"})
        self.assertEqual((r['stake'],r['won'],r['net'],r['balance']),(300,750,450,10450))
        self.assertEqual(r['grid'][2],['SCM★']*3)
        self.assertEqual(PAYTABLE[-1][4],('SCM','SCM','SCM'))
        self.assertFalse(any('7' in row[4] for row in PAYTABLE))

    def test_jackpot_on_one_row_and_losses_on_another_share_one_pool(self):
        with Local() as db:
            db.get(slots.SlotsPool,1).cents=1000000;db.commit()
        with patch.dict(sys.modules,{"clicker_api":api}),patch.object(slots.secrets,"randbelow",side_effect=[0,999999,839950]):
            r=slots.play(1,{"stake":100,"lines":3,"request_key":"shared_pool_lines_001"})
        self.assertEqual((r['stake'],r['won'],r['balance']),(300,10199,19899))
        self.assertEqual((r['jackpot_gross'],r['jackpot'],r['jackpot_retained']),(10100,101,101))
        self.assertEqual(r['grid'][0],['SCM']*3)
        self.assertEqual(r['grid'][1],['🍋','🍒','🔔'])

    def test_line_count_must_be_integer_one_to_three(self):
        for lines in (True,False,0,4,-1,1.5,'2',None):
            with self.subTest(lines=lines),patch.dict(sys.modules,{"clicker_api":api}),self.assertRaises(ValueError):
                slots.play(1,{"stake":100,"lines":lines,"request_key":"invalid_line_count_001"})
        with Local() as db:
            self.assertEqual(wallet(db,1),10000)
            self.assertEqual(db.query(slots.SlotsSpin).count(),0)

    def test_multiline_insufficient_total_balance_never_charges(self):
        with patch.dict(sys.modules,{"clicker_api":api}),self.assertRaises(ValueError):
            slots.play(1,{"stake":5000,"lines":3,"request_key":"insufficient_lines_001"})
        with Local() as db:
            self.assertEqual(wallet(db,1),10000)
            self.assertEqual(db.query(slots.SlotsSpin).count(),0)

    def test_multiline_replay_is_one_receipt_and_one_debit(self):
        with patch.dict(sys.modules,{"clicker_api":api}),patch.object(slots.secrets,"randbelow",return_value=0):
            data={"stake":500,"lines":3,"request_key":"multiline_replay_0001"}
            a=slots.play(1,data);b=slots.play(1,data)
        self.assertEqual((a['id'],b['id']),(a['id'],a['id']))
        self.assertTrue(b['replayed'])
        self.assertEqual(b['balance'],8500)
        self.assertEqual(len(b['line_results']),3)
        with Local() as db:
            self.assertEqual(db.query(slots.SlotsSpin).count(),1)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,150000)

    def test_multiline_all_in_cannot_overdraw_under_concurrency(self):
        def run(n):
            try:return slots.play(1,{"stake":5000,"lines":2,"request_key":"multi_all_in_"+str(n).zfill(5)})
            except ValueError:return None
        with patch.dict(sys.modules,{"clicker_api":api}),patch.object(slots.secrets,"randbelow",return_value=0):
            with ThreadPoolExecutor(max_workers=2) as pool:rows=list(pool.map(run,range(2)))
        self.assertEqual(sum(r is not None for r in rows),1)
        with Local() as db:self.assertEqual(wallet(db,1),0)

    def test_invalid_stakes(self):
        for stake in (True, 0, 1, 99, -1, 0.5, "100", 10**12+1):
            with self.subTest(stake=stake), self.assertRaises(ValueError):
                self.play(stake=stake)

    def test_rollback_on_award_failure(self):
        def failing(_, uid, amount, **kw):
            if amount > 0:
                raise RuntimeError("Injected failure")
            delta(_, uid, amount, **kw)
        with patch.object(api, "core_delta", failing):
            with self.assertRaises(RuntimeError):
                self.play(ticket=850000)
        with Local() as db:
            self.assertEqual(wallet(db, 1), 10000)
            self.assertEqual(db.get(slots.SlotsPool, 1).cents, 0)
            self.assertEqual(db.query(slots.SlotsSpin).count(), 0)

    def test_concurrent_same_request(self):
        with patch.dict(sys.modules, {"clicker_api": api}), patch.object(slots.secrets, "randbelow", return_value=0):
            with ThreadPoolExecutor(max_workers=2) as pool:
                rows = list(pool.map(lambda _: slots.play(1, {"stake": 1000, "request_key": "concurrent_key_0001"}), range(2)))
        self.assertEqual(rows[0]["id"], rows[1]["id"])
        with Local() as db:
            self.assertEqual(wallet(db, 1), 9000)
            self.assertEqual(db.get(slots.SlotsPool, 1).spins, 1)

    def test_all_in_cannot_overspend_concurrently(self):
        def run(n):
            try:
                return slots.play(1, {"stake": 10000, "request_key": "different_key_" + str(n).zfill(4)})
            except ValueError:
                return None
        with patch.dict(sys.modules, {"clicker_api": api}), patch.object(slots.secrets, "randbelow", return_value=0):
            with ThreadPoolExecutor(max_workers=2) as pool:
                rows = list(pool.map(run, range(2)))
        self.assertEqual(sum(r is not None for r in rows), 1)
        with Local() as db:
            self.assertEqual(wallet(db, 1), 0)

    def test_admin_endpoint_requires_super(self):
        class Request:
            uid = 2
        with patch.dict(sys.modules, {"clicker_api": api}):
            response = asyncio.run(slots.admin_save(Request()))
        self.assertEqual(response.status, 403)

    def test_game_settings_cannot_enable_public_access(self):
        class Request:
            uid = 1
            async def json(self):
                return {"enabled": True, "config": {"stakes": [100, 500], "daily_limit": 100}}
        with patch.dict(sys.modules, {"clicker_api": api}):
            response = asyncio.run(slots.admin_save(Request()))
        self.assertEqual(response.status, 200)
        with Local() as db:
            self.assertFalse(slots.public_enabled(db))
            self.assertEqual(slots.config(db)["daily_limit"], 0)

    def test_regular_player_state_has_no_odds_or_rtp(self):
        slots.set_public(True)
        class Request:
            uid = 2
        with patch.dict(sys.modules, {"clicker_api": api, "models": models}):
            response = asyncio.run(slots.state(Request()))
        data = json.loads(response.text)
        self.assertEqual(data["paytable"], [])
        self.assertIsNone(data["rtp"])
        self.assertFalse(data["is_super"])
        self.assertNotIn("pool_percent", data["config"])

    def test_routes_install(self):
        app = web.Application()
        with patch.dict(sys.modules, {"clicker_api": api}):
            slots.install_routes(app)
        paths = {r.resource.canonical for r in app.router.routes()}
        self.assertTrue({"/slots", "/api/slots/state", "/api/slots/spin", "/api/slots/admin"} <= paths)


if __name__ == "__main__":
    unittest.main()

