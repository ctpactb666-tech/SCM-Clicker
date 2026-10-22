"""Verify that collection 2 publication paths use lossless pagination."""
import ast
from pathlib import Path
import unittest


class CollectionRosterIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (Path(__file__).resolve().parents[1] / "handlers.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def test_roster_builder_does_not_truncate(self):
        function = next(n for n in self.tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and n.name == "collection_two_roster_text")
        returns = [n for n in ast.walk(function) if isinstance(n, ast.Return)]
        self.assertEqual(len(returns), 1)
        self.assertIsInstance(returns[0].value, ast.Name)
        self.assertEqual(returns[0].value.id, "result")

    def test_admin_preview_and_topic_publication_are_paginated(self):
        self.assertIn("for page in split_roster_message(roster):", self.source)
        self.assertIn("for page in split_roster_message(announcements[status]):", self.source)
        self.assertNotIn("announcements[status][:3950]", self.source)
        self.assertNotIn('return result[:3950] + ("\\n… список сокращён"', self.source)


if __name__ == "__main__":
    unittest.main()
