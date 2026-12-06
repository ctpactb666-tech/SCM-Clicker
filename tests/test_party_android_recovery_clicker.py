import unittest
from sqlalchemy import create_engine, MetaData, Table, Column, Integer, BigInteger, String, select, insert
from party_android_recovery_barrier import BARRIERS, freeze_writes
from party_android_recovery_checkpoint import CHECKPOINTS, move_once

class ClickerMigrationTests(unittest.TestCase):
    def test_preserve_clicker_data_and_replay(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        meta = MetaData()
        accounts = Table('clicker_accounts', meta,
            Column('user_id', BigInteger, primary_key=True),
            Column('e_balance', Integer), Column('xp', Integer),
            Column('level', Integer), Column('energy', Integer),
            Column('game_tag', String(50)))
        upgrades = Table('clicker_upgrades', meta,
            Column('id', Integer, primary_key=True),
            Column('user_id', BigInteger), Column('level', Integer))
        gifts = Table('clicker_gift_purchases', meta,
            Column('id', Integer, primary_key=True),
            Column('user_id', BigInteger), Column('recipient_id', BigInteger),
            Column('price', Integer))
        for metadata in (meta, BARRIERS.metadata, CHECKPOINTS.metadata):
            metadata.create_all(engine)
        mid = 'c'*32
        coverage = {(t,c):'move' for t,c in [
            ('clicker_accounts','user_id'), ('clicker_upgrades','user_id'),
            ('clicker_gift_purchases','user_id'), ('clicker_gift_purchases','recipient_id')]}
        with engine.begin() as conn:
            conn.execute(insert(accounts).values(user_id=42,e_balance=7500,
                xp=300,level=7,energy=600,game_tag='TAG'))
            conn.execute(insert(upgrades).values(id=1,user_id=42,level=4))
            conn.execute(insert(gifts),[
                dict(id=1,user_id=42,recipient_id=88,price=100),
                dict(id=2,user_id=88,recipient_id=42,price=200)])
            freeze_writes(conn,mid,42,99)
        with engine.begin() as conn:
            first = move_once(conn,mid,42,99,coverage=coverage,profile_table='clicker_accounts')
        with engine.begin() as conn:
            self.assertEqual(first,move_once(conn,mid,42,99,coverage=coverage,profile_table='clicker_accounts'))
            self.assertEqual(tuple(conn.execute(select(accounts)).one()),(99,7500,300,7,600,'TAG'))
            self.assertEqual(tuple(conn.execute(select(upgrades)).one()),(1,99,4))
            self.assertEqual([tuple(r) for r in conn.execute(select(gifts).order_by(gifts.c.id))],
                [(1,99,88,100),(2,88,99,200)])
            self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()),1)
