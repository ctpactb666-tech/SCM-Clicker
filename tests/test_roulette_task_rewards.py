"""Regression tests for editable roulette task rewards.

Task awards are separate from the maximum monetary prize on the wheel.
Run: python -m unittest tests.test_roulette_task_rewards -v
"""
import copy
import json
import unittest
from pathlib import Path

from roulette import DEFAULT, validate_config
from roulette_features import (
    DEFAULT_TASKS, MAX_TASK_REWARD_E, MAX_TASK_REWARD_SPINS, validate_tasks,
)


class RouletteTaskRewardLimitsTest(unittest.TestCase):
    def test_any_task_can_award_50000_e(self):
        tasks = copy.deepcopy(DEFAULT_TASKS)
        for task in tasks:
            task["reward_kind"] = "e"
            task["reward"] = 50000
        saved = validate_tasks(tasks)
        self.assertEqual(len(saved), len(tasks))
        self.assertTrue(all(task["reward"] == 50000 for task in saved))
        self.assertEqual(validate_tasks(json.loads(json.dumps(saved))), saved)

    def test_max_e_reward_is_editable_but_bounded(self):
        self.assertEqual(MAX_TASK_REWARD_E, 100000)
        tasks = copy.deepcopy(DEFAULT_TASKS)
        tasks[-1]["reward"] = MAX_TASK_REWARD_E
        self.assertEqual(validate_tasks(tasks)[-1]["reward"], MAX_TASK_REWARD_E)
        for invalid in (0, -1, MAX_TASK_REWARD_E + 1, 1.5, True):
            tasks[-1]["reward"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_tasks(tasks)

    def test_free_spin_rewards_keep_separate_limit(self):
        tasks = copy.deepcopy(DEFAULT_TASKS)
        tasks[0]["reward_kind"] = "free"
        tasks[0]["reward"] = MAX_TASK_REWARD_SPINS
        self.assertEqual(validate_tasks(tasks)[0]["reward"], 20)
        tasks[0]["reward"] = MAX_TASK_REWARD_SPINS + 1
        with self.assertRaises(ValueError):
            validate_tasks(tasks)

    def test_editing_other_task_fields_still_works(self):
        tasks = copy.deepcopy(DEFAULT_TASKS)
        task = tasks[-1]
        task.update(title="Пригласить 7 друзей", target=7,
                    period="daily", reward_kind="e", reward=75000, active=False)
        saved = validate_tasks(tasks)
        self.assertEqual(saved[-1]["title"], "Пригласить 7 друзей")
        self.assertEqual(saved[-1]["target"], 7)
        self.assertEqual(saved[-1]["period"], "daily")
        self.assertFalse(saved[-1]["active"])

    def test_task_limit_does_not_change_wheel_prize_cap(self):
        cfg = copy.deepcopy(DEFAULT)
        cfg["prizes"][0]["amount"] = 1000
        with self.assertRaises(ValueError):
            validate_config(cfg)

    def test_frontend_matches_backend_and_both_coin_views(self):
        root = Path(__file__).resolve().parent.parent
        js = (root / "roulette.js").read_text(encoding="utf-8")
        html = (root / "roulette.html").read_text(encoding="utf-8")
        css = (root / "roulette.css").read_text(encoding="utf-8")
        server = (root / "roulette.py").read_text(encoding="utf-8")
        self.assertIn("const MAX_TASK_REWARD_E=100000, MAX_TASK_REWARD_SPINS=20;", js)
        self.assertIn("validateTaskEditorRows()", js)
        self.assertIn("goldCoinArt.onload", js)
        self.assertIn("drawImage(goldCoinArt", js)
        self.assertIn("coin-stack e-coin", html)
        self.assertIn('class="coin-sm e-coin"', html)
        self.assertIn("roulette-gold-coin.svg", css)
        self.assertIn('app.router.add_get("/roulette-gold-coin.svg", gold_coin)', server)
        self.assertTrue((root / "roulette-gold-coin.svg").is_file())


if __name__ == "__main__":
    unittest.main()
