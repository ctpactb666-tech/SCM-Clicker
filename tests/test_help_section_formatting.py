"""Regression checks: SCM help text must survive Telegram HTML parsing."""
import ast
import re
import unittest
from html import escape as html_escape
from pathlib import Path


HANDLERS_FILE = Path(__file__).resolve().parents[1] / "handlers.py"
SOURCE = HANDLERS_FILE.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def _function(name):
    return next(node for node in TREE.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name)


def _formatter():
    node = _function("format_help_text_html")
    namespace = {"html_escape": html_escape, "re": re}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(HANDLERS_FILE), "exec"), namespace)
    return namespace["format_help_text_html"]


class TestHelpSectionFormatting(unittest.TestCase):
    def test_formatter_preserves_commands_and_escapes_html(self):
        fmt = _formatter()
        self.assertEqual(fmt(r"*Заголовок* /delete\_me <скобки> &"), "<b>Заголовок</b> /delete_me &lt;скобки&gt; &amp;")
        self.assertEqual(fmt("*Заголовок* /delete_me"), "<b>Заголовок</b> /delete_me")

    def test_all_static_help_sections_use_html(self):
        fmt = _formatter()
        for name in ("handle_help_section_user", "handle_help_section_features", "handle_help_section_admin"):
            with self.subTest(handler=name):
                node = _function(name)
                text_assignment = next(
                    stmt for stmt in node.body
                    if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "text" for t in stmt.targets)
                )
                text = ast.literal_eval(text_assignment.value)
                formatted = fmt(text)
                self.assertIn("<b>", formatted)
                self.assertNotIn("\\_", formatted)
                self.assertEqual(formatted.count("<b>"), formatted.count("</b>"))
                answer_calls = [
                    n for n in ast.walk(node)
                    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "answer"
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "message"
                ]
                self.assertTrue(answer_calls)
                self.assertTrue(any(
                    any(k.arg == "parse_mode" and isinstance(k.value, ast.Constant) and k.value.value == "HTML"
                        for k in call.keywords)
                    for call in answer_calls
                ))
                if name != "handle_help_section_admin":
                    self.assertIn("/delete_me", formatted)


if __name__ == "__main__":
    unittest.main()
