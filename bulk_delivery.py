"""Bounded cache of unavailable private recipients; never changes game registration."""
import time
import os
import json
import logging
from pathlib import Path
from collections import OrderedDict
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

_TTL = 6 * 60 * 60
_MAX = 5000
_unavailable = OrderedDict()
_store = None
_dirty = False
_log = logging.getLogger(__name__)


def load_cache(path):
    global _store, _dirty
    _store = Path(path)
    try:
        rows = json.loads(_store.read_text())
        now = time.time()
        for uid, expiry, reason in rows[-_MAX:]:
            if type(uid) is int and uid > 0 and reason in ('blocked', 'missing', 'deactivated') and expiry > now:
                _unavailable[uid] = (time.monotonic() + min(expiry - now, _TTL), reason)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError):
        _log.warning("BULK_DELIVERY_CACHE_LOAD_FAILED")
    _dirty = False


def flush_cache():
    global _dirty
    if not _dirty or _store is None:
        return
    try:
        now = time.monotonic()
        rows = [[uid, time.time() + expiry - now, reason]
                for uid, (expiry, reason) in _unavailable.items() if expiry > now]
        _store.parent.mkdir(parents=True, exist_ok=True)
        tmp = _store.with_suffix('.tmp')
        tmp.write_text(json.dumps(rows))
        os.replace(tmp, _store)
        _dirty = False
    except OSError:
        _log.warning("BULK_DELIVERY_CACHE_SAVE_FAILED")


async def cache_watchdog():
    import asyncio
    load_cache(Path(os.getenv('DATA_DIR', 'data')) / 'bulk_delivery_cache.json')
    try:
        while True:
            await asyncio.sleep(5)
            flush_cache()
    finally:
        flush_cache()



def failure_reason(chat_id, error):
    if type(chat_id) is not int or chat_id <= 0:
        return None
    detail = str(error).lower()
    if isinstance(error, TelegramForbiddenError) and 'bot was blocked by the user' in detail:
        return 'blocked'
    if isinstance(error, (TelegramBadRequest, TelegramForbiddenError)) and 'user is deactivated' in detail:
        return 'deactivated'
    if isinstance(error, (TelegramBadRequest, TelegramForbiddenError)) and any(s in detail for s in (
            'chat not found', "bot can't initiate conversation", 'bot cannot initiate conversation')):
        return 'missing'
    return None


def remember_failure(chat_id, error):
    global _dirty
    reason = failure_reason(chat_id, error)
    if reason:
        _dirty = True
        _unavailable[chat_id] = (time.monotonic() + _TTL, reason)
        _unavailable.move_to_end(chat_id)
        while len(_unavailable) > _MAX:
            _unavailable.popitem(last=False)
    return reason


def known_failure(chat_id):
    value = _unavailable.get(chat_id)
    if value is None:
        return None
    if value[0] <= time.monotonic():
        _unavailable.pop(chat_id, None)
        return None
    return value[1]


def clear_failure(chat_id):
    global _dirty
    if _unavailable.pop(chat_id, None) is not None:
        _dirty = True


def skipped_delivery(failures, chat_id):
    reason = known_failure(chat_id)
    if reason and failures is not None:
        failures[chat_id] = "cached_" + reason
    return bool(reason)
