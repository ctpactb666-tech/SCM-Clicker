"""Hall of Fame counts only settled roulette E prizes for the UTC week.

Run: python -m unittest tests.test_roulette_hall_of_fame -v
All test data is in an isolated in-memory SQLite database.
"""
from datetime import datetime
from pathlib import Path
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import NicknameRegistry
from roulette import RouletteBase, RouletteSpin, weekly_winners


class RouletteHallOfFameTest(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine("sqlite:///:memory:")
        RouletteBase.metadata.create_all(self.engine)
        NicknameRegistry.__table__.create(self.engine)
        self.db=sessionmaker(bind=self.engine)()
        self.now=datetime(2026, 10, 31, 15, 0, 0)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add_spin(self, uid, amount, day, kind="e", key=None):
        date=datetime(*day, 10, 0)
        self.db.add(RouletteSpin(
            user_id=uid,request_key=key or f"hall_{uid}_{amount}_{len(self.db.new)}",
            prize_id=f"prize_{kind}",prize_title="Prize",prize_kind=kind,
            amount=amount,price_e=100,created_at=date,
        ))

    def test_real_weekly_winners_sorted_by_positive_won_e(self):
        self.db.add(NicknameRegistry(
            user_id=100, name="Example",game_nickname="Игрок А",
            game_tag="T100",
        ))
        self.db.add(NicknameRegistry(
            user_id=200,name="Example",game_nickname="Игрок Б",
            game_tag="T200",
        ))
        self.add_spin(100,100,(2026,10,26))
        self.add_spin(100,250,(2026,10,27))
        self.add_spin(200,500,(2026,10,30))
        self.add_spin(300,350,(2026,11,1))
        self.add_spin(400,950,(2026,10,25))  # Previous Sunday
        self.add_spin(500,1000,(2026,10,29),kind="gift")
        self.add_spin(600,700,(2026,11,2))   # Next Monday
        self.db.commit()

        result=weekly_winners(self.db,self.now)
        self.assertEqual(result["week_start"],"2026-10-26")
        self.assertEqual(result["week_end"],"2026-11-01")
        self.assertEqual([x["nickname"] for x in result["leaders"]],
                         ["Игрок Б","Игрок А","Игрок без ника"])
        self.assertEqual([x["won_e"] for x in result["leaders"]],[500,350,350])
        self.assertEqual([x["wins"] for x in result["leaders"]],[1,2,1])
        self.assertEqual([x["place"] for x in result["leaders"]],[1,2,3])
        self.assertTrue(all("user_id" not in p for p in result["leaders"]))

    def test_empty_week_has_no_fabricated_players(self):
        self.assertEqual(weekly_winners(self.db,self.now)["leaders"],[])

    def test_ties_use_win_count_then_user_id_without_exposing_it(self):
        for uid in (31, 25, 38):
            self.add_spin(uid,100,(2026,10,26))
        self.add_spin(38,100,(2026,10,27))
        self.db.commit()
        result=weekly_winners(self.db,self.now)
        self.assertEqual([p["won_e"] for p in result["leaders"]],[200,100,100])
        self.assertEqual([p["wins"] for p in result["leaders"]],[2,1,1])
        self.assertTrue(all(set(p)=={"place","nickname","won_e","wins"} for p in result["leaders"]))

    def test_frontend_is_safe_and_private(self):
        root=Path(__file__).resolve().parent.parent
        html=(root/"roulette.html").read_text(encoding="utf-8")
        js=(root/"roulette.js").read_text(encoding="utf-8")
        css=(root/"roulette.css").read_text(encoding="utf-8")
        py=(root/"roulette.py").read_text(encoding="utf-8")
        self.assertIn('id="hallLeaders"',html)
        self.assertIn('id="heroAdminBtn"',html)
        self.assertIn("api('/api/roulette/hall-of-fame')",js)
        self.assertIn("esc(label)",js)
        self.assertIn("at(label)",js)
        self.assertIn("function renderHallOfFame",js)
        self.assertIn("#home .hof-panel",css)
        self.assertIn('("get", "/api/roulette/hall-of-fame", hall_of_fame)',py)
        self.assertIn("if not allowed(db,uid)",py)


if __name__=="__main__":
    unittest.main()
