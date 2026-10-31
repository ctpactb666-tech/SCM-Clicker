"""Regression: sound button never shows both icons and top controls are compact."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent


class SoundIconVisibilityTests(unittest.TestCase):
    def test_single_sound_icon_in_each_state(self):
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        selectors = {
            ".hero.hero-with-video .hero-sound-toggle .hero-volume-on": "block",
            ".hero.hero-with-video .hero-sound-toggle .hero-volume-off": "none",
            '.hero.hero-with-video .hero-sound-toggle[data-muted="true"] .hero-volume-on': "none",
            '.hero.hero-with-video .hero-sound-toggle[data-muted="true"] .hero-volume-off': "block",
        }
        for selector, display in selectors.items():
            with self.subTest(selector=selector):
                pattern = re.escape(selector) + r"\s*\{\s*display:" + display + r"!important;\s*\}"
                self.assertRegex(css, pattern)

    def test_both_buttons_smaller_and_opposite(self):
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        html = (ROOT / "roulette.html").read_text(encoding="utf-8")
        self.assertIn("width:32px!important;height:32px!important;min-width:32px!important", css)
        self.assertIn("width:17px!important;height:17px!important", css)
        self.assertIn(".hero.hero-with-video .hero-admin-toggle{left:10px;right:auto}", css)
        self.assertIn(".hero.hero-with-video .hero-sound-toggle{right:10px;left:auto}", css)
        self.assertIn('id="heroAdminBtn"', html)
        self.assertIn('id="heroSoundToggle"', html)
        self.assertIn('title="Админ-панель рулетки" hidden', html)

    def test_sound_still_tracks_real_video_mute_state(self):
        js = (ROOT / "roulette.js").read_text(encoding="utf-8")
        self.assertIn("heroSoundToggle.dataset.muted=String(muted)", js)
        self.assertIn("heroVideo.muted=!heroVideo.muted", js)
        self.assertIn("heroVideo.addEventListener('volumechange',syncVideoSound)", js)


if __name__ == "__main__":
    unittest.main()
