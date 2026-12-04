"""Bounded cache of unavailable private recipients; never changes game registration."""
import time
from collections import OrderedDict
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

_TTL = 6 * 60 * 60
_MAX = 5000
_unavailable = OrderedDict()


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
    reason = failure_reason(chat_id, error)
    if reason:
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
    _unavailable.pop(chat_id, None)


def skipped_delivery(failures, chat_id):
    reason = known_failure(chat_id)
    if reason and failures is not None:
        failures[chat_id] = "cached_" + reason
    return bool(reason)
