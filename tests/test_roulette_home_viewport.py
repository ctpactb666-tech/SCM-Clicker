"""Home screen compact podium and stable 4/5-item bottom navigation."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent


class RouletteHomeViewportTest(unittest.TestCase):
    def test_hall_is_compact_and_home_has_separate_fit_layout(self):
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        html = (ROOT / "roulette.html").read_text(encoding="utf-8")
        js = (ROOT / "roulette.js").read_text(encoding="utf-8")
        self.assertIn('id="hallOfFame"', html)
        self.assertIn('height:clamp(165px,22dvh,185px)', css)
        self.assertIn('#app>#home.page.active{', css)
        self.assertIn('height:calc(100% - var(--nav-h) - env(safe-area-inset-bottom,0px))', css)
        self.assertIn('body[data-page="home"] #app{', css)
        self.assertIn("document.body.classList.toggle('home-compact-scroll',usable<520)", js)
        self.assertIn("body[data-page=\"home\"].home-compact-scroll #app{", css)
        self.assertIn("overflow-y:auto!important", css)
        self.assertIn("body[data-page=\"admin\"] #bottomNav{display:none!important}", css)

    def test_admin_nav_is_fifth_column_not_second_row(self):
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        html = (ROOT / "roulette.html").read_text(encoding="utf-8")
        js = (ROOT / "roulette.js").read_text(encoding="utf-8")
        self.assertIn('grid-template-columns:repeat(4,minmax(0,1fr))!important', css)
        self.assertIn('#bottomNav.has-staff-nav{', css)
        self.assertIn('grid-template-columns:repeat(5,minmax(0,1fr))!important', css)
        self.assertIn('grid-template-rows:minmax(0,1fr)!important', css)
        self.assertIn("classList.toggle('has-staff-nav',Boolean(state.is_admin))", js)
        self.assertIn("if(page==='admin'&&!state.is_admin)return;", js)
        self.assertIn('id="navAdmin" aria-label="Админ-панель рулетки" hidden', html)
        self.assertIn('#bottomNav [data-nav="admin"][hidden]{display:none!important}', css)

    def test_other_pages_keep_scrolling(self):
        css=(ROOT / "roulette.css").read_text(encoding="utf-8")
        self.assertIn("#app{", css)
        self.assertIn("overflow-y:auto!important", css)
        self.assertIn("body[data-page=\"home\"] #app{", css)
        self.assertNotIn("body[data-page=\"wheel\"] #app{overflow-y:hidden", css)


if __name__ == "__main__":
    unittest.main()
