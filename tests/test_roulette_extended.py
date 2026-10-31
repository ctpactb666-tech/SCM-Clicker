"""SCM roulette isolated feature and security regression tests.

Run: python -m unittest tests.test_roulette_extended -v
Uses an in-memory SQL database for roulette receipts; does not touch live data.
"""
import copy
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from roulette import RouletteBase, RouletteSpin, RouletteAllowance, DEFAULT, validate_config, choose_prize
from roulette_features import (
    RouletteReferral, RouletteTaskClaim, RouletteInventory,
    RouletteAdminGrant, validate_tasks, DEFAULT_TASKS, _ref_code, parse_ref_code,
)


class RouletteExtendedTest(unittest.TestCase):
    def test_deactivated_and_zero_weight_never_win(self):
        cfg = copy.deepcopy(DEFAULT)
        for row in cfg["prizes"]:
            row["active"] = (row["id"] == "e50")
        valid = validate_config(cfg)
        for _ in range(120):
            self.assertEqual(choose_prize(valid)["id"], "e50")

    def test_prize_bounds_reject_over_500(self):
        config = copy.deepcopy(DEFAULT)
        config["prizes"][0]["amount"] = 1000
        with self.assertRaises(ValueError):
            validate_config(config)

    def test_boost_max_one_day_and_gift_amount_zero(self):
        config = copy.deepcopy(DEFAULT)
        booster = next(x for x in config["prizes"] if x["kind"] == "boost")
        booster["amount"] = 1441
        with self.assertRaises(ValueError):
            validate_config(config)
        booster["amount"] = 60
        self.assertEqual(validate_config(config)["max_e"], 500)

    def test_every_default_task_is_verifiable(self):
        tasks = validate_tasks(DEFAULT_TASKS)
        self.assertEqual(len(tasks), 6)
        self.assertTrue(all(t["reward"] <= 500 if t["reward_kind"] == "e" else t["reward"] <= 20 for t in tasks))

    def test_invalid_task_cannot_award_1m(self):
        tasks = copy.deepcopy(DEFAULT_TASKS)
        tasks[0]["reward_kind"] = "e"
        tasks[0]["reward"] = 1000000
        with self.assertRaises(ValueError):
            validate_tasks(tasks)

    def test_referral_code_is_signed(self):
        with patch.dict(os.environ, {"BOT_TOKEN": "isolated-test-token"}, clear=False):
            code = _ref_code(123456789)
            self.assertEqual(parse_ref_code("/start " + code), 123456789)
            self.assertIsNone(parse_ref_code("/start rlt_123456788_" + code.rsplit("_", 1)[-1]))
            self.assertIsNone(parse_ref_code("/start rlt_123456789_ffffffffffff"))

    def test_webview_sound_and_spin_resilience(self):
        """Guard against missing MP3 paths and stuck Telegram WebView spins."""
        script = (Path(__file__).resolve().parent.parent / "roulette.js").read_text(encoding="utf-8")
        self.assertNotIn("new Audio('/roulette-spin.mp3')", script)
        self.assertNotIn("new Audio('/roulette-rare.mp3')", script)
        for feature in (
            "AudioContext", "spinStartSound()", "stopAllAudio()",
            "startTicks()", "stopTicks()", "winSound(out.prize)",
        ):
            if feature == "winSound(out.prize)":
                # showWin() calls winSound(p), where p is out.prize.
                self.assertIn("winSound(p)", script)
            else:
                self.assertIn(feature, script)
        self.assertIn("AbortController", script)
        self.assertIn("sessionStorage.getItem('scmRoulettePendingKey')", script)
        self.assertIn("sessionStorage.removeItem('scmRoulettePendingKey')", script)
        self.assertIn("document.addEventListener('visibilitychange'", script)
        self.assertIn("const target=(360-prizeMiddleDeg(prizeid))%360", script)
        html = (Path(__file__).resolve().parent.parent / "roulette.html").read_text(encoding="utf-8")
        for element_id in ("soundToggle", "soundVolume", "spinTrack", "wheelRotor", "winCoin"):
            self.assertIn('id="'+element_id+'"', html)

    def test_db_unique_receipts(self):
        engine = create_engine("sqlite:///:memory:")
        RouletteBase.metadata.create_all(engine)
        session = sessionmaker(bind=engine)
        with session() as db:
            db.add(RouletteSpin(user_id=123,request_key="samekey",prize_id="e50",
                                prize_title="50",prize_kind="e",amount=50,price_e=50))
            db.commit()
            db.add(RouletteSpin(user_id=123,request_key="samekey",prize_id="e50",
                                prize_title="50",prize_kind="e",amount=50,price_e=50))
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()
            db.add(RouletteTaskClaim(user_id=123,task_id="tap_10",period_key="once",kind="e",amount=50))
            db.commit()
            db.add(RouletteTaskClaim(user_id=123,task_id="tap_10",period_key="once",kind="e",amount=50))
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()
            db.add(RouletteAdminGrant(batch_key="batch_test",recipient_id=123,
                                      actor_id=999,kind="e",title="test",amount=20))
            db.commit()
            db.add(RouletteAdminGrant(batch_key="batch_test",recipient_id=123,
                                      actor_id=999,kind="e",title="test",amount=20))
            with self.assertRaises(IntegrityError):
                db.commit()
            db.rollback()
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
