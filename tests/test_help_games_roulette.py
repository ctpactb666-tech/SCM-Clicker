"""SCM Party help stays aligned with bot roles, real games and roulette UI."""
from pathlib import Path
import unittest

from help_guides import HELP_CHAPTERS, HELP_CHAPTER_ROLES, HELP_GROUPS

ROOT = Path(__file__).resolve().parents[1]


class SCMGamesHelpTests(unittest.TestCase):
    def test_all_help_keyboard_chapters_exist_and_have_correct_role(self):
        titles = [title for topics in HELP_GROUPS.values() for title in topics]
        self.assertEqual(len(titles), len(set(titles)))
        self.assertEqual(set(titles), set(HELP_CHAPTERS))
        self.assertEqual(set(titles), set(HELP_CHAPTER_ROLES))
        for role, topics in HELP_GROUPS.items():
            for title in topics:
                with self.subTest(title=title):
                    self.assertEqual(HELP_CHAPTER_ROLES[title], role)
                    self.assertTrue(HELP_CHAPTERS[title].strip())
                    self.assertLess(len(HELP_CHAPTERS[title]), 4000)

    def test_player_help_covers_new_games_tasks_and_live_ranking(self):
        topics = HELP_GROUPS["features"]
        for title in ("📖 Наши игры и доступ", "📖 Рулетка: правила и призы",
                      "📖 Задания и Зал славы"):
            self.assertIn(title, topics)
        all_text = "\n".join(HELP_CHAPTERS[title] for title in topics)
        for term in ("🎮 Наши игры", "🎰 Рулетка", "SCM Clicker",
                     "Зал славы", "UTC", "бесплатные вращения",
                     "гостевой пропуск", "Забрать", "Призы → Мои призы"):
            with self.subTest(term=term):
                self.assertIn(term, all_text)
        self.assertNotIn("Гость без очереди", all_text)
        self.assertNotIn("нажмите широкую кнопку под «Розыгрыши»", all_text)

    def test_admin_help_explains_access_but_does_not_grant_control(self):
        text = HELP_CHAPTERS["📖 Игры и права администратора"]
        self.assertIn("НЕ может", text)
        self.assertIn("супер-администратор", text)
        self.assertIn("📖 Игры и права администратора", HELP_GROUPS["admin"])
        self.assertNotIn("📖 Доступ к играм", HELP_GROUPS["admin"])
        self.assertIn("📖 Доступ к играм", HELP_GROUPS["super"])
        self.assertIn("📖 Веб-админка рулетки", HELP_GROUPS["super"])

    def test_super_help_explains_game_gate_and_task_reward_limits(self):
        doc = HELP_CHAPTERS["📖 Доступ к играм"]
        self.assertIn("🎮 Доступ к играм", doc)
        self.assertIn("только", doc.lower())
        self.assertIn("Включить для пользователей", doc)
        self.assertIn("Выключить для пользователей", doc)
        web = HELP_CHAPTERS["📖 Веб-админка рулетки"]
        self.assertIn("100 000 Е", web)
        self.assertIn("20 бесплатных вращений", web)
        self.assertIn("500 Е", web)

    def test_regular_users_cannot_open_admin_help_even_by_typed_button(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        import handlers
        from keyboards import Keyboards
        labels={b.text for row in Keyboards.help_menu_reply(False,False).keyboard for b in row}
        self.assertNotIn("⚙️ Раздел администратора",labels)
        self.assertNotIn("👑 Раздел супер-админа",labels)
        message=SimpleNamespace(from_user=SimpleNamespace(id=1234),answer=AsyncMock())
        with patch.object(handlers,'is_admin',return_value=False),patch.object(handlers,'is_super_admin',return_value=False):
            asyncio.run(handlers.handle_help_section_admin(message))
            for role in ('admin','super'):
                for title in HELP_GROUPS[role]:
                    message.text=title
                    asyncio.run(handlers.handle_help_topic(message))
        message.answer.assert_not_awaited()

    def test_regular_admin_does_not_receive_superadmin_help(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        import handlers
        from keyboards import Keyboards
        labels={b.text for row in Keyboards.help_menu_reply(True,False).keyboard for b in row}
        self.assertIn("⚙️ Раздел администратора",labels)
        self.assertNotIn("👑 Раздел супер-админа",labels)
        message=SimpleNamespace(from_user=SimpleNamespace(id=1234),answer=AsyncMock())
        with patch.object(handlers,'is_admin',return_value=True),patch.object(handlers,'is_super_admin',return_value=False):
            for title in HELP_GROUPS['super']:
                message.text=title
                asyncio.run(handlers.handle_help_topic(message))
        message.answer.assert_not_awaited()

    def test_rules_popup_is_readable_and_uses_live_game_configuration(self):
        html = (ROOT / "roulette.html").read_text(encoding="utf-8")
        js = (ROOT / "roulette.js").read_text(encoding="utf-8")
        css = (ROOT / "roulette.css").read_text(encoding="utf-8")
        for section in ("Как вращать колесо", "Шансы и награды",
                        "Задания и бесплатные прокруты", "Мои призы",
                        "Зал славы", "Доступ и меню"):
            self.assertIn(section, html)
        for identifier in ("rulesSpinCost", "rulesDailyLimit", "closeHelp"):
            self.assertIn('id="' + identifier + '"', html)
        self.assertIn("$('rulesSpinCost').textContent=fmt(state.config.cost_e)", js)
        self.assertIn("$('rulesDailyLimit').textContent=fmt(state.config.daily_spin_limit)", js)
        self.assertIn("#helpOverlay .roulette-rules-scroll", css)
        self.assertIn("overflow-y:auto", css)
        self.assertIn("type=\"button\">ПОНЯТНО", html)

    def test_old_hardcoded_game_launcher_help_is_gone(self):
        handlers = (ROOT / "handlers.py").read_text(encoding="utf-8")
        section = handlers.split("# ===== ПОМОЩЬ =====", 1)[1].split("# ===== АДМИН ПАНЕЛЬ =====", 1)[0]
        self.assertIn("SCM Clicker и рулетки SCM PARTY", section)
        self.assertIn("Только супер-администратор", section)
        self.assertIn("«🎮 Наши игры»", section)
        self.assertNotIn("нажмите широкую кнопку под «Розыгрыши»", section)


if __name__ == "__main__":
    unittest.main()
