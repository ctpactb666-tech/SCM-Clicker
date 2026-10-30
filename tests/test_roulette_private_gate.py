"""Non-destructive roulette safety and configuration regression checks."""
import unittest

from roulette import DEFAULT, validate_config, choose_prize, wheel_summary, is_super, is_admin, public_enabled, allowed
from roulette import init_roulette, RouletteSpin, RouletteAllowance
from models import SessionLocal, init_db, Settings


class RouletteGateTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        init_db()
        init_roulette()

    def test_tables_separate_and_unique_receipt(self):
        self.assertEqual(RouletteSpin.__tablename__, "scm_roulette_spins")
        self.assertEqual(RouletteAllowance.__tablename__, "scm_roulette_allowances")
        self.assertTrue(any(c.name == "uq_scm_roulette_once" for c in RouletteSpin.__table__.constraints))

    def test_default_public_access_is_off(self):
        with SessionLocal() as db:
            row = db.query(Settings).filter_by(key="scm_roulette_public_enabled").first()
            # Never overwrite a deployed flag; verify the fail-closed default.
            if row is None:
                self.assertFalse(public_enabled(db))
                # 987654321123456 is not a real user and not a configured admin.
                nobody = 987654321123456
                if not is_super(nobody):
                    self.assertFalse(allowed(db, nobody))

    def test_default_rewards_clamped_to_500(self):
        cfg = validate_config(DEFAULT)
        self.assertEqual(cfg["max_e"], 500)
        self.assertTrue(all(50 <= x["amount"] <= 500 for x in cfg["prizes"] if x["kind"] == "e"))
        self.assertAlmostEqual(sum(p["chance"] for p in wheel_summary(cfg)), 100.0, delta=0.05)

    def test_validate_rejects_over_max_and_empty_prize_pool(self):
        import copy
        bad = copy.deepcopy(DEFAULT)
        bad["prizes"][0]["amount"] = 501
        with self.assertRaises(ValueError):
            validate_config(bad)
        bad = copy.deepcopy(DEFAULT)
        for item in bad["prizes"]:
            item["active"] = False
        with self.assertRaises(ValueError):
            validate_config(bad)

    def test_inactive_reward_cannot_be_selected(self):
        import copy
        cfg = copy.deepcopy(DEFAULT)
        for p in cfg["prizes"]:
            p["active"] = p["id"] == "e50"
        cfg = validate_config(cfg)
        self.assertTrue(all(choose_prize(cfg)["id"] == "e50" for _ in range(50)))


if __name__ == "__main__":
    unittest.main()
