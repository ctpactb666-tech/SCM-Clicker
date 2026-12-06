"""SQLite transaction/concurrency tests of the real persistent poker service."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from sqlalchemy import create_engine, Column, Integer, BigInteger, String, func
from sqlalchemy.orm import declarative_base, sessionmaker
from aiohttp import web
import poker_engine as game

BASE = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory()
engine = create_engine('sqlite:///' + TEMP.name + '/poker.db', connect_args={'check_same_thread': False, 'timeout': 20})
Session = sessionmaker(bind=engine)
Base = declarative_base()


class Point(Base):
    __tablename__ = 'points'
    id = Column(Integer, primary_key=True)
    receiver_id = Column(BigInteger)
    amount = Column(BigInteger)


class Nick(Base):
    __tablename__ = 'nicknames'
    user_id = Column(BigInteger, primary_key=True)
    game_nickname = Column(String)


class BotUserBlock(Base):
    __tablename__ = 'bot_user_blocks'
    user_id = Column(BigInteger, primary_key=True)


class Settings(Base):
    __tablename__ = 'settings'
    key = Column(String, primary_key=True)
    value = Column(String)


def wallet(db, uid): return int(db.query(func.coalesce(func.sum(Point.amount), 0)).filter_by(receiver_id=uid).scalar())
def delta(_, uid, amount, **kw): kw['bot_db'].add(Point(receiver_id=uid, amount=amount))

models = types.ModuleType('models'); models.SessionLocal = Session; models.engine = engine; models.NicknameRegistry = Nick; models.Settings = Settings
models.BotUserBlock = BotUserBlock
roulette = types.ModuleType('roulette'); roulette._wallet_read = wallet; roulette._principal = lambda req: req.uid
roulette.is_super = lambda uid: uid == 1; roulette.registered_for_roulette = lambda db, uid: True
slots = types.ModuleType('slots'); slots.allowed = lambda db, uid: True; slots.public_enabled = lambda db: True
api = types.ModuleType('clicker_api'); api.core_delta = delta; api.j = lambda value, status=200: web.json_response(value, status=status)
STUBS = {'models': models, 'roulette': roulette, 'slots': slots, 'clicker_api': api}
spec = importlib.util.spec_from_file_location('_transaction_poker', BASE / 'poker.py')
poker = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, STUBS): spec.loader.exec_module(poker)


def run(uid, data=None, now=1000):
    with patch.dict(sys.modules, STUBS): return poker.operate(uid, data, now)


def join(uid, seat, table=1, key=None, amount=1000):
    return {'request_key': key or ('join_' + str(uid) + '_' + str(seat)).ljust(20, '_'), 'action': 'join', 'table_id': table, 'seat': seat, 'amount': amount}


def action_for(result, uid, action, key='action_123456789012345', **extra):
    t = next(t for t in result['tables'] if t['id'] == result['own_table'])
    return {'action': action, 'table_id': t['id'], 'version': t['version'], 'hand_id': t['hand']['id'] if t['hand'] else None, 'request_key': key, **extra}


class Transactions(unittest.TestCase):
    def setUp(self):
        Base.metadata.drop_all(engine); poker.Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        from party_android_recovery_barrier import BARRIERS
        BARRIERS.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(BARRIERS.delete())
        poker.init_poker()
        with Session() as db:
            for uid in range(1, 15):
                db.add(Point(receiver_id=uid, amount=10000)); db.add(Nick(user_id=uid, game_nickname='Игрок ' + str(uid)))
            db.commit()

    def total(self):
        with Session() as db:
            points = db.query(func.sum(Point.amount)).scalar()
            escrow = 0
            for row in db.query(poker.PokerTable):
                state = json.loads(row.state)
                escrow += sum(p['stack'] for p in state['seats'] if p)
                if state['hand']: escrow += sum(state['hand']['total'])
            return points + escrow

    def test_frozen_player_cannot_join_poker_or_spend_e(self):
        from party_android_recovery_barrier import freeze_writes,WriteBarrierError
        with engine.begin() as conn:
            freeze_writes(conn, 'b'*32, 2, 2002)
        with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
            run(2, join(2,0))
        with Session() as db:
            self.assertEqual(wallet(db,2),10000)
            self.assertFalse(any(json.loads(row.state)['seats'][0]
                                 for row in db.query(poker.PokerTable)))
        self.assertEqual(self.total(),140000)

    def test_frozen_player_cannot_update_presence_by_polling(self):
        from party_android_recovery_barrier import freeze_writes,WriteBarrierError
        run(2,join(2,0))
        with engine.begin() as conn:
            freeze_writes(conn,'d'*32,2,2002)
        with patch.dict(sys.modules, STUBS):
            with self.assertRaisesRegex(WriteBarrierError,'account_frozen'):
                poker.read_state(2, now=1100)
        with Session() as db:
            self.assertIsNone(db.query(poker.PokerPresence).filter_by(user_id=2).first())

    def test_action_returns_conflict_for_frozen_account(self):
        from party_android_recovery_barrier import freeze_writes
        with engine.begin() as conn:
            freeze_writes(conn,'e'*32,2,2002)
        class Request:
            uid=2
            async def json(self): return join(2,0)
        with patch.dict(sys.modules, STUBS):
            response=asyncio.run(poker.action(Request()))
        self.assertEqual(response.status,409)

    def test_pending_sanction_denies_join_and_poll(self):
        with Session() as db:
            db.add(Settings(key='manual_sanction_pending:3',value='1'))
            db.commit()
        with self.assertRaises(PermissionError):run(3,join(3,0))
        with self.assertRaises(PermissionError):poker.read_state(3,1000)
        with Session() as db:
            self.assertEqual(wallet(db,3),10000)

    def test_frozen_seated_player_stops_automatic_settlement_without_loss(self):
        from party_android_recovery_barrier import freeze_writes
        run(2,join(2,0))
        initial=self.total()
        with engine.begin() as conn:
            freeze_writes(conn,'c'*32,2,2002)
        with patch.dict(sys.modules, STUBS):
            self.assertTrue(poker.tick_tables())
        self.assertEqual(self.total(),initial)
        with Session() as db:
            state=json.loads(db.get(poker.PokerTable,1).state)
            self.assertEqual(state['seats'][0]['uid'],2)
            self.assertEqual(state['seats'][0]['stack'],1000)

    def test_frozen_table_does_not_block_other_tables(self):
        from party_android_recovery_barrier import freeze_writes,WriteBarrierError
        run(2,join(2,0))
        with engine.begin() as conn:
            freeze_writes(conn,'f'*32,2,2002)
        with self.assertRaisesRegex(WriteBarrierError,'account_frozen'):
            run(3,join(3,1,table=1))
        result=run(3,join(3,0,table=2,amount=4000))
        self.assertEqual(result['own_table'],2)
        with patch.dict(sys.modules, STUBS):
            self.assertTrue(poker.tick_tables())
        with Session() as db:
            self.assertEqual(json.loads(db.get(poker.PokerTable,1).state)['seats'][0]['stack'],1000)
        self.assertEqual(self.total(),140000)

    def test_idle_poker_worker_skips_lock_and_row_updates(self):
        # Empty tables must not hold the global poker/wallet transaction
        # every second; otherwise the bank API is unnecessarily delayed.
        with patch.object(poker, 'lock', side_effect=AssertionError('idle lock')):
            self.assertFalse(poker.tick_tables())
        run(2,join(2,0))
        with patch.dict(sys.modules, STUBS):
            self.assertTrue(poker.tick_tables())
        self.assertEqual(self.total(), 140000)

    def test_join_retry_and_cashout_exactly_once(self):
        ticket = join(2, 0); a = run(2, ticket); self.assertEqual(a['balance'], 9000)
        self.assertEqual(run(2, ticket)['balance'], 9000)
        leave = {'action':'leave','table_id':1,'request_key':'leave_123456789012345'}
        self.assertIsNone(run(2, leave)['own_table']); self.assertEqual(run(2, leave)['balance'],10000)
        self.assertEqual(self.total(),140000)

    def test_only_one_table_per_user_and_one_user_per_seat(self):
        run(2, join(2, 0))
        with self.assertRaises(ValueError): run(2, join(2, 0, table=2, amount=4000))
        with self.assertRaises(poker.Conflict): run(3, join(3, 0))
        self.assertEqual(self.total(), 140000)

    def test_concurrent_join_cannot_take_same_seat(self):
        # patch.dict is not used concurrently: module dependencies are held for the batch.
        with patch.dict(sys.modules, STUBS):
            def attempt(uid):
                try: return poker.operate(uid, join(uid, 0),1000)['own_table']
                except poker.Conflict: return None
            with ThreadPoolExecutor(max_workers=2) as pool: values=list(pool.map(attempt,[2,3]))
        self.assertEqual(values.count(1),1); self.assertEqual(self.total(),140000)

    def test_concurrent_same_ticket_debits_once(self):
        with patch.dict(sys.modules, STUBS):
            def attempt(_):return poker.operate(2,join(2,0),1000)['balance']
            with ThreadPoolExecutor(max_workers=3) as pool:self.assertEqual(list(pool.map(attempt,range(3))),[9000]*3)
        self.assertEqual(self.total(),140000)

    def test_failed_wallet_credit_rolls_back_entire_join(self):
        def broken(_,uid,amount,**kw):
            delta(_,uid,amount,**kw); raise RuntimeError('connection lost')
        with patch.object(api,'core_delta',broken):
            with self.assertRaises(RuntimeError):run(2,join(2,0))
        result=run(2); self.assertIsNone(result['own_table']);self.assertEqual(result['balance'],10000)
        self.assertEqual(self.total(),140000)

    def test_two_players_actions_revision_duplicate_and_private_cards(self):
        run(2,join(2,0)); b=run(3,join(3,1));a=run(2)
        ta=a['tables'][0];tb=b['tables'][0]
        self.assertEqual(len(ta['seats'][0]['cards']),2);self.assertEqual(ta['seats'][1]['cards'],[])
        self.assertEqual(tb['seats'][0]['cards'],[]);self.assertEqual(len(tb['seats'][1]['cards']),2)
        self.assertEqual(ta['hand']['turn'],0)
        with self.assertRaises(ValueError):run(3,action_for(b,3,'fold'))
        ticket=action_for(a,2,'call');after=run(2,ticket)
        self.assertEqual(run(2,ticket)['tables'][0]['hand']['pot'],100)
        with self.assertRaises(poker.Conflict):run(2,{**ticket,'request_key':'stale_123456789012345'})
        text=json.dumps(after);self.assertNotIn('"deck"',text);self.assertNotIn('"hole"',text);self.assertNotIn('"uid"',text)
        self.assertEqual(self.total(),140000)

    def test_leave_midhand_folds_refunds_remainder_and_records_hand(self):
        run(2,join(2,0));run(3,join(3,1))
        result=run(2,{'action':'leave','table_id':1,'request_key':'leave_123456789012345'})
        self.assertIsNone(result['own_table']);self.assertEqual(result['balance'],9975)
        self.assertEqual(result['tables'][0]['last_result']['revealed'],{})
        with Session() as db:self.assertEqual(db.query(poker.PokerHand).count(),1)
        self.assertEqual(self.total(),140000)

    def test_timeout_recovers_after_restart_and_idle_escrow_returns(self):
        run(2,join(2,0));run(3,join(3,1))
        result=run(2,now=1200)
        self.assertIsNone(result['own_table']);self.assertEqual(result['balance'],9975)
        self.assertFalse(any(result['tables'][0]['seats']))
        self.assertEqual(self.total(),140000)
        # Re-initialization must not recreate money or reset completed hands.
        poker.init_poker();self.assertEqual(run(3,now=1201)['balance'],10025)
        with Session() as db:self.assertEqual(db.query(poker.PokerHand).count(),1)

    def test_join_midhand_waits_without_receiving_private_cards(self):
        run(2,join(2,0));run(3,join(3,1));r=run(4,join(4,2))
        self.assertFalse(r['tables'][0]['seats'][2]['playing']);self.assertEqual(r['tables'][0]['seats'][2]['cards'],[])

    def test_nine_users_poll_concurrently_then_join_next_hand_without_losing_chips(self):
        # Two people start the first deal; another seven join while it runs.
        run(2, join(2, 0))
        run(3, join(3, 1))
        for uid in range(4, 11):
            waiting = run(uid, join(uid, uid - 2))
            self.assertFalse(waiting['tables'][0]['seats'][uid - 2]['playing'])
        self.assertEqual(self.total(), 140000)
        # Each player's state reads in its own request/thread and only their
        # own hole cards may be visible. The nine polling clients do not take
        # the shared hand/money lock and do not interrupt an active hand.
        with patch.dict(sys.modules, STUBS):
            with ThreadPoolExecutor(max_workers=9) as pool:
                replies = list(pool.map(lambda uid: poker.read_state(uid, now=1002), range(2, 11)))
        self.assertEqual(len(replies), 9)
        for uid, reply in zip(range(2, 11), replies):
            table = reply['tables'][0]
            self.assertEqual(reply['own_table'], 1)
            self.assertEqual(sum(bool(p) for p in table['seats']), 9)
            for p in table['seats']:
                if p and not p['self']:
                    self.assertEqual(p['cards'], [])
        # End the two-player opening hand and enforce the ten-second pause.
        first = run(2, now=1003)
        hand = first['tables'][0]['hand']
        self.assertIsNotNone(hand)
        turn_uid = 2 + hand['turn']
        active = run(turn_uid, now=1003)
        run(turn_uid, action_for(active, turn_uid, 'fold',
            key='full_table_first_fold_1234'), now=1003)
        between = run(2, now=1012.9)['tables'][0]
        self.assertIsNone(between['hand'])
        self.assertGreater(between['next_deal'], 1012.9)
        after = run(2, now=1013.1)['tables'][0]
        self.assertIsNotNone(after['hand'])
        self.assertEqual(sum(p['playing'] for p in after['seats']), 9)
        self.assertEqual(after['hand']['stage'], 'preflop')
        with Session() as db:
            private = json.loads(db.get(poker.PokerTable, 1).state)['hand']
            dealt = [card for hand in private['hole'].values() for card in hand]
            self.assertEqual(len(dealt), 18)
            self.assertEqual(len(set(dealt + private['deck'])), 52)
        self.assertEqual(self.total(), 140000)

    def test_gate_registration_and_invalid_amounts(self):
        with patch.object(poker,'allowed',lambda db,uid:False):
            with self.assertRaises(PermissionError):run(2)
        with patch.object(poker,'registered_for_roulette',lambda db,uid:False):
            with self.assertRaises(PermissionError):run(2,join(2,0))
        for amount in [True,-1,0,1,1000.5,100000000000]:
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):run(2,join(2,0,amount=amount))
        self.assertEqual(self.total(),140000)

    def test_receipt_key_reuse_with_different_payload_is_rejected(self):
        ticket=join(2,0);run(2,ticket)
        with self.assertRaises(poker.Conflict):run(2,{**ticket,'seat':1})

    def test_combination_hint_uses_only_owners_known_cards(self):
        run(2,join(2,0));run(3,join(3,1))
        own=run(2)['tables'][0];observer=run(4)['tables'][0]
        hint=own['own_combination']
        self.assertEqual(hint['available'],own['seats'][0]['cards']+own['hand']['board'])
        self.assertIsNone(observer['own_combination'])
        self.assertEqual(own['seats'][1]['cards'],[])

    def test_polling_never_takes_game_lock_and_keeps_presence(self):
        run(2,join(2,0))
        with patch.dict(sys.modules,STUBS), patch.object(poker,'lock',side_effect=AssertionError('poll locked game')):
            result=poker.read_state(2,now=1070)
        self.assertEqual(result['own_table'],1)
        run(3,now=1080)
        with Session() as db:
            saved=json.loads(db.get(poker.PokerTable,1).state)
            self.assertEqual(saved['seats'][0]['uid'],2)
            self.assertEqual(saved['seats'][0]['seen'],1070)
        self.assertEqual(self.total(),140000)

    def test_schema_and_routes_include_poker(self):
        api._offload=lambda handler:handler
        with patch.dict(sys.modules,STUBS):
            app=web.Application();poker.install_routes(app)
        paths={r.resource.canonical for r in app.router.routes()}
        self.assertTrue({'/poker','/api/poker/state','/api/poker/action','/api/poker/admin'}<=paths)


if __name__=='__main__':unittest.main()

