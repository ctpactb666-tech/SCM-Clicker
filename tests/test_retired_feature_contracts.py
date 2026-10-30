"""Retired SCM features must not silently re-enter live Telegram flows.

These are source-level contracts; they must not access production databases.
"""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parent.parent


class RetiredFeatureContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.handlers = (ROOT / "handlers.py").read_text(encoding="utf-8")
        cls.keyboards = (ROOT / "keyboards.py").read_text(encoding="utf-8")
        cls.clicker = (ROOT / "clicker_api.py").read_text(encoding="utf-8")
        cls.bot = (ROOT / "bot.py").read_text(encoding="utf-8")

    def test_old_collection_actions_are_disabled(self):
        src = self.handlers
        self.assertIn('F.data.startswith("usercol_")', src)
        self.assertIn('F.data.startswith("admin_usercol_")', src)
        self.assertIn('deep_link_arg.startswith("usercol")', src)
        for marker in ("def usercol_votelaunch(", "def usercol_approve(",
                       "def usercol_join_entry(", "finalize_user_collection_vote",
                       "waiting_usercol_vote_duration"):
            self.assertNotIn(marker, src)

    def test_official_collections_and_economy_remain(self):
        src = self.handlers
        for marker in ("def build_profile_view(", "def mark_collection_opened(",
                       "def game_reminder_watchdog(", "credit_completed_primary_round",
                       "get_collection_entry(2, user_id)"):
            self.assertIn(marker, src)
        self.assertIn("clicker_gift_purchases", self.clicker)
        self.assertIn("clicker_friends", self.clicker)

    def test_removed_noop_paths(self):
        src = self.handlers
        self.assertNotIn("mark_collection_closed_early", src)
        self.assertNotIn("maybe_post_plus_weekly_stats", src)
        self.assertNotIn("db.add_participation_history(", src)
        self.assertNotIn("show_send_plus =", src)
        self.assertNotIn("get_expired_user_collection_votes", src)
        self.assertNotIn("cleanup_legacy_voice_assistant_data", self.bot)
        self.assertNotIn("'gifts','achievements'", self.clicker)
        self.assertNotIn("usercol_text:", self.keyboards)
        self.assertNotIn("def render_plus_reset_pick_page(", src)
        self.assertNotIn("def _resolve_plus_reset_request(", src)
        self.assertNotIn("def plus_reset_pick_list(", self.keyboards)
        self.assertIn("db.admin_grant_points(", src)


if __name__ == "__main__":
    unittest.main()
