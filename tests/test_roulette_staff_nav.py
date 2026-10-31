"""SCM PARTY: four bottom tabs for everyone, superadmin hero shortcut only."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent


class RouletteStaffNavigationTest(unittest.TestCase):
    def test_superadmin_shortcut_is_overlaid_on_video(self):
        html = (ROOT / "roulette.html").read_text(encoding="utf-8")
        js = (ROOT / "roulette.js").read_text(encoding="utf-8")
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        self.assertIn('id="heroAdminBtn" class="hero-admin-toggle"', html)
        self.assertIn('data-nav="admin" aria-label="Админ-панель рулетки"', html)
        self.assertIn("hidden>", html)
        self.assertIn("id=\"heroSoundToggle\"", html)
        self.assertLess(html.index('id="heroAdminBtn"'), html.index('id="heroSoundToggle"'))
        self.assertIn(".hero.hero-with-video .hero-admin-toggle", css)
        self.assertIn(".hero.hero-with-video .hero-admin-toggle[hidden]{display:none!important}", css)
        self.assertIn("$('heroAdminBtn').hidden=!state.is_super", js)
        self.assertIn("if(page==='admin'&&!state.is_super)return;", js)
        self.assertIn("if(!state||!state.is_super)return;", js)

    def test_bottom_has_exactly_four_tabs(self):
        html = (ROOT / "roulette.html").read_text(encoding="utf-8")
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        nav = html.split('<nav hidden class="bottom-nav"',1)[1].split("</nav>",1)[0]
        for name in ("home","wheel","tasks","prizes"):
            self.assertEqual(nav.count('data-nav="'+name+'"'),1)
        self.assertEqual(nav.count('data-nav='),4)
        self.assertNotIn("navAdmin",html)
        self.assertIn("grid-template-columns:repeat(4,minmax(0,1fr))!important", css)

    def test_superadmin_only_server_permissions(self):
        py = (ROOT / "roulette.py").read_text(encoding="utf-8")
        extra = (ROOT / "roulette_features.py").read_text(encoding="utf-8")
        self.assertIn('if not is_super(uid):',py.split("async def admin_get(req):",1)[1].split("async def admin_save(req):",1)[0])
        for endpoint in ("admin_tasks","admin_save_tasks","admin_fulfill_gift","admin_statistics","admin_history"):
            body = extra.split("async def "+endpoint+"(req):",1)[1].split("\n\nasync def ",1)[0]
            self.assertIn("if not is_super(uid):",body)
        self.assertIn("api('/api/roulette/admin')", (ROOT/"roulette.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
