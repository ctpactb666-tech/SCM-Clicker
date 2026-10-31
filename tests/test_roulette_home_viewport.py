"""Home screen compact podium and four-tab navigation on all accounts."""
from pathlib import Path
import unittest

ROOT=Path(__file__).resolve().parent.parent


class RouletteHomeViewportTest(unittest.TestCase):
    def test_hall_is_compact_and_home_fits_screen(self):
        css=(ROOT/"roulette.css").read_text(encoding="utf-8")
        html=(ROOT/"roulette.html").read_text(encoding="utf-8")
        js=(ROOT/"roulette.js").read_text(encoding="utf-8")
        self.assertIn('id="hallOfFame"',html)
        self.assertIn('height:clamp(165px,22dvh,185px)',css)
        self.assertIn('#app>#home.page.active{',css)
        self.assertIn('body[data-page="home"] #app{',css)
        self.assertIn("classList.toggle('home-compact-scroll',usable<520)",js)
        self.assertIn('body.home-compact-scroll #app>#home.page.active{',css)
        self.assertIn("body[data-page=\"admin\"] #bottomNav{display:none!important}",css)

    def test_four_tabs_no_fifth_wrapping(self):
        css=(ROOT/"roulette.css").read_text(encoding="utf-8")
        html=(ROOT/"roulette.html").read_text(encoding="utf-8")
        nav=html.split('<nav hidden class="bottom-nav"',1)[1].split("</nav>",1)[0]
        self.assertEqual(nav.count('data-nav='),4)
        self.assertIn('grid-template-columns:repeat(4,minmax(0,1fr))!important',css)
        self.assertNotIn('id="navAdmin"',html)
        self.assertIn('id="heroAdminBtn"',html)

    def test_other_pages_still_scroll(self):
        css=(ROOT/"roulette.css").read_text(encoding="utf-8")
        self.assertIn("overflow-y:auto!important",css)
        self.assertNotIn('body[data-page="wheel"] #app{overflow-y:hidden',css)


if __name__=="__main__":
    unittest.main()
