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
from slots_math import (PAYTABLE, TICKETS, REELS, REEL_SIZE, MATH_VERSION,
                        SYMBOL_COUNTS, evaluate_line, draw_spin, outcome,
                        payout, nominal_rtp, base_rtp)
from collections import Counter
from itertools import product
from fractions import Fraction

tmp = tempfile.TemporaryDirectory()
engine = create_engine("sqlite:///" + tmp.name + "/slots.db", connect_args={"check_same_thread": False, "timeout": 15})
Local = sessionmaker(bind=engine)
Base = declarative_base()


class Settings(Base):
    __tablename__ = "settings"
    id = Column(Integer, primary_key=True)
    key = Column(String, unique=True)
    value = Column(String)


class BotUserBlock(Base):
    __tablename__ = "bot_user_blocks"
    user_id = Column(BigInteger, primary_key=True)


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
from party_android_recovery_barrier import BARRIERS, freeze_writes
BARRIERS.metadata.create_all(engine)


def wallet(db, uid):
    return int(db.query(func.coalesce(func.sum(Point.amount), 0)).filter_by(receiver_id=uid).scalar())


def lock_wallet(db, uid):
    if not db.connection().connection.driver_connection.in_transaction:
        db.execute(text("BEGIN IMMEDIATE"))
    return wallet(db, uid)


def delta(_, uid, amount, **kwargs):
    kwargs["bot_db"].add(Point(receiver_id=uid, amount=amount))


models = types.ModuleType("models")
models.SessionLocal, models.engine, models.Settings = Local, engine, Settings
models.NicknameRegistry = NicknameRegistry
models.BotUserBlock = BotUserBlock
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


LINE_SYMBOLS = {
    "loss": ["🍋","🍒","🔔"], "cherry_one": ["🍒","🍋","🍒"],
    "cherry_two": ["🍒","🍒","🍋"], "cherry_three": ["🍒"]*3,
    "lemon": ["🍋"]*3, "bell": ["🔔"]*3, "diamond": ["💎"]*3,
    "exclusive": ["SCM★"]*3, "jackpot": ["SCM"]*3,
}
LOSS_GRID = [LINE_SYMBOLS["loss"][:] for _ in range(3)]


