"""No production DB access: verify DB offload does not block Telegram loop."""
import asyncio
import time
import unittest
from unittest.mock import patch

import db_offload
import collection_scheduler
import collection_announcements


class DBOffloadResponsivenessTests(unittest.TestCase):
    def test_worker_does_not_stop_event_loop(self):
        async def scenario():
            began = asyncio.Event()
            finished = False

            def slow_operation():
                began_loop = began
                # Thread doesn't mutate the asyncio.Event. Delay simulates
                # a slow network SQL call and must not block loop scheduling.
                time.sleep(0.12)
                return 42

            task = asyncio.create_task(db_offload.run_background_db(slow_operation))
            await asyncio.sleep(0.02)
            still_running = not task.done()
            value = await task
            return still_running, value

        self.assertEqual(asyncio.run(scenario()), (True, 42))

    def test_scheduled_expiry_executes_db_in_worker(self):
        class FakeDB:
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc, tb):
                pass
            def expire_primary_payment_drafts(self):
                return []
            def expire_unsubmitted_collection_two(self):
                return {"entries": 0, "topups": 0, "profiles": []}

        async def scenario():
            with patch.object(collection_scheduler, "Database", return_value=FakeDB()):
                first = await db_offload.run_background_db(
                    collection_scheduler._expire_primary_drafts)
                second = await db_offload.run_background_db(
                    collection_scheduler._expire_second_drafts)
            return first, second

        first, second = asyncio.run(scenario())
        self.assertEqual(first, [])
        self.assertEqual(second["profiles"], [])

    def test_recruitment_snapshot_keeps_one_database_session(self):
        class FakeDB:
            calls = 0
            def __enter__(self):
                FakeDB.calls += 1
                return self
            def __exit__(self, exc_type, exc, tb):
                pass
            def get_setting(self, key, default):
                return "{}"

        with (patch.object(collection_announcements, "Database", FakeDB),
              patch.object(collection_announcements, "_day_capacity", return_value={"open": False}),
              patch.object(collection_announcements, "_evening_capacity", return_value={"open": False})):
            day, evening, last = asyncio.run(db_offload.run_background_db(
                collection_announcements._load_recruitment_snapshot))
        self.assertEqual(FakeDB.calls, 1)
        self.assertFalse(day["open"])
        self.assertFalse(evening["open"])
        self.assertEqual(last, {})


if __name__ == "__main__":
    unittest.main()
