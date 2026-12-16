"""Public rank includes staff but excludes every external wallet grant."""
import asyncio,json,unittest
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import clicker_api as api


class EarnedRankingTests(unittest.TestCase):
    def test_all_players_rank_by_game_earnings_not_granted_wallet_or_xp(self):
        engine=create_engine('sqlite:///:memory:')
        self.addCleanup(engine.dispose)
        api.Base.metadata.create_all(engine)
        sessions=sessionmaker(bind=engine)
        with sessions() as db:
            db.add_all([
                api.ClickerAccount(user_id=806156388,display_name='Admin',e_balance=900000,
                    xp=999999,lifetime_clicker_earned=10,tap_fraction=.25),
                api.ClickerAccount(user_id=1234,display_name='Player',e_balance=0,
                    xp=1,lifetime_clicker_earned=20),
                api.ClickerAccount(user_id=1235,display_name='Staff',e_balance=888888,
                    xp=999999,lifetime_clicker_earned=1000),
                api.ClickerAccount(user_id=1236,display_name='Player 2',e_balance=888888,
                    xp=999999,lifetime_clicker_earned=10,tap_fraction=.25),
            ])
            db.commit()
        with (patch.object(api,'SessionLocal',sessions),
              patch.object(api,'auth',return_value=(806156388,{})),
              patch.object(api,'_bot_db',side_effect=AssertionError('Shared wallet must not be queried')),
              patch.object(api,'hidden_staff_ids',return_value={806156388,1235})):
            result=json.loads(asyncio.run(api.leaderboard(SimpleNamespace(query={}))).text)
            self.assertEqual([x['user_id'] for x in result['rows']],[1235,1234,1236,806156388])
            self.assertEqual([x['e'] for x in result['rows']],[1000,20,10.25,10.25])
            self.assertEqual(result['me']['position'],4)
            self.assertEqual(result['me']['e'],10.25)
            with patch.object(api,'auth',return_value=(1236,{})):
                player=json.loads(asyncio.run(api.leaderboard(SimpleNamespace(query={}))).text)
                self.assertEqual(player['me']['position'],3)
            with sessions() as db:
                db.query(api.ClickerAccount).filter_by(user_id=1236).one().e_balance=10**9
                db.query(api.ClickerAccount).filter_by(user_id=806156388).one().e_balance=10**12
                db.commit()
            after=json.loads(asyncio.run(api.leaderboard(SimpleNamespace(query={}))).text)
            self.assertEqual(result['rows'],after['rows'])