class ReelMathTests(unittest.TestCase):
    def test_exact_64_stop_reel_composition_and_wrap(self):
        for reel in REELS:
            self.assertEqual(len(reel),64)
            self.assertEqual(Counter(reel),SYMBOL_COUNTS)
        grid=draw_spin([0,63,4])
        self.assertEqual(grid[0],[REELS[0][-1],REELS[1][62],REELS[2][3]])
        self.assertEqual(grid[1],[REELS[0][0],REELS[1][63],REELS[2][4]])
        self.assertEqual(grid[2],[REELS[0][1],REELS[1][0],REELS[2][5]])

    def test_complete_262144_outcome_enumeration_and_rtp(self):
        counts=Counter();gross=0
        for symbols in product(*REELS):
            row=evaluate_line(symbols);counts[row[0]]+=1;gross+=row[2]
        self.assertEqual(counts,{r[0]:r[1] for r in PAYTABLE})
        self.assertEqual(sum(counts.values()),262144)
        self.assertEqual(counts['cherry_three'],512)
        self.assertEqual(counts['cherry_two'],3584)
        self.assertEqual(counts['cherry_one'],28672)
        self.assertEqual(counts['jackpot'],8)
        self.assertEqual(Fraction(gross,TICKETS*10000)*100,base_rtp())
        self.assertEqual(float(base_rtp()),91.998291015625)
        self.assertEqual(nominal_rtp(),95.998291015625)

    def test_every_visible_row_has_identical_exact_marginal_return(self):
        # A circular shift is a bijection, so above/centre/below share the
        # same strip weights. This holds even though rows are correlated.
        for offset in (-1,0,1):
            for reel in REELS:
                self.assertEqual(Counter(reel[(i+offset)%64] for i in range(64)),SYMBOL_COUNTS)
        self.assertEqual(sum(r[1] for r in PAYTABLE),TICKETS)

    def test_left_to_right_cherries_use_highest_prize_only(self):
        for symbols,expected in [(['🍒','🍋','🍒'],1),(['🍒','🔔','💎'],1),
                                 (['🍒','🍒','🍋'],5),(['🍒']*3,20),
                                 (['🍋','🍒','🍒'],0),(['🍋','🍋','🍒'],0)]:
            with self.subTest(symbols=symbols):
                row=evaluate_line(symbols)
                self.assertEqual(payout(100,row,0),expected*100)
                self.assertEqual(row[4],tuple(symbols))

    def test_triple_multipliers_and_jackpot(self):
        for symbol,mult in [('🍋',4),('🔔',10),('🍒',20),('💎',40),('SCM★',150)]:
            self.assertEqual(payout(101,evaluate_line([symbol]*3),0),101*mult)
        self.assertEqual(evaluate_line(['SCM']*3)[0],'jackpot')
        self.assertEqual(payout(100,evaluate_line(['SCM']*3),1000000),9900)

    def test_ticket_decodes_actual_reels_not_preselected_winning_rows(self):
        for stops in ([0,0,0],[63,63,63],[1,20,42]):
            t=stops[0]*4096+stops[1]*64+stops[2]
            self.assertEqual(outcome(t),evaluate_line(draw_spin(stops)[1]))
        for bad in (True,-1,TICKETS,1.1,'2'):
            with self.assertRaises(ValueError):outcome(bad)
        for stops in ([True,0,0],[64,0,0],[0,0],[-1,2,3]):
            with self.assertRaises(ValueError):draw_spin(stops)


