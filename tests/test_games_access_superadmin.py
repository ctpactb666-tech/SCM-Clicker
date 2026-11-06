"""Superadmin-only Telegram controls for SCM games."""
from pathlib import Path
import ast
import unittest
ROOT=Path(__file__).resolve().parent.parent


class GamesAccessMenuTests(unittest.TestCase):
    def test_superadmin_keyboard_contains_parent_games_menu(self):
        from keyboards import Keyboards
        root = Keyboards.admin_danger_zone_reply(show_admin_management=True)
        limited = Keyboards.admin_danger_zone_reply(show_admin_management=False)
        def labels(keyboard):
            return [b.text for row in keyboard.keyboard for b in row]
        self.assertIn("🎮 Доступ к играм",labels(root))
        self.assertNotIn("🎰 Доступ к рулетке",labels(root))
        self.assertNotIn("🎮 Доступ к играм",labels(limited))

    def test_game_controls_and_callback_have_root_guards(self):
        text=(ROOT/"roulette_bot.py").read_text(encoding="utf-8")
        registry_node=next(node for node in ast.parse(text).body
                           if isinstance(node,ast.Assign)
                           and any(isinstance(t,ast.Name) and t.id=="GAME_ACCESS_REGISTRY"
                                   for t in node.targets))
        registry=dict(ast.literal_eval(registry_node.value))
        self.assertEqual(registry["roulette"],"🎰 Рулетка")
        self.assertEqual(registry["slots"],"🎰 SCM Казино")
        self.assertIn('F.text == "🎮 Доступ к играм"',text)
        self.assertIn('F.data == "games:access:open:roulette"',text)
        self.assertIn('F.data == "games:access:list"',text)
        self.assertIn('F.data == "roulette:public:toggle"',text)
        for fun in ("games_super_admin_menu","games_access_list","roulette_access_detail","roulette_toggle",
                    "slots_access","slots_superadmin_entry"):
            part=text.split("async def "+fun+"(",1)[1].split("\n\n@",1)[0]
            self.assertIn("not in ROOT_IDS:",part,fun)
        self.assertIn("enabled = toggle_public()",text)

    def test_no_public_or_admin_toggle_in_keyboard(self):
        from keyboards import Keyboards
        root=Keyboards.main_keyboard(is_admin_user=False)
        admin=Keyboards.main_keyboard(is_admin_user=True)
        for keyboard in (root,admin):
            labels=[b.text for row in keyboard.keyboard for b in row]
            self.assertNotIn("🎮 Доступ к играм",labels)


if __name__=="__main__":
    unittest.main()

