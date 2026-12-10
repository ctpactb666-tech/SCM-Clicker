"""Bounded executor for ORM work that must never block Telegram's event loop.

Create/close each SQLAlchemy Database session INSIDE the worker. Never pass
sessions across threads. Work is still awaited before subsequent Telegram
side effects, preserving collection ordering and backup correctness.
"""
import asyncio
import logging
import os
import time
from threading import Lock
from concurrent.futures import ThreadPoolExecutor

_logger = logging.getLogger(__name__)
_WORKERS = max(1, min(32, int(os.getenv("SCM_BACKGROUND_DB_WORKERS", "4"))))
_EXECUTOR = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="scm-background-db")
_active_workers = 0
_worker_lock = Lock()
_last_slow_log = {}
_slow_log_lock = Lock()


async def run_background_db(operation, *args, operation_label=None):
    loop = asyncio.get_running_loop()
    queued_at = time.monotonic()
    name = operation_label or getattr(operation, "__qualname__", getattr(operation, "__name__", "background"))

    def invoke():
        global _active_workers
        worker_started = time.monotonic()
        with _worker_lock:
            _active_workers += 1
            active_at_start = _active_workers
        try:
            return operation(*args)
        finally:
            now = time.monotonic()
            with _worker_lock:
                _active_workers -= 1
            elapsed = (now - queued_at) * 1000
            should_log = False
            if elapsed >= 1000:
                with _slow_log_lock:
                    if now - _last_slow_log.get(name, -1e9) >= 60:
                        _last_slow_log[name] = now
                        should_log = True
            if should_log:
                _logger.warning(
                    "SLOW_BACKGROUND_DB operation=%s duration_ms=%.0f queue_ms=%.0f work_ms=%.0f active_workers=%d worker_limit=%d",
                    name, elapsed, (worker_started-queued_at)*1000,
                    (now-worker_started)*1000, active_at_start, _WORKERS,
                )
    return await loop.run_in_executor(_EXECUTOR, invoke)