class SlotsTests(unittest.TestCase):
    def setUp(self):
        with Local() as db:
            db.query(slots.SlotsSpin).delete();db.query(slots.SlotsPool).delete()
            db.query(Point).delete();db.query(Settings).delete();db.query(BotUserBlock).delete()
            db.execute(BARRIERS.delete())
            db.add(slots.SlotsPool(id=1,cents=0,spins=0))
            db.add_all([Point(receiver_id=uid,amount=10000) for uid in (1,2,3)])
            db.commit()

    def play(self,uid=1,key='unique_request_0001',stake=100,kind='loss',lines=1,grid=None):
        grid=grid or [LINE_SYMBOLS['loss'][:],LINE_SYMBOLS[kind][:],LINE_SYMBOLS['loss'][:]]
        with patch.dict(sys.modules,{'clicker_api':api}),patch.object(slots,'draw_spin',return_value=grid),patch.object(slots.secrets,'randbelow',return_value=0):
            return slots.play(uid,{'stake':stake,'lines':lines,'request_key':key})

    def test_real_spin_draws_only_three_independent_64_stop_positions(self):
        with patch.dict(sys.modules,{'clicker_api':api}),patch.object(slots.secrets,'randbelow',side_effect=[11,27,63]) as rng:
            r=slots.play(1,{'stake':100,'lines':3,'request_key':'real_reels_request_01'})
        self.assertEqual(rng.call_count,3)
        self.assertEqual([c.args for c in rng.call_args_list],[(64,)]*3)
        self.assertEqual(r['grid'],draw_spin([11,27,63]))
        self.assertEqual(r['reel_stops'],[11,27,63])
        self.assertEqual(r['math_version'],MATH_VERSION)
        self.assertEqual(r['won'],sum(payout(100,evaluate_line(row),0) for row in r['grid']))

    def test_sanctions_prevent_spin_even_for_staff(self):
        with Local() as db:
            db.add(Settings(key="manual_sanction_pending:1", value="1"))
            db.commit()
        with self.assertRaises(PermissionError):
            self.play()
        with Local() as db:
            self.assertEqual(wallet(db,1),10000)
            self.assertEqual(db.query(slots.SlotsSpin).count(),0)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,0)

    def test_shared_wallet_and_four_percent_pool(self):
        r=self.play(stake=500)
        self.assertEqual((r['balance'],r['jackpot'],r['won']),(9500,20,0))
        self.assertEqual(r['jackpot_contribution_cents'],2000)

    def test_cherry_lemon_cherry_returns_line_stake(self):
        r=self.play(stake=101,kind='cherry_one')
        self.assertEqual((r['won'],r['net'],r['balance']),(101,0,10000))
        self.assertEqual(r['line_results'][0]['symbols'],['🍒','🍋','🍒'])

    def test_every_regular_outcome_credits_authoritative_wallet_without_fee(self):
        for kind,symbols in LINE_SYMBOLS.items():
            if kind=='jackpot':continue
            with self.subTest(kind=kind),Local() as db:before=wallet(db,1)
            r=self.play(key='payment_'+kind.ljust(16,'0'),stake=101,kind=kind)
            expected=payout(101,evaluate_line(symbols),0)
            self.assertEqual(r['won'],expected)
            self.assertEqual(r['net'],expected-101)
            with Local() as db:self.assertEqual(wallet(db,1),before-101+expected)

    def test_contribution_from_every_stake_including_all_winning_lines(self):
        for i,kind in enumerate(('loss','cherry_one','cherry_two','cherry_three','lemon','bell','diamond','exclusive')):
            self.play(key='pool_each_spin_'+str(i).zfill(5),stake=100,kind=kind)
        with Local() as db:self.assertEqual(db.get(slots.SlotsPool,1).cents,3200)

    def test_replay_never_debits_or_contributes_twice(self):
        a=self.play(stake=1000);b=self.play(stake=1000,kind='jackpot')
        self.assertEqual(a['id'],b['id']);self.assertTrue(b['replayed'])
        with Local() as db:
            self.assertEqual(db.query(slots.SlotsSpin).count(),1)
            self.assertEqual(wallet(db,1),9000)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,4000)

    def test_legacy_receipt_replays_its_original_math_and_payout(self):
        old={'stake':100,'won':50,'net':-50,'balance':9950,'outcome':'half','symbols':['🍒','🍒','🍋']}
        with Local() as db:
            db.add(slots.SlotsSpin(user_id=1,request_key='legacy_receipt_0001',stake=100,won=50,result=json.dumps(old)))
            db.commit()
        r=self.play(key='legacy_receipt_0001',kind='jackpot')
        self.assertTrue(r['replayed']);self.assertEqual(r['won'],50)
        self.assertEqual(r['balance'],10000)
        with Local() as db:self.assertEqual(db.get(slots.SlotsPool,1).cents,0)

    def test_jackpot_adds_current_contribution_retains_one_percent_and_fraction(self):
        with Local() as db:db.get(slots.SlotsPool,1).cents=12345;db.commit()
        r=self.play(stake=101,kind='jackpot')
        self.assertEqual((r['jackpot_gross'],r['won'],r['balance']),(127,126,10025))
        with Local() as db:self.assertEqual(db.get(slots.SlotsPool,1).cents,149)

    def test_seeded_jackpot_not_reset_on_upgrade_and_regular_wins_no_fee(self):
        with Local() as db:db.get(slots.SlotsPool,1).cents=1000000;db.commit()
        slots.init_slots()
        r=self.play(kind='jackpot')
        self.assertEqual((r['jackpot_gross'],r['won'],r['jackpot_retained']),(10004,9903,101))
        self.assertEqual(self.play(key='regular_no_fee_0001',kind='bell')['won'],1000)

    def test_three_cherry_lines_at_100_pay_6000_and_net_5700(self):
        r=self.play(stake=100,lines=3,grid=[['🍒']*3 for _ in range(3)])
        self.assertEqual((r['stake'],r['won'],r['net'],r['balance']),(300,6000,5700,15700))
        self.assertEqual([l['won'] for l in r['line_results']],[2000]*3)
        with Local() as db:self.assertEqual(wallet(db,1),15700)

    def test_two_lines_do_not_award_unpaid_bottom_jackpot(self):
        r=self.play(lines=2,grid=[['🔔']*3,LINE_SYMBOLS['cherry_one'],['SCM']*3])
        self.assertEqual((r['stake'],r['won'],r['net'],r['balance']),(200,1100,900,10900))
        self.assertEqual([l['row_index'] for l in r['line_results']],[1,0])
        self.assertEqual(r['jackpot'],8)
        self.assertEqual(r['grid'][2],['SCM']*3)

    def test_three_distinct_regular_wins_sum_without_overlap(self):
        r=self.play(lines=3,grid=[['💎']*3,LINE_SYMBOLS['cherry_two'],['SCM★']*3])
        self.assertEqual((r['won'],r['net'],r['balance']),(19500,19200,29200))

    def test_jackpot_and_regular_lines_share_one_atomic_pool(self):
        with Local() as db:db.get(slots.SlotsPool,1).cents=1000000;db.commit()
        r=self.play(lines=3,grid=[['SCM']*3,LINE_SYMBOLS['loss'],['🔔']*3])
        self.assertEqual((r['stake'],r['won'],r['balance']),(300,10911,20611))
        self.assertEqual((r['jackpot_gross'],r['jackpot_retained']),(10012,101))

    def test_invalid_lines_and_insufficient_total_never_charge(self):
        for lines in (True,False,0,4,-1,1.5,'2',None):
            with self.subTest(lines=lines),self.assertRaises(ValueError):self.play(lines=lines)
        with self.assertRaises(ValueError):self.play(stake=5000,lines=3)
        with Local() as db:
            self.assertEqual(wallet(db,1),10000);self.assertEqual(db.query(slots.SlotsSpin).count(),0)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,0)

    def test_invalid_stakes(self):
        for stake in (True,0,1,99,-1,.5,'100',10**12+1):
            with self.subTest(stake=stake),self.assertRaises(ValueError):self.play(stake=stake)

    def test_invalid_keys(self):
        for key in ('short',None,'a'*81,'bad key with spaces'):
            with self.subTest(key=key),self.assertRaises(ValueError):self.play(key=key)

    def test_gate_and_enable_disable(self):
        with self.assertRaises(PermissionError):self.play(uid=2)
        slots.set_public(True);self.play(uid=2);slots.set_public(False)
        self.assertTrue(self.play(uid=2)['replayed'])
        with self.assertRaises(PermissionError):self.play(uid=2,key='different_key_0002')

    def test_registration_gate(self):
        with patch.object(slots,'registered_for_roulette',return_value=False),self.assertRaises(PermissionError):self.play()
        with Local() as db:self.assertEqual(wallet(db,1),10000)

    def test_legacy_daily_cap_ignored(self):
        with Local() as db:db.add(Settings(key=slots.CONFIG,value=json.dumps({**slots.DEFAULT,'daily_limit':1})));db.commit()
        for i in range(205):self.play(key='unlimited_key_'+str(i).zfill(5),kind='cherry_one')
        self.assertTrue(self.play(key='unlimited_key_00204')['replayed'])
        with Local() as db:
            self.assertEqual(wallet(db,1),10000);self.assertEqual(db.query(slots.SlotsSpin).count(),205)
            self.assertEqual(slots.config(db)['daily_limit'],0)

    def test_frozen_player_cannot_spin_or_change_jackpot(self):
        from party_android_recovery_barrier import WriteBarrierError
        with engine.begin() as conn:
            freeze_writes(conn, 'a'*32, 1, 909)
        with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
            self.play(uid=1, key='frozen_spin_00000001')
        with Local() as db:
            self.assertEqual(wallet(db,1),10000)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,0)
            self.assertEqual(db.query(slots.SlotsSpin).count(),0)

    def test_failure_rolls_back_debit_and_pool(self):
        def fail(_,uid,amount,**kw):
            if amount>0:raise RuntimeError('Injected failure')
            delta(_,uid,amount,**kw)
        with patch.object(api,'core_delta',fail),self.assertRaises(RuntimeError):self.play(kind='bell')
        with Local() as db:
            self.assertEqual(wallet(db,1),10000);self.assertEqual(db.get(slots.SlotsPool,1).cents,0)
            self.assertEqual(db.query(slots.SlotsSpin).count(),0)

    def test_concurrent_same_key_is_once(self):
        with patch.dict(sys.modules,{'clicker_api':api}),patch.object(slots,'draw_spin',return_value=LOSS_GRID):
            with ThreadPoolExecutor(max_workers=2) as pool:
                rows=list(pool.map(lambda _:slots.play(1,{'stake':1000,'request_key':'concurrent_key_0001'}),range(2)))
        self.assertEqual(rows[0]['id'],rows[1]['id'])
        with Local() as db:self.assertEqual(wallet(db,1),9000);self.assertEqual(db.get(slots.SlotsPool,1).cents,4000)

    def test_multiline_all_in_concurrent_cannot_overspend(self):
        def run(n):
            try:return slots.play(1,{'stake':5000,'lines':2,'request_key':'multi_all_in_'+str(n).zfill(5)})
            except ValueError:return None
        with patch.dict(sys.modules,{'clicker_api':api}),patch.object(slots,'draw_spin',return_value=LOSS_GRID):
            with ThreadPoolExecutor(max_workers=2) as pool:rows=list(pool.map(run,range(2)))
        self.assertEqual(sum(r is not None for r in rows),1)
        with Local() as db:self.assertEqual(wallet(db,1),0);self.assertEqual(db.get(slots.SlotsPool,1).cents,40000)

    def test_multiline_replay_contributes_only_once(self):
        a=self.play(stake=500,lines=3);b=self.play(stake=500,lines=3)
        self.assertEqual(a['id'],b['id']);self.assertTrue(b['replayed'])
        with Local() as db:self.assertEqual(wallet(db,1),8500);self.assertEqual(db.get(slots.SlotsPool,1).cents,6000)

    def test_admin_endpoint_super_only_and_no_public_toggle(self):
        class Request:
            uid=2
        with patch.dict(sys.modules,{'clicker_api':api}):r=asyncio.run(slots.admin_save(Request()))
        self.assertEqual(r.status,403)
        class SuperRequest:
            uid=1
            async def json(self):return {'enabled':True,'config':{'stakes':[100,500],'daily_limit':100}}
        with patch.dict(sys.modules,{'clicker_api':api}):r=asyncio.run(slots.admin_save(SuperRequest()))
        self.assertEqual(r.status,200)
        with Local() as db:self.assertFalse(slots.public_enabled(db));self.assertEqual(slots.config(db)['daily_limit'],0)

    def test_public_paytable_has_multipliers_without_admin_odds(self):
        slots.set_public(True)
        class Request:uid=2
        with patch.dict(sys.modules,{'clicker_api':api,'models':models}):r=asyncio.run(slots.state(Request()))
        data=json.loads(r.text)
        self.assertEqual(data['paytable'],[]);self.assertIsNone(data['rtp'])
        self.assertFalse(data['is_super']);self.assertEqual(data['math_version'],MATH_VERSION)
        self.assertEqual(data['jackpot_contribution_percent'],4)
        self.assertTrue(all('chance' not in r for r in data['payout_table']))
        self.assertEqual(next(r for r in data['payout_table'] if r['id']=='cherry_three')['multiplier'],20)

    def get_state(self,uid=1):
        class Request:pass
        req=Request();req.uid=uid
        with patch.dict(sys.modules,{'clicker_api':api,'models':models}):return json.loads(asyncio.run(slots.state(req)).text)

    def test_clear_recent_hides_shared_feed_preserves_wallet_pool_history_and_receipts(self):
        first=self.play(key='recent_win_first_0001',kind='bell')
        second=self.play(key='recent_win_second_001',kind='lemon')
        before=self.get_state()
        self.assertEqual(len(before['recent']),2)
        self.assertTrue(before['can_clear_recent'])
        slots.clear_recent_for(1)
        after=self.get_state()
        self.assertEqual(after['recent'],[])
        self.assertEqual(after['balance'],before['balance'])
        self.assertEqual(after['jackpot'],before['jackpot'])
        self.assertEqual(after['history'],before['history'])
        replay=self.play(key='recent_win_second_001',kind='jackpot')
        self.assertTrue(replay['replayed']);self.assertEqual(replay['id'],second['id'])
        self.assertEqual(self.get_state()['recent'],[])
        fresh=self.play(key='recent_win_fresh_0001',kind='bell')
        feed=self.get_state()['recent']
        self.assertEqual(len(feed),1);self.assertEqual(feed[0]['won'],fresh['won'])
        with Local() as db:self.assertEqual(db.query(slots.SlotsSpin).count(),3)

    def test_ordinary_player_cannot_clear_even_if_public_game_is_open(self):
        slots.set_public(True);self.play(kind='bell')
        class Request:uid=2
        with patch.dict(sys.modules,{'clicker_api':api}):r=asyncio.run(slots.clear_recent(Request()))
        self.assertEqual(r.status,403)
        self.assertFalse(self.get_state(2)['can_clear_recent'])
        self.assertEqual(len(self.get_state()['recent']),1)
        with Local() as db:self.assertIsNone(db.query(Settings).filter_by(key=slots.RECENT_CUTOFF).first())

    def test_regular_admin_can_clear_without_super_permissions(self):
        self.play(kind='bell')
        with patch.object(slots,'is_admin',side_effect=lambda db,uid:uid in (1,2)):
            self.assertTrue(self.get_state(2)['can_clear_recent'])
            self.assertFalse(self.get_state(2)['is_super'])
            slots.clear_recent_for(2)
        self.assertEqual(self.get_state()['recent'],[])

    def test_clear_empty_feed_is_idempotent(self):
        slots.clear_recent_for(1);slots.clear_recent_for(1)
        self.assertEqual(self.get_state()['recent'],[])
        with Local() as db:
            self.assertEqual(wallet(db,1),10000)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,0)
            self.assertEqual(db.query(slots.SlotsSpin).count(),0)

    def test_concurrent_clear_and_win_do_not_lose_money_or_delete_receipts(self):
        self.play(key='recent_before_race_01',kind='bell')
        grid=[LINE_SYMBOLS['loss'],LINE_SYMBOLS['bell'],LINE_SYMBOLS['loss']]
        with patch.dict(sys.modules,{'clicker_api':api}),patch.object(slots,'draw_spin',return_value=grid):
            with ThreadPoolExecutor(max_workers=2) as pool:
                clear=pool.submit(slots.clear_recent_for,1)
                spin=pool.submit(slots.play,1,{'stake':100,'request_key':'recent_during_race_01'})
                cutoff=clear.result();result=spin.result()
        self.assertEqual(len(self.get_state()['recent']),int(result['id']>cutoff))
        with Local() as db:
            self.assertEqual(wallet(db,1),11800)
            self.assertEqual(db.get(slots.SlotsPool,1).cents,800)
            self.assertEqual(db.query(slots.SlotsSpin).count(),2)

    def test_routes_install_audio_and_game(self):
        app=web.Application()
        with patch.dict(sys.modules,{'clicker_api':api}):slots.install_routes(app)
        paths={r.resource.canonical for r in app.router.routes()}
        self.assertTrue({'/casino','/casino-catalog.png','/slots','/api/slots/state','/api/slots/spin','/api/slots/admin','/slots-reel.mp3','/slots-jackpot.mp3','/api/slots/recent/clear'}<=paths)


if __name__=='__main__':unittest.main()

