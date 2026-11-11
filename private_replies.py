"""Private group replies, compatible with the installed aiogram 3.2.

Telegram Bot API 10.4: extra fields are passed through by aiogram models.
No global outgoing-message interception: announcements and nickname flows
can never accidentally inherit another user's recipient.
"""
import asyncio
import logging
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage
from aiogram.methods.base import TelegramMethod

log = logging.getLogger(__name__)


class DeleteEphemeralMessage(TelegramMethod[bool]):
    __returning__ = bool
    __api_method__ = 'deleteEphemeralMessage'
    chat_id: int
    receiver_user_id: int
    ephemeral_message_id: int


async def nickname_topic(message):
    """Both the live nickname chat and its topic are excluded, fail closed."""
    if message.chat.type not in ('group', 'supergroup'):
        return False
    def read():
        from handlers import get_nickname_chat_id, get_nickname_topic_id
        return get_nickname_chat_id(), get_nickname_topic_id()
    try:
        chat_id, topic_id = await asyncio.to_thread(read)
    except Exception:
        log.exception('PRIVATE_REPLY_NICKNAME_CONFIG_UNAVAILABLE')
        # Unavailable configuration must not alter a potentially public nickname flow.
        return None
    return message.chat.id == chat_id and message.message_thread_id == topic_id


def is_private_delivery(message):
    return bool(message and (message.chat.type == 'private' or
                            getattr(message, 'ephemeral_message_id', None)))


async def private_reply(message, text, *, callback_query_id=None, **kwargs):
    """Send to one requesting user; never publish a failed private payload.

    Plain group commands require the bot to be a Telegram group admin.
    Non-admin bots may respond to eligible callbacks or ephemeral messages
    for 15 seconds. Telegram does not guarantee ephemeral delivery.
    """
    if message.chat.type not in ('group', 'supergroup'):
        return await message.reply(text, **kwargs)
    excluded = await nickname_topic(message)
    if excluded is True:
        return await message.reply(text, **kwargs)
    user = message.from_user
    if user is None or user.is_bot or message.sender_chat:
        return None
    params = {'receiver_user_id': user.id}
    if callback_query_id:
        params['callback_query_id'] = callback_query_id
    options = dict(kwargs)
    # Telegram reply keyboards do not belong in a private group view.
    markup = options.get('reply_markup')
    if markup is not None and not hasattr(markup, 'inline_keyboard'):
        options.pop('reply_markup', None)
    options.pop('reply_to_message_id', None)
    incoming_id = getattr(message, 'ephemeral_message_id', None)
    if incoming_id:
        options['reply_parameters'] = {'ephemeral_message_id': incoming_id}
    else:
        options.pop('reply_parameters', None)
    try:
        if excluded is None:
            # With unknown topic configuration, keep the answer private via DM.
            options.pop("reply_parameters", None)
            return await message.bot.send_message(user.id, text, **options)
        # Bot.send_message in aiogram 3.2 has a fixed Python signature. Extra
        # Bot API fields must go through a method model and Bot.__call__.
        sent = await message.bot(SendMessage(
            chat_id=message.chat.id, text=text,
            message_thread_id=message.message_thread_id,
            ephemeral_message_parameters=params, **options))
        # A server that ignores unknown parameters must never silently publish
        # a personal answer. Remove such a reply and use the private chat.
        if getattr(sent, 'ephemeral_message_id', None):
            return sent
        try:
            await message.bot.delete_message(sent.chat.id, sent.message_id)
        except (TelegramBadRequest, TelegramForbiddenError):
            log.error('PRIVATE_REPLY_UNEXPECTED_PUBLIC_RESULT_DELETE_FAILED chat=%s', message.chat.id)
    except (TelegramBadRequest, TelegramForbiddenError):
        log.info('EPHEMERAL_REPLY_UNAVAILABLE chat=%s; trying private chat', message.chat.id)
    # No public fallback: inability to deliver privately is not consent to reveal it.
    options.pop('reply_parameters', None)
    try:
        return await message.bot.send_message(user.id, text, **options)
    except (TelegramBadRequest, TelegramForbiddenError):
        log.info('PRIVATE_REPLY_DM_UNAVAILABLE chat=%s user=%s', message.chat.id, user.id)
        return None


async def cleanup_reply(bot, message, delay):
    if message is None or message.chat.type == 'private':
        return  # A DM fallback should remain readable.
    await asyncio.sleep(delay)
    ephemeral_id = getattr(message, 'ephemeral_message_id', None)
    try:
        if ephemeral_id:
            receiver = getattr(message, 'receiver_user', None) or message.from_user
            if receiver:
                await bot(DeleteEphemeralMessage(chat_id=message.chat.id, receiver_user_id=receiver['id'] if isinstance(receiver, dict) else receiver.id,
                                                ephemeral_message_id=ephemeral_id))
        elif message.message_id:
            await bot.delete_message(message.chat.id, message.message_id)
    except (TelegramBadRequest, TelegramForbiddenError):
        pass  # Already expired or deleted.
