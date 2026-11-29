"""Bounded executor for ORM work that must never block Telegram's event loop.

Create/close each SQLAlchemy Database session INSIDE the worker. Never pass
sessions across threads. Work is still awaited before subsequent Telegram
side effects, preserving collection ordering and backup correctness.
"""
import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor

_logger = logging.getLogger(__name__)
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="scm-background-db")
_last_slow_log = {}


async def run_background_db(operation, *args):
    loop = asyncio.get_running_loop()
    queued_at = time.monotonic()

    def invoke():
        worker_started = time.monotonic()
        try:
            return operation(*args)
        finally:
            now = time.monotonic()
            elapsed = (now - queued_at) * 1000
            name = getattr(operation, "__name__", "background")
            if elapsed >= 1000 and now - _last_slow_log.get(name, -1e9) >= 60:
                _last_slow_log[name] = now
                _logger.warning(
                    "SLOW_BACKGROUND_DB operation=%s duration_ms=%.0f queue_ms=%.0f work_ms=%.0f",
                    name, elapsed, (worker_started-queued_at)*1000,
                    (now-worker_started)*1000,
                )
    return await loop.run_in_executor(_EXECUTOR, invoke)
