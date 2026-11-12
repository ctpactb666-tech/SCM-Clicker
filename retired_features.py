"""One-time data migrations for removed features. No handlers or moderation."""
import asyncio
import logging
import math
import time
from aiogram.methods.base import TelegramMethod
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import text, or_
from models import SessionLocal, Settings

log = logging.getLogger(__name__)
DONE = 'migration_retired_chat_penalties_v1'
PREFIXES = ('clown_mute:', 'clown_target:', 'clown_pardon:', 'mod_root_name:')
PERMISSIONS = ('can_send_messages','can_send_audios','can_send_documents',
               'can_send_photos','can_send_videos','can_send_video_notes',
               'can_send_voice_notes','can_send_polls','can_send_other_messages',
               'can_add_web_page_previews','can_react_to_messages','can_edit_tag',
               'can_change_info','can_invite_users','can_pin_messages','can_manage_topics')


class ReadMember(TelegramMethod[dict]):
    __returning__ = dict
    __api_method__ = 'getChatMember'
    chat_id: int
    user_id: int


class ReadChat(TelegramMethod[dict]):
    __returning__ = dict
    __api_method__ = 'getChat'
    chat_id: int


class RestorePermissions(TelegramMethod[bool]):
    # Preserve the reaction permission on the installed aiogram 3.2.
    __returning__ = bool
    __api_method__ = 'restrictChatMember'
    chat_id: int
    user_id: int
    permissions: dict
    until_date: int = 0
    use_independent_chat_permissions: bool = True


def read_legacy():
    with SessionLocal() as db:
        if db.query(Settings.value).filter_by(key=DONE).scalar() == 'done':return None
        rows=db.query(Settings.key,Settings.value).filter(or_(
            Settings.key.startswith('clown_'),Settings.key.startswith('mod_root_name:'),
            Settings.key=='scm_group_automoderation')).all()
    return {key:value for key,value in rows
            if key.startswith(PREFIXES) or key=='scm_group_automoderation'}


def commit_cleanup(keys, pending):
    with SessionLocal() as db:
        if keys:db.query(Settings).filter(Settings.key.in_(keys)).delete(synchronize_session=False)
        db.execute(text('DROP TABLE IF EXISTS scm_moderation_recent'))
        if not pending:
            row=db.query(Settings).filter_by(key=DONE).first()
            if row:row.value='done'
            else:db.add(Settings(key=DONE,value='done'))
        db.commit()


async def cleanup_retired_chat_penalties(bot):
    """Lift only matching legacy restrictions; never clear somebody else's ban.

    A Telegram error leaves that timer available for retry on next startup.
    Completed migrations do not call Telegram again or monitor new messages.
    """
    legacy=await asyncio.to_thread(read_legacy)
    if legacy is None:return
    now=time.time();remove=[];pending=0;restored=0
    for key,value in legacy.items():
        if not key.startswith('clown_mute:'):
            remove.append(key);continue
        try:
            _,chat,uid=key.split(':');chat_id=int(chat);user_id=int(uid);until=float(value)
        except (ValueError,TypeError):
            remove.append(key);continue
        if not math.isfinite(until) or until<=now:
            remove.append(key);continue
        try:
            member=await bot(ReadMember(chat_id=chat_id,user_id=user_id))
            if (member.get('status')=='restricted'
                    and abs(member.get('until_date',0)-int(until))<=1
                    and member.get('can_send_messages') is False):
                chat=await bot(ReadChat(chat_id=chat_id));defaults=chat.get('permissions')
                if not isinstance(defaults,dict):raise ValueError('Group defaults unavailable')
                rights={name:bool(defaults.get(name,False)) for name in PERMISSIONS}
                for name,fallback in (('can_react_to_messages','can_send_messages'),
                        ('can_edit_tag','can_pin_messages'),('can_manage_topics','can_pin_messages')):
                    if name not in defaults:rights[name]=rights[fallback]
                await bot(RestorePermissions(chat_id=chat_id,user_id=user_id,permissions=rights))
                actual=await bot(ReadMember(chat_id=chat_id,user_id=user_id))
                if actual.get('status')=='restricted':
                    checked=PERMISSIONS[:11]
                    if any(actual.get(name) is not rights[name] for name in checked):
                        raise ValueError('Telegram did not confirm restored permissions')
                elif actual.get('status') not in ('member','administrator','creator'):
                    raise ValueError('Telegram returned unexpected membership')
                restored+=1
            # A changed deadline belongs to a newer/manual restriction. Keep it.
            remove.append(key)
        except (TelegramAPIError,ValueError) as exc:
            pending+=1
            log.warning('SCM_RETIRED_PENALTY_CLEANUP_PENDING chat=%s uid=%s error=%s',chat_id,user_id,exc)
    await asyncio.to_thread(commit_cleanup,remove,pending)
    log.info('SCM_RETIRED_CHAT_PENALTIES_REMOVED restored=%s pending=%s',restored,pending)
