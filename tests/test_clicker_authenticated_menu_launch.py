"""SCM Clicker launch regression: authenticated Telegram Mini App from menu.

Telegram reply KeyboardButton(web_app) does not receive signed initData.
The wide reply button must instead send a command to the bot, whose
inline WebApp button supplies signed launch data.
"""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYBOARDS = (ROOT / "keyboards.py").read_text(encoding="utf-8")
HANDLERS = (ROOT / "handlers.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
CLICKER = (ROOT / "clicker_api.py").read_text(encoding="utf-8")
GUIDES = (ROOT / "help_guides.py").read_text(encoding="utf-8")


class TestAuthenticatedClickerLaunch(unittest.TestCase):
    def test_wide_main_menu_row_not_unsigned_webapp(self):
        kb = ast.parse(KEYBOARDS)
        menu = next(
            n for node in kb.body
            if isinstance(node, ast.ClassDef) and node.name == "Keyboards"
            for n in node.body
            if isinstance(n, ast.FunctionDef) and n.name == "main_keyboard"
        )
        source = ast.get_source_segment(KEYBOARDS, menu)
        self.assertIn('[KeyboardButton(text="🎁 Розыгрыши")]', source)
        self.assertIn('[KeyboardButton(text="🎮 SCM Clicker")]', source)
        self.assertLess(
            source.index('🎁 Розыгрыши'), source.index('🎮 SCM Clicker')
        )
        self.assertLess(
            source.index('🎮 SCM Clicker'), source.index('👤 Профиль')
        )
        # Every launch carrying a user_id must be signed.
        self.assertNotIn("web_app=WebAppInfo", source)

    def test_text_handler_sends_signed_inline_webapp_launcher(self):
        tree = ast.parse(HANDLERS)
        handler = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                       and n.name == "handle_clicker_main_menu")
        source = ast.get_source_segment(HANDLERS, handler)
        self.assertTrue(any('🎮 SCM Clicker' in ast.unparse(d) for d in handler.decorator_list))
        self.assertIn('InlineKeyboardButton(', source)
        self.assertIn('web_app=WebAppInfo(url=build_miniapp_url())', source)
        self.assertIn('message.chat.type != "private"', source)
        self.assertIn('🎮 SCM Clicker",\n    "🎟', HANDLERS)
        self.assertLess(HANDLERS.index("async def handle_clicker_main_menu"),
                        HANDLERS.index("async def handle_daily_checkin"))

    def test_server_still_requires_verified_telegram_identity(self):
        self.assertIn("def valid_init(", CLICKER)
        self.assertIn("u=valid_init(req.headers.get('X-Telegram-Init-Data',''))", CLICKER)
        self.assertIn("telegram", CLICKER.lower())
        self.assertNotIn("MenuButtonWebApp(", BOT)
        self.assertIn("MenuButtonCommands()", BOT)

    def test_help_mentions_two_steps(self):
        self.assertIn("затем нажмите «🚀 Открыть SCM Clicker»", GUIDES)

    def test_expired_daily_checkin_acknowledged_safely(self):
        start = HANDLERS.index("async def handle_daily_checkin(")
        body = HANDLERS[start:HANDLERS.index("\n@debug_router.callback_query()", start)]
        self.assertNotIn("await callback.answer(", body)
        self.assertIn("await safe_callback_answer(callback", body)


if __name__ == "__main__":
    unittest.main()
