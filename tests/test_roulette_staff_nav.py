"""Keep roulette staff navigation private and ordinary navigation compact."""
from pathlib import Path
import unittest


ROOT=Path(__file__).resolve().parent.parent


class RouletteStaffNavigationTest(unittest.TestCase):
    def test_only_staff_get_the_fifth_tab(self):
        html=(ROOT/"roulette.html").read_text(encoding="utf-8")
        js=(ROOT/"roulette.js").read_text(encoding="utf-8")
        css=(ROOT/"roulette.css").read_text(encoding="utf-8")

        # Four public tabs, plus one staff-only tab that starts hidden.
        self.assertIn('id="navAdmin" aria-label="Админ-панель рулетки" hidden',html)
        for page in ("home","wheel","tasks","prizes"):
            self.assertIn(f'data-nav="{page}"',html)
        self.assertNotIn('id="staffEntry"',html)
        self.assertNotIn("$('staffEntry')",js)
        self.assertIn("$('navAdmin').hidden=!state.is_admin",js)
        self.assertIn("if(page==='admin'&&!state.is_admin)return",js)
        self.assertIn('#bottomNav [data-nav="admin"][hidden]{display:none!important}',css)

    def test_staff_button_is_not_an_auth_bypass(self):
        js=(ROOT/"roulette.js").read_text(encoding="utf-8")
        self.assertIn("state=await api('/api/roulette/state')",js)
        self.assertIn("if(!state||!state.is_admin)return",js)
        self.assertIn("api('/api/roulette/admin')",js)


if __name__=="__main__":
    unittest.main()
