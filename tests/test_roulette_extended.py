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

    def test_original_sound_files_and_webview_roulette(self):
        """The uploaded MP3s must ship with the app, not missing/synthetic melodies."""
        root = Path(__file__).resolve().parent.parent
        script = (root / "roulette.js").read_text(encoding="utf-8")
        server = (root / "roulette.py").read_text(encoding="utf-8")
        for asset, minimum_size in (("roulette-spin.mp3", 70000), ("roulette-rare.mp3", 25000)):
            path = root / asset
            self.assertTrue(path.is_file(), f"Missing uploaded sound: {asset}")
            self.assertGreater(path.stat().st_size, minimum_size)
            with path.open("rb") as stream:
                self.assertIn(stream.read(3)[:2], (b"ID", b"\xff\xfb", b"\xff\xf3"))
            self.assertIn(f"new Audio('/{asset}')", script)
            self.assertIn(f'app.router.add_get("/{asset}"', server)

        # Ratchet plays while spinning and is aligned to the CSS landing.
        self.assertIn("spinStartSound()", script)
        self.assertIn("alignSpinSound()", script)
        self.assertIn("track.playbackRate=4.493063/4.15", script)
        self.assertIn("track.loop=true", script)
        self.assertIn("stopWheelMotor()", script)
        self.assertIn("stopAllAudio()", script)
        # All non-E items receive the supplied rare-gift MP3, while ordinary
        # e-ball winnings play only the short synthesized beep.
        self.assertIn("if(prize?.kind==='e')shortECoinBeep()", script)
        self.assertIn("userAudioPlay(rouletteAudio.rare)", script)
        self.assertIn("function startTicks(){}", script)
        self.assertNotIn("sfxTone(", script)
        self.assertIn("AbortController", script)
        self.assertIn("sessionStorage.getItem('scmRoulettePendingKey')", script)
        self.assertIn("sessionStorage.removeItem('scmRoulettePendingKey')", script)
        self.assertIn("document.addEventListener('visibilitychange'", script)
        self.assertIn("const target=(360-prizeMiddleDeg(prizeid))%360", script)
        html = (root / "roulette.html").read_text(encoding="utf-8")
        for element_id in ("spinTrack", "wheelRotor", "winCoin"):
            self.assertIn('id="'+element_id+'"', html)

    def test_reference_ui_prize_names_and_live_navigation(self):
        """Protect the nine-screen visual design without affecting real odds."""
        root = Path(__file__).resolve().parent.parent
        script = (root / "roulette.js").read_text(encoding="utf-8")
        html = (root / "roulette.html").read_text(encoding="utf-8")
        css = (root / "roulette.css").read_text(encoding="utf-8")

        # The drawn labels must use actual prize titles, not generic gift tags.
        self.assertIn("function wheelLabelLines(", script)
        self.assertIn("String(prize.title||'ПРИЗ')", script)
        self.assertIn("wheelLabelLines(c,label,maxTextWidth,maxLines)", script)
        self.assertIn("const chance=Math.max(0,Math.min(100,Number(p.chance)||0))", script)
        self.assertIn("chance-track", script)
        self.assertIn("data-complete=", script)
        self.assertIn("data-kind=", script)
        for text in ("Крутим колесо…", "Колесо замедляется…", "Приз определён!"):
            self.assertIn(text, script)

        for element_id in ("wheelStatus", "prizeHeading", "prizeSubheading"):
            self.assertIn('id="' + element_id + '"', html)
            self.assertIn("('" + element_id + "')", script)
        for name in ('home', 'wheel', 'tasks', 'prizes'):
            self.assertIn('data-nav="' + name + '"', html)
        self.assertIn('class="scm-wheel-icon"', html)
        for rule in ("SCM PARTY • DESIGN SYSTEM V3", ".chance-track",
                     ".wheel-status", ".scm-wheel-icon",
                     "#bottomNav button.active", "scmBulbChaseGPU"):
            self.assertIn(rule, css)

        # Wheel animation is isolated to the rotor: the bottom bar must not
        # be translated or jitter when the wheel moves.
        self.assertIn("contain:layout style", css)
        self.assertIn("position:fixed", css)
        self.assertEqual(css.count("SCM PARTY • DESIGN SYSTEM V3"), 1)
        self.assertEqual(css.count("{"), css.count("}"))

    def test_inventory_tabs_single_prize_editor_and_rainbow_spin(self):
        """Visual reference controls must remain wired to real UI functions."""
        root = Path(__file__).resolve().parent.parent
        html = (root / "roulette.html").read_text(encoding="utf-8")
        js = (root / "roulette.js").read_text(encoding="utf-8")
        css = (root / "roulette.css").read_text(encoding="utf-8")
        for element_id in ("myPrizePanel", "myPrizeList", "activePrizeCount",
                           "usedPrizeCount", "returnBotBtn"):
            self.assertIn('id="' + element_id + '"', html)
        for tab in ("active", "used"):
            self.assertIn('data-inventorytab="' + tab + '"', html)

        for func in ("function inventoryExpired(", "function inventoryIsUsed(",
                     "function renderInventory(", "function renderSinglePrizeEditor(",
                     "function prizeChanceText("):
            self.assertIn(func, js)
        self.assertIn("inventoryTab='active'", js)
        self.assertIn("p.status==='pending'", js)
        self.assertIn("p.status==='used'", js)
        self.assertIn("p.status==='activated'", js)
        self.assertIn("data-editprize", js)
        self.assertIn('id="savePrizes"', js)
        self.assertIn("adminEditorIndex", js)
        self.assertIn("window.confirm('Удалить приз", js)
        self.assertIn("app.router.add_get(\"/roulette-rare.mp3\"", (root / "roulette.py").read_text(encoding="utf-8"))
        self.assertIn("roulette-spin.mp3", js)

        self.assertIn('class="wheel-motion-blur"', html)
        self.assertIn("roulette-landing", js)
        self.assertIn("scmWheelReveal", css)
        self.assertIn(".inventory-tabs", css)
        self.assertIn(".admin-single-prize", css)
        self.assertIn(".admin-primary-save", css)
        self.assertIn(".win-coin.money-win", css)
        self.assertIn("money-win", js)
        self.assertEqual(css.count("{"), css.count("}"))

    def test_admin_scroll_telegram_viewport_and_full_volume_sounds(self):
        """Regression: admin action buttons must not be masked by fixed nav."""
        root = Path(__file__).resolve().parent.parent
        script = (root / "roulette.js").read_text(encoding="utf-8")
        page = (root / "roulette.html").read_text(encoding="utf-8")
        css = (root / "roulette.css").read_text(encoding="utf-8")

        # Original uploaded MP3 files are still used, at full output gain.
        self.assertIn("new Audio('/roulette-spin.mp3')", script)
        self.assertIn("new Audio('/roulette-rare.mp3')", script)
        self.assertIn("const soundVolume=1;", script)
        self.assertNotIn("scm_roulette_sound_v1", script)
        self.assertNotIn("soundToggle", script)
        self.assertNotIn("soundVolume')", script)
        self.assertNotIn("id=\"soundToggle\"", page)
        self.assertNotIn("id=\"soundVolume\"", page)
        self.assertIn("track.volume=soundVolume", script)

        # Inner independent touch-scroll is a sibling of fixed player nav,
        # keeping long admin lists and save buttons accessible in Telegram.
        self.assertIn('id="app" hidden tabindex="-1"', page)
        self.assertIn('id="adminExit"', page)
        self.assertIn("function updateVisibleViewport()", script)
        self.assertIn("window.visualViewport.addEventListener('resize'", script)
        self.assertIn("function scrollContentTop()", script)
        self.assertIn("content.scrollTop=0", script)
        self.assertIn("scrollContentTop();", script)
        self.assertIn("$('admin').classList.add('admin-detail-open')", script)
        self.assertIn("$('admin').classList.remove('admin-detail-open')", script)
        self.assertIn("$('adminExit').addEventListener('click'", script)
        self.assertIn("field.scrollIntoView({block:'center'", script)
        self.assertIn(".app-shell{", css)
        self.assertIn("height:var(--scm-viewport-height,100dvh)", css)
        self.assertIn("overflow-y:auto!important;", css)
        self.assertIn("-webkit-overflow-scrolling:touch;", css)
        self.assertIn('body[data-page="admin"] #bottomNav{display:none!important}', css)
        self.assertIn("#admin.admin-detail-open>.page-title", css)
        self.assertIn("#adminBack{", css)
        self.assertEqual(css.count("{"), css.count("}"))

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
