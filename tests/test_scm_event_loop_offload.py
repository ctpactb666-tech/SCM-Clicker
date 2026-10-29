"""Ensure periodic SCM maintenance and board updates never run ORM on the event loop."""
import inspect
import unittest
import handlers


class ScheduledDbOffloadTests(unittest.TestCase):
    def test_primary_board_reads_and_writes_in_db_worker(self):
        source = inspect.getsource(handlers.update_party_slots_message)
        self.assertIn('await _run_bot_db(\n             _primary_slots_board_snapshot)', source)
        self.assertIn('_run_bot_db(_set_primary_slots_message_id', source)
        self.assertNotIn('with Database() as db:', source)

    def test_second_board_db_offloaded_without_losing_round_guard(self):
        source = inspect.getsource(handlers.update_collection_two_slots_message)
        self.assertIn('_run_bot_db(_second_slots_board_snapshot)', source)
        self.assertIn('_run_bot_db(_clear_closed_second_slots_board', source)
        self.assertIn('_save_open_second_slots_board', source)
        self.assertNotIn('with Database() as db:', source)
        self.assertIn('current.status != "open"',
                      inspect.getsource(handlers._save_open_second_slots_board))

    def test_scheduled_checks_and_persistence_offloaded(self):
        for name in ('nickname_commands_watchdog',
                     'publish_nickname_commands_if_due',
                     'maybe_post_daily_checkin'):
            with self.subTest(name=name):
                source = inspect.getsource(getattr(handlers, name))
                self.assertNotIn('with Database() as db:', source)
                self.assertIn('await _run_bot_db(', source)

    def test_checkin_daily_barrier_and_commit_preserved(self):
        source = inspect.getsource(handlers._daily_checkin_post_snapshot)
        self.assertIn("get_last_checkin_post_date() == today_str", source)
        save = inspect.getsource(handlers._persist_daily_checkin_post)
        self.assertIn('db.db.commit()', save)
        self.assertIn('Database._settings_cache', save)


if __name__ == '__main__':
    unittest.main()
