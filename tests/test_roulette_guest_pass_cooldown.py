"""Global rolling guest-pass cooldown, including concurrent database draws."""
import copy
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from roulette import DEFAULT, RouletteSpin, choose_spin_prize, validate_config


def config():
    cfg=copy.deepcopy(DEFAULT)
    cfg['prizes']=[
        dict(id='guest_a',title='Guest A',kind='pass',amount=1,weight=0,
             active=True,chance_percent=25),
        dict(id='guest_b',title='Guest B',kind='pass',amount=1,weight=0,
             active=True,chance_percent=25),
        dict(id='e50',title='50 E',kind='e',amount=50,weight=1,active=True),
    ]
    return validate_config(cfg)


def draw_and_record(sessions, uid, now, commit=True):
    with sessions() as db:
        prize=choose_spin_prize(db,config(),now=now)
        db.add(RouletteSpin(user_id=uid,request_key=uuid4().hex,
            prize_id=prize['id'],prize_title=prize['title'],
            prize_kind=prize['kind'],amount=prize['amount'],price_e=100,
            created_at=now))
        db.commit() if commit else db.rollback()
        return prize['kind']


class GuestPassCooldownTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine=create_engine('sqlite:///'+self.tmp.name+'/pass.db',
                                  connect_args={'timeout':20})
        self.addCleanup(self.engine.dispose)
        RouletteSpin.__table__.create(self.engine)
        self.sessions=sessionmaker(bind=self.engine)
        self.now=datetime(2026,11,3,10)
        p=patch('roulette.secrets.randbelow',return_value=0)
        p.start()
        self.addCleanup(p.stop)

    def test_one_player_wins_all_other_pass_slots_wait_full_168_hours(self):
        self.assertEqual(draw_and_record(self.sessions,1,self.now),'pass')
        # New users, a second pass sector and restarts cannot bypass history.
        for uid,delay in ((2,timedelta()),(3,timedelta(days=1)),
                          (4,timedelta(days=7,microseconds=-1))):
            self.assertEqual(draw_and_record(self.sessions,uid,self.now+delay),'e')
        self.assertEqual(draw_and_record(self.sessions,5,self.now+timedelta(days=7)),'pass')
        self.assertEqual(draw_and_record(self.sessions,6,self.now+timedelta(days=7)),'e')

    def test_failed_transaction_does_not_consume_the_cooldown(self):
        self.assertEqual(draw_and_record(self.sessions,1,self.now,commit=False),'pass')
        self.assertEqual(draw_and_record(self.sessions,2,self.now),'pass')

    def test_old_committed_wins_already_apply_on_upgrade(self):
        with self.sessions() as db:
            db.add(RouletteSpin(user_id=1,request_key='legacy-pass',prize_id='old-id',
                prize_title='Legacy pass',prize_kind='pass',amount=1,price_e=100,
                created_at=self.now-timedelta(days=2)))
            db.commit()
        self.assertEqual(draw_and_record(self.sessions,2,self.now),'e')

    def test_parallel_players_have_exactly_one_winner(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            kinds=list(pool.map(lambda uid:draw_and_record(self.sessions,uid,self.now),range(1,9)))
        self.assertEqual(kinds.count('pass'),1)
        self.assertEqual(kinds.count('e'),7)


@unittest.skipUnless(os.getenv('SCM_RATING_TEST_DATABASE_URL'), 'Separate PostgreSQL service required')
class GuestPassPostgresConcurrencyTests(unittest.TestCase):
    def test_parallel_players_have_one_winner_on_postgres(self):
        root=create_engine(os.environ['SCM_RATING_TEST_DATABASE_URL'])
        schema='scm_guest_pass_'+uuid4().hex[:12]
        with root.begin() as db:
            db.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            engine=root.execution_options(schema_translate_map={None:schema})
            RouletteSpin.__table__.create(engine)
            sessions=sessionmaker(bind=engine)
            now=datetime.utcnow()
            with patch('roulette.secrets.randbelow',return_value=0):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    kinds=list(pool.map(lambda uid:draw_and_record(sessions,uid,now),range(1,9)))
            self.assertEqual(kinds.count('pass'),1)
            self.assertEqual(kinds.count('e'),7)
        finally:
            with root.begin() as db:
                db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            root.dispose()
