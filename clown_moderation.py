"""Group moderation for configured reactions/words aimed at SCM administration.

Intercept raw Update before aiogram 3.2 dispatch: this version preserves reaction
updates as extra fields but cannot route their event type itself. No SDK upgrade
or additional polling process is needed. Telegram supplies no target author in a
reaction update, so remember administrator message IDs as the bot receives them.
"""
import asyncio
import html
import json
import logging
import time
import weakref
from collections import OrderedDict
from pathlib import Path
from aiogram import BaseMiddleware
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.methods import SendMessage
from aiogram.methods.base import TelegramMethod
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter, TelegramNetworkError
from models import SessionLocal, Settings
from utils import is_super_admin, is_admin
import moderation_rules as rules

moderation_service = None

log = logging.getLogger(__name__)
DURATION = 30 * 60
MUTE_VIDEO_PATH = Path(__file__).resolve().parent / "Muth.mp4"
_video_ids = OrderedDict()
_locks = weakref.WeakValueDictionary()


class DeleteUserReaction(TelegramMethod[bool]):
    __returning__ = bool
    __api_method__ = 'deleteMessageReaction'
    chat_id: int
    message_id: int
    user_id: int


class RestrictReactions(TelegramMethod[bool]):
    # Keep Bot API 10 permissions intact on the deployed aiogram 3.2.
    __returning__ = bool
    __api_method__ = 'restrictChatMember'
    chat_id: int
    user_id: int
    permissions: dict
    until_date: int
    use_independent_chat_permissions: bool = True


class GetMemberPermissions(TelegramMethod[dict]):
    # The deployed SDK's ChatMemberRestricted model predates reaction rights.
    __returning__ = dict
    __api_method__ = 'getChatMember'
    chat_id: int
    user_id: int


class GetChatPermissions(TelegramMethod[dict]):
    __returning__ = dict
    __api_method__ = 'getChat'
    chat_id: int


class GetGroupAdministrators(TelegramMethod[list[dict]]):
    __returning__ = list[dict]
    __api_method__ = 'getChatAdministrators'
    chat_id: int


def active_mutes(now):
    result = []
    with SessionLocal() as db:
        rows = db.query(Settings.key, Settings.value).filter(
            Settings.key.startswith('clown_mute:')).all()
    for key, value in rows:
        try:
            _, chat, uid = key.split(':')
            until = float(value)
            if until > now:
                result.append((int(chat), int(uid), until))
        except (ValueError, TypeError):
            log.warning('SCM_MODERATION_INVALID_TIMER key=%s', key)
    return result


def target_thread(chat_id, message_id):
    with SessionLocal() as db:
        return db.query(rules.RecentEvent.thread_id).filter_by(
            chat_id=chat_id, message_id=message_id, kind='message').scalar()


def group_ids():
    from config import config
    result = {config.REQUIRED_CHAT_ID_INT} if config.REQUIRED_CHAT_ID_INT else set()
    with SessionLocal() as db:
        for (raw,) in db.query(Settings.value).filter(Settings.key.in_(('welcome_chat_id', 'required_chat_id', 'plus_points_chat_id'))):
            if str(raw).strip().lstrip('-').isdigit():
                result.add(int(raw))
    return {v for v in result if v < 0}


def read_value(key):
    with SessionLocal() as db:
        return db.query(Settings.value).filter_by(key=key).scalar()


def write_value(key, value):
    with SessionLocal() as db:
        if db.get_bind().dialect.name == 'postgresql':
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        statement = insert(Settings.__table__).values(key=key, value=str(value))
        db.execute(statement.on_conflict_do_update(index_elements=['key'], set_={'value': statement.excluded.value}))
        db.commit()


def target_key(chat_id, message_id):
    return f'clown_target:{chat_id}:{message_id}'


def mute_key(chat_id, uid):
    return f'clown_mute:{chat_id}:{uid}'


def release_timer(chat_id, uid, now):
    with SessionLocal() as db:
        for key,value in ((mute_key(chat_id,uid),'0'),
                          (f'clown_pardon:{chat_id}:{uid}',str(now))):
            row=db.query(Settings).filter_by(key=key).first()
            if row:row.value=value
            else:db.add(Settings(key=key,value=value))
        db.query(rules.RecentEvent).filter_by(chat_id=chat_id,user_id=uid).filter(
            rules.RecentEvent.at<=now).update({'handled':True},synchronize_session=False)
        db.commit()


def _remember(cache, key, value, maximum=8192):
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > maximum:
        cache.popitem(last=False)


class ClownModerationMiddleware(BaseMiddleware):
    def __init__(self):
        global moderation_service
        moderation_service=self
        self.scan_lock=asyncio.Lock()
        self.purging=set()
        self.cleanup_at=float("-inf")
        self.groups = set()
        self.groups_at = float('-inf')
        self.mutes = OrderedDict()
        self.targets = OrderedDict()
        self.staff_cache = OrderedDict()

    async def is_staff(self,chat_id,uid,bot,fresh=False):
        if is_super_admin(uid) or await asyncio.to_thread(is_admin,uid):return True
        cached=self.staff_cache.get(chat_id)
        if fresh or cached is None or time.monotonic()-cached[0]>30:
            try:
                members=await bot(GetGroupAdministrators(chat_id=chat_id))
                ids={member['user']['id'] for member in members}
                cached=(time.monotonic(),ids)
                _remember(self.staff_cache,chat_id,cached,128)
            except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError):
                log.warning('SCM_MODERATION_STAFF_CHECK_FAILED chat=%s',chat_id)
                # Unknown roles authorize neither a punishment nor an unmute.
                return None
        return uid in cached[1]

    async def clear_staff_mute(self,bot,chat_id,uid):
        until=await self.deadline(chat_id,uid,time.time())
        if until>time.time():
            await self.unmute(bot,chat_id,uid,int(until),uid)

    async def configured_group(self, chat_id):
        if time.monotonic() - self.groups_at > 30:
            self.groups = await asyncio.to_thread(group_ids)
            self.groups_at = time.monotonic()
        return chat_id in self.groups

    async def remember_target(self, chat_id, message_id, uid):
        key = target_key(chat_id, message_id)
        if self.targets.get(key) != uid:
            await asyncio.to_thread(write_value, key, uid)
            _remember(self.targets, key, uid)

    async def target_author(self, chat_id, message_id):
        key = target_key(chat_id, message_id)
        value = self.targets.get(key)
        if value is None:
            raw = await asyncio.to_thread(read_value, key)
            value = int(raw) if raw and str(raw).isdigit() else 0
            _remember(self.targets, key, value)
        return value

    async def deadline(self, chat_id, uid, now):
        key = mute_key(chat_id, uid)
        cached = self.mutes.get(key)
        # Positive entries expire exactly at the stored deadline; negative hits
        # are short-lived and bounded. All DB work runs outside the event loop.
        if cached and (cached[0] > now or now - cached[1] < 2):
            return cached[0]
        raw = await asyncio.to_thread(read_value, key)
        until = float(raw) if raw else 0
        _remember(self.mutes, key, (until, now))
        return until

    async def penalize(self, chat_id, uid, occurred_at, settings, bot):
        now=time.time();previous=await self.deadline(chat_id,uid,now)
        # Check immunity at the point where a durable penalty is created too.
        if await self.is_staff(chat_id,uid,bot,fresh=True) is not False:
            return False,False,previous
        pardon=await asyncio.to_thread(read_value,f'clown_pardon:{chat_id}:{uid}')
        if pardon and occurred_at<=float(pardon):return False,False,previous
        until=max(previous,occurred_at+settings['minutes']*60)
        if until<=now:return False,False,until
        await asyncio.to_thread(write_value,mute_key(chat_id,uid),until)
        _remember(self.mutes,mute_key(chat_id,uid),(until,now))
        log.info('SCM_AUTOMODERATION chat=%s uid=%s until=%s',chat_id,uid,int(until))
        return True,previous<=now,until

    async def remove(self,bot,chat_id,message_id):
        try:
            await bot.delete_message(chat_id=chat_id,message_id=message_id);return True
        except TelegramRetryAfter as exc:
            if exc.retry_after<=5:
                await asyncio.sleep(exc.retry_after)
                try:
                    await bot.delete_message(chat_id=chat_id,message_id=message_id);return True
                except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter):pass
            log.warning('SCM_MODERATION_DELETE_RATE_LIMIT chat=%s retry=%s',chat_id,exc.retry_after)
        except TelegramBadRequest as exc:
            if 'message to delete not found' in str(exc).lower():return True
            log.warning('SCM_MODERATION_DELETE_FAILED chat=%s message=%s reason=TelegramBadRequest',chat_id,message_id)
        except TelegramForbiddenError:
            log.warning('SCM_MODERATION_DELETE_FAILED chat=%s message=%s reason=TelegramForbiddenError',chat_id,message_id)
        return False

    async def enforce(self,bot,chat_id,uid,until,message_ids=()):
        if await self.deadline(chat_id,uid,time.time())<=time.time():return
        staff=await self.is_staff(chat_id,uid,bot)
        if staff is not False:
            if staff:await self.clear_staff_mute(bot,chat_id,uid)
            return
        async with self.lock(chat_id,uid):
            # A queued update must not reapply a mute just lifted by a director.
            current=await self.deadline(chat_id,uid,time.time())
            if current<=time.time() or current!=until:return
            await self._enforce(bot,chat_id,uid,until,message_ids)

    async def _enforce(self,bot,chat_id,uid,until,message_ids=()):
        # A durable application timer alone cannot prevent Telegram reactions.
        permissions={key:False for key in (
            'can_send_messages','can_send_audios','can_send_documents',
            'can_send_photos','can_send_videos','can_send_video_notes',
            'can_send_voice_notes','can_send_polls','can_send_other_messages',
            'can_add_web_page_previews','can_react_to_messages')}
        # Telegram treats restrictions shorter than 30 seconds as permanent.
        # Near expiry keep the existing timer and only remove new reactions.
        calls=[]
        if int(until)-time.time()>=30:
            calls.append(RestrictReactions(chat_id=chat_id,user_id=uid,
                permissions=permissions,until_date=int(until)))
        calls.extend(DeleteUserReaction(chat_id=chat_id,user_id=uid,message_id=mid)
                     for mid in set(message_ids))
        for method in calls:
            try:
                await bot(method)
            except TelegramRetryAfter as exc:
                if exc.retry_after<=5:
                    await asyncio.sleep(exc.retry_after)
                    try:
                        await bot(method)
                        continue
                    except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError) as retry_exc:
                        log.warning('SCM_MODERATION_ENFORCE_FAILED method=%s chat=%s uid=%s error=%s',method.__api_method__,chat_id,uid,retry_exc)
                else:log.warning('SCM_MODERATION_ENFORCE_RATE_LIMIT method=%s chat=%s uid=%s retry=%s',method.__api_method__,chat_id,uid,exc.retry_after)
            except (TelegramBadRequest,TelegramForbiddenError,TelegramNetworkError) as exc:
                log.warning('SCM_MODERATION_ENFORCE_FAILED method=%s chat=%s uid=%s error=%s',method.__api_method__,chat_id,uid,exc)
        if any(isinstance(method, RestrictReactions) for method in calls):
            await self.verify_restriction(bot, chat_id, uid, until)

    async def verify_restriction(self, bot, chat_id, uid, until):
        try:
            member = await bot(GetMemberPermissions(chat_id=chat_id,user_id=uid))
        except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError) as exc:
            log.warning('SCM_MODERATION_VERIFY_FAILED chat=%s uid=%s error=%s',chat_id,uid,exc)
            return False
        if (isinstance(member, dict) and member.get('status') == 'restricted'
                and member.get('can_react_to_messages') is False
                and member.get('can_send_messages') is False
                and abs(member.get('until_date', 0) - int(until)) <= 1):
            log.info('SCM_MODERATION_RESTRICTION_VERIFIED chat=%s uid=%s until=%s',chat_id,uid,int(until))
            return True
        log.error('SCM_MODERATION_RESTRICTION_NOT_APPLIED chat=%s uid=%s status=%s can_react=%s expected_until=%s actual_until=%s',
            chat_id,uid,member.get('status') if isinstance(member,dict) else 'unknown',
            member.get('can_react_to_messages') if isinstance(member,dict) else 'unknown',
            int(until),member.get('until_date') if isinstance(member,dict) else None)
        return False

    async def restore_mutes(self, bot):
        # Handled violations no longer appear in the recent-event scan. Restore
        # their Telegram restrictions too, including timers from older versions.
        for chat_id, uid, until in await asyncio.to_thread(active_mutes,time.time()):
            if await self.configured_group(chat_id):
                await self.enforce(bot,chat_id,uid,until)

    async def unmute(self,bot,chat_id,uid,expected_until,admin_id):
        if not await self.configured_group(chat_id) or await self.is_staff(chat_id,admin_id,bot,fresh=True) is not True:
            return 'Снять мьют может только администратор бота или этой группы.'
        async with self.lock(chat_id,uid):
            until=await self.deadline(chat_id,uid,time.time())
            if until<=time.time():return 'Мьют уже закончился или был снят.'
            if int(until)!=expected_until:return 'Мьют изменился. Открой /мут заново.'
            try:
                member=await bot(GetMemberPermissions(chat_id=chat_id,user_id=uid))
                status=member.get('status')
                if status in ('left','kicked'):
                    return 'Участник вышел или заблокирован в группе. Размьют не возвращает его в чат.'
                if status=='restricted':
                    chat=await bot(GetChatPermissions(chat_id=chat_id))
                    defaults=chat.get('permissions')
                    if not isinstance(defaults,dict):
                        return 'Telegram не вернул обычные права группы. Повтори /мут позже.'
                    # Restore ordinary member rights, not extra powers to pin,
                    # change chat info or manage topics that the bot may lack.
                    keys=('can_send_messages','can_send_audios','can_send_documents',
                        'can_send_photos','can_send_videos','can_send_video_notes',
                        'can_send_voice_notes','can_send_polls','can_send_other_messages',
                        'can_add_web_page_previews','can_react_to_messages','can_edit_tag',
                        'can_change_info','can_invite_users','can_pin_messages','can_manage_topics')
                    permissions={key:bool(defaults.get(key,False)) for key in keys}
                    for key,fallback in (('can_react_to_messages','can_send_messages'),
                                         ('can_edit_tag','can_pin_messages'),('can_manage_topics','can_pin_messages')):
                        if key not in defaults:permissions[key]=permissions[fallback]
                    await bot(RestrictReactions(chat_id=chat_id,user_id=uid,
                        permissions=permissions,until_date=0))
                    actual=await bot(GetMemberPermissions(chat_id=chat_id,user_id=uid))
                    verified=actual.get('status') in ('member','administrator','creator')
                    if actual.get('status')=='restricted':
                        checked=[key for key in keys if key.startswith('can_send_') or key in
                                 ('can_add_web_page_previews','can_react_to_messages')]
                        verified=all(actual.get(key) is permissions[key] for key in checked)
                    if not verified:
                        return 'Telegram пока не подтвердил снятие мьюта. Нажми кнопку ещё раз.'
                elif status not in ('member','administrator','creator'):
                    return 'Не удалось определить ограничения участника. Повтори /мут позже.'
                # Normal members/admins may still have an application-only mute.
            except TelegramRetryAfter as exc:
                return f'Telegram просит подождать {exc.retry_after} сек. Затем нажми кнопку ещё раз.'
            except TelegramNetworkError:
                return 'Нет подтверждения от Telegram. Нажми кнопку ещё раз — бот проверит состояние.'
            except (TelegramBadRequest,TelegramForbiddenError) as exc:
                log.warning('SCM_MODERATION_UNMUTE_FAILED chat=%s uid=%s admin=%s error=%s',chat_id,uid,admin_id,exc)
                return f'Не удалось снять ограничения. Ответ Telegram: {exc.message[:250]}'
            now=time.time()
            await asyncio.to_thread(release_timer,chat_id,uid,now)
            _remember(self.mutes,mute_key(chat_id,uid),(0,now))
            log.info('SCM_MODERATION_UNMUTED chat=%s uid=%s admin=%s',chat_id,uid,admin_id)
            return '✅ Мьют снят. Участник снова может писать и ставить реакции по правилам группы.'

    async def private_mute_reply(self,bot,chat_id,owner,text,markup=None,thread_id=None,callback_id=None,private=False):
        # Never publish the list as an ordinary group message.
        if private:
            await bot.send_message(chat_id=owner,text=text,reply_markup=markup,parse_mode=None)
            return
        try:
            sent=await bot(SendMessage(chat_id=chat_id,text=text,parse_mode=None,
                message_thread_id=thread_id,reply_markup=markup,
                ephemeral_message_parameters={'receiver_user_id':owner,
                    **({'callback_query_id':callback_id} if callback_id else {})}))
            if getattr(sent,'ephemeral_message_id',None):return
            if getattr(sent,'message_id',None):
                await self.remove(bot,chat_id,sent.message_id)
        except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError):
            log.info('SCM_MUTE_PRIVATE_GROUP_REPLY_UNAVAILABLE chat=%s uid=%s',chat_id,owner)
        try:
            await bot.send_message(chat_id=owner,text=text,reply_markup=markup,parse_mode=None)
        except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError):
            log.warning('SCM_MUTE_PRIVATE_REPLY_UNAVAILABLE chat=%s uid=%s',chat_id,owner)

    async def panel_mute_menu(self,bot,owner):
        if not is_super_admin(owner):return
        groups=await asyncio.to_thread(group_ids)
        entries=await asyncio.to_thread(active_mutes,time.time())
        counts={chat:sum(1 for entry in entries if entry[0]==chat) for chat in groups}
        choices=[chat for chat in sorted(groups) if counts[chat]]
        if len(choices)==1:
            await self.mute_menu(bot,choices[0],owner,private=True)
            return
        rows=[]
        for chat_id in choices:
            title=f'Группа {chat_id}'
            try:
                chat=await bot(GetChatPermissions(chat_id=chat_id))
                title=chat.get('title') or title
            except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError):pass
            rows.append([InlineKeyboardButton(text=f'{title[:40]} · {counts[chat_id]}',
                callback_data=f'aum:{owner}:{chat_id}:p:0')])
        await bot.send_message(chat_id=owner,text='Выбери группу для снятия мьюта.' if rows else
            'Действующих мьютов в подключённых группах нет.',parse_mode=None,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None)

    async def mute_menu(self,bot,chat_id,owner,page=0,thread_id=None,callback_id=None,private=False):
        entries=[(uid,until) for chat,uid,until in await asyncio.to_thread(active_mutes,time.time()) if chat==chat_id]
        entries.sort()
        page=max(0,min(page,(len(entries)-1)//8)) if entries else 0
        rows=[]
        for uid,until in entries[page*8:page*8+8]:
            name=f'ID {uid}'
            try:
                member=await bot(GetMemberPermissions(chat_id=chat_id,user_id=uid))
                user=member.get('user',{})
                name=' '.join(v for v in (user.get('first_name'),user.get('last_name')) if v) or name
            except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError):pass
            minutes=max(1,int((until-time.time()+59)//60))
            rows.append([InlineKeyboardButton(text=f'🔊 {name[:40]} · {minutes} мин',
                callback_data=f'aum:{owner}:{chat_id}:u:{uid}:{int(until)}')])
        navigation=[]
        if page:navigation.append(InlineKeyboardButton(text='‹ Назад',callback_data=f'aum:{owner}:{chat_id}:p:{page-1}'))
        if (page+1)*8<len(entries):navigation.append(InlineKeyboardButton(text='Далее ›',callback_data=f'aum:{owner}:{chat_id}:p:{page+1}'))
        if navigation:rows.append(navigation)
        text='🔇 Кого размьютить?\nНажми на участника, чтобы снять мьют.' if entries else 'Действующих мьютов в этом чате нет.'
        await self.private_mute_reply(bot,chat_id,owner,text,
            InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,thread_id,callback_id,private)

    async def mute_callback(self,callback,bot):
        parts=(callback.data or '').split(':')
        try:
            owner,chat_id=int(parts[1]),int(parts[2])
            action=parts[3]
            if action=='u' and len(parts)==6:uid,until=int(parts[4]),int(parts[5])
            elif action=='p' and len(parts)==5:page=int(parts[4])
            else:raise ValueError
        except (ValueError,IndexError):
            await callback.answer('Кнопка устарела. Открой /мут заново.',show_alert=True);return
        if callback.from_user.id!=owner:
            await callback.answer('Открой своё меню командой /мут.',show_alert=True);return
        message=callback.message
        if (not message or message.chat.id not in (chat_id,owner)
                or not await self.configured_group(chat_id)):
            await callback.answer('Этот чат недоступен.',show_alert=True);return
        if await self.is_staff(chat_id,owner,bot,fresh=True) is not True:
            await callback.answer('Только для администратора бота или этой группы.',show_alert=True);return
        await callback.answer()
        thread=getattr(message,'message_thread_id',None) if message.chat.id==chat_id else None
        private=message.chat.type=='private'
        if action=='u':
            result=await self.unmute(bot,chat_id,uid,until,owner)
            await self.private_mute_reply(bot,chat_id,owner,result,thread_id=thread,callback_id=callback.id,private=private)
        else:await self.mute_menu(bot,chat_id,owner,page,thread,callback.id,private)

    async def announce(self,bot,chat_id,uid,name,minutes,thread_id=None):
        label=html.escape(name or 'Пользователь')
        text=f'🔇 <a href="tg://user?id={uid}">{label}</a> замьючен на {minutes} минут за неуважение к администрации.'
        topic={'message_thread_id':thread_id} if thread_id else {}
        # One Telegram message: video above, moderation text in its caption.
        # Reuse Telegram's file_id in this process; replacing the file invalidates
        # the reference. Until the asset is installed, keep the working notice.
        try:
            if MUTE_VIDEO_PATH.is_file():
                stat=MUTE_VIDEO_PATH.stat();key=(bot.id,str(MUTE_VIDEO_PATH),stat.st_size,stat.st_mtime_ns)
                reference=_video_ids.get(key) or FSInputFile(MUTE_VIDEO_PATH,filename='Muth.mp4')
                try:
                    sent=await bot.send_video(chat_id=chat_id,video=reference,caption=text,parse_mode='HTML',supports_streaming=True,request_timeout=90,**topic)
                except TelegramBadRequest as exc:
                    reason=str(exc).lower()
                    if topic and ('thread' in reason or 'topic' in reason):
                        topic={}
                    elif isinstance(reference,str):
                        _video_ids.pop(key,None)
                    else:raise
                    sent=await bot.send_video(chat_id=chat_id,video=FSInputFile(MUTE_VIDEO_PATH,filename='Muth.mp4'),caption=text,parse_mode='HTML',supports_streaming=True,request_timeout=90,**topic)
                file_id=getattr(getattr(sent,'video',None),'file_id',None)
                if isinstance(file_id,str) and file_id:_remember(_video_ids,key,file_id,8)
                return
        except TelegramNetworkError:
            # Delivery can be uncertain after a timeout: do not duplicate it.
            log.warning('SCM_MODERATION_VIDEO_DELIVERY_UNCERTAIN chat=%s uid=%s',chat_id,uid);return
        except (TelegramBadRequest,OSError) as exc:
            log.warning('SCM_MODERATION_VIDEO_FAILED chat=%s uid=%s error=%s; using text notice',chat_id,uid,exc)
        except (TelegramForbiddenError,TelegramRetryAfter):
            log.warning('SCM_MODERATION_NOTICE_FAILED chat=%s uid=%s',chat_id,uid);return
        try:
            await bot.send_message(chat_id=chat_id,text=text,parse_mode='HTML',**topic)
        except (TelegramBadRequest,TelegramForbiddenError,TelegramRetryAfter,TelegramNetworkError):
            log.warning('SCM_MODERATION_NOTICE_FAILED chat=%s uid=%s',chat_id,uid)

    async def purge(self,bot,chat_id,uid,settings):
        if await self.is_staff(chat_id,uid,bot) is not False:return 0
        key=(chat_id,uid)
        if key in self.purging:return 0
        self.purging.add(key);deleted=[]
        try:
            entries=await asyncio.to_thread(rules.messages_for,chat_id,uid,time.time()-settings['history_minutes']*60)
            for record_id,mid in entries:
                async with self.lock(chat_id,uid):
                    if await self.deadline(chat_id,uid,time.time())<=time.time():break
                    if await self.remove(bot,chat_id,mid):deleted.append(record_id)
            await asyncio.to_thread(rules.mark,deleted,'deleted')
            return len(deleted)
        finally:self.purging.discard(key)

    @staticmethod
    def lock(chat_id,uid):
        key=(chat_id,uid);lock=_locks.get(key)
        if lock is None:lock=asyncio.Lock();_locks[key]=lock
        return lock

    async def addressed_author(self,message,bot):
        reply=message.reply_to_message
        # A link to a forum's topic starter is not proof of an addressed reply.
        topic_root=bool(reply and ((message.message_thread_id and
            reply.message_id==message.message_thread_id) or reply.forum_topic_created))
        target=reply.from_user.id if reply and not topic_root and reply.from_user and not reply.sender_chat else None
        if target and await self.is_staff(message.chat.id,target,bot) is True:
            await self.remember_target(message.chat.id,reply.message_id,target);return target
        body=message.text or message.caption or ''
        for entity in message.entities or message.caption_entities or []:
            if entity.type=='text_mention' and entity.user and await self.is_staff(message.chat.id,entity.user.id,bot) is True:return entity.user.id
            if entity.type=='mention':
                # Telegram offsets count UTF-16 code units, including emoji.
                username=body.encode('utf-16-le')[entity.offset*2:(entity.offset+entity.length)*2].decode('utf-16-le').lstrip('@').lower()
                raw=await asyncio.to_thread(read_value,f'mod_root_name:{message.chat.id}:{username}')
                if raw and await self.is_staff(message.chat.id,int(raw),bot) is True:return int(raw)
        return None

    async def scan(self,bot):
        async with self.scan_lock:
            settings=await asyncio.to_thread(rules.config)
            if not settings['enabled']:return 0,0
            await self.restore_mutes(bot)
            now=time.time();events=await asyncio.to_thread(rules.recent,now);cases={}
            for event in events:
                if event['at']<now-settings['history_minutes']*60 or not await self.configured_group(event['chat_id']):continue
                target=event['target_id']
                if not target and event['kind']=='reaction':target=await self.target_author(event['chat_id'],event['message_id'])
                if not target or target==event['user_id'] or not rules.matches(event['body'],settings,event['kind']=='reaction'):continue
                if await self.is_staff(event['chat_id'],event['user_id'],bot) is not False:continue
                if await self.is_staff(event['chat_id'],target,bot) is not True:continue
                key=(event['chat_id'],event['user_id'])
                cases.setdefault(key,[]).append(event)
            users=deleted=0
            for (chat_id,uid),matches in cases.items():
                latest=max(matches,key=lambda v:v['at'])
                async with self.lock(chat_id,uid):
                    active,new,until=await self.penalize(chat_id,uid,latest['at'],settings,bot)
                    await asyncio.to_thread(rules.mark,[v['id'] for v in matches],'handled')
                if active:
                    users+=1
                    reactions=[v['message_id'] for v in matches if v['kind']=='reaction']
                    await self.enforce(bot,chat_id,uid,until,reactions)
                    thread=latest['thread_id']
                    if thread is None and latest['kind']=='reaction':
                        thread=await asyncio.to_thread(target_thread,chat_id,latest['message_id'])
                    if new:await self.announce(bot,chat_id,uid,latest['display_name'],settings['minutes'],thread)
                    deleted+=await self.purge(bot,chat_id,uid,settings)
            return users,deleted

    async def __call__(self,handler,event,data):
        message=getattr(event,'message',None)
        if (message and message.chat.type=='private' and message.text=='🔊 Размьютить участника'):
            if message.from_user and is_super_admin(message.from_user.id):
                state=data.get('state')
                if state:await state.clear()
                await self.panel_mute_menu(data['bot'],message.from_user.id)
            return None
        callback=getattr(event,'callback_query',None)
        if callback and (callback.data or '').startswith('aum:'):
            await self.mute_callback(callback,data['bot']);return None
        command=getattr(event,'message',None)
        if (command and (command.text or '').strip().split('@',1)[0].casefold()=='/мут'
                and command.chat.type in ('group','supergroup')
                and command.from_user and not command.sender_chat):
            if await self.configured_group(command.chat.id) and await self.is_staff(command.chat.id,command.from_user.id,data['bot'],fresh=True) is True:
                if not getattr(command,'ephemeral_message_id',None):
                    await self.remove(data['bot'],command.chat.id,command.message_id)
                await self.mute_menu(data['bot'],command.chat.id,command.from_user.id,
                    thread_id=command.message_thread_id)
            return None
        reaction=getattr(event,'message_reaction',None)
        if reaction is not None:
            raw=reaction if isinstance(reaction,dict) else reaction.model_dump();chat_id=raw.get('chat',{}).get('id');actor=raw.get('user') or {};uid=actor.get('id')
            if not uid or actor.get('is_bot') or not chat_id or not await self.configured_group(chat_id):return None
            staff=await self.is_staff(chat_id,uid,data['bot'])
            if staff is not False:
                if staff:await self.clear_staff_mute(data['bot'],chat_id,uid)
                return None
            settings=await asyncio.to_thread(rules.config)
            until=await self.deadline(chat_id,uid,time.time())
            if settings['enabled'] and until>time.time() and raw.get('new_reaction'):
                await self.enforce(data['bot'],chat_id,uid,until,[raw['message_id']])
                return None
            old={r.get('emoji') for r in raw.get('old_reaction',[]) if r.get('type')=='emoji'}
            added=[r['emoji'] for r in raw.get('new_reaction',[]) if r.get('type')=='emoji' and r.get('emoji') not in old]
            if not added:return None
            stamp=raw.get('date',0);stamp=stamp.timestamp() if hasattr(stamp,'timestamp') else float(stamp)
            target=await self.target_author(chat_id,raw.get('message_id'));settings=await asyncio.to_thread(rules.config)
            body=json.dumps(added,ensure_ascii=False);name=' '.join(v for v in [actor.get('first_name'),actor.get('last_name')] if v) or 'Пользователь'
            new=active=False
            async with self.lock(chat_id,uid):
                record_id=await asyncio.to_thread(rules.record,chat_id,uid,raw['message_id'],'reaction',stamp,body,target,name)
                if settings['enabled'] and target and target!=uid and await self.is_staff(chat_id,target,data['bot']) is True and rules.matches(body,settings,True):
                    active,new,until=await self.penalize(chat_id,uid,stamp,settings,data['bot'])
                    await asyncio.to_thread(rules.mark,[record_id],'handled')
            if active:
                await self.enforce(data['bot'],chat_id,uid,until,[raw['message_id']])
                thread=await asyncio.to_thread(target_thread,chat_id,raw['message_id'])
                if new:await self.announce(data['bot'],chat_id,uid,name,settings['minutes'],thread)
                await self.purge(data['bot'],chat_id,uid,settings)
            return None
        message=getattr(event,'message',None) or getattr(event,'edited_message',None)
        if not message or message.chat.type not in ('group','supergroup') or not message.from_user or message.from_user.is_bot or message.sender_chat or not await self.configured_group(message.chat.id):return await handler(event,data)
        chat_id,uid=message.chat.id,message.from_user.id;settings=await asyncio.to_thread(rules.config)
        staff=await self.is_staff(chat_id,uid,data['bot'])
        if staff is not False:
            if staff:
                await self.remember_target(chat_id,message.message_id,uid)
                if message.from_user.username:await asyncio.to_thread(write_value,f'mod_root_name:{chat_id}:{message.from_user.username.lower()}',uid)
                stamp=message.edit_date or message.date
                stamp=stamp.timestamp() if hasattr(stamp,'timestamp') else float(stamp)
                await asyncio.to_thread(rules.record,chat_id,uid,message.message_id,'message',stamp,
                    message.text or message.caption or '',None,message.from_user.full_name,message.message_thread_id)
                await self.clear_staff_mute(data['bot'],chat_id,uid)
            return await handler(event,data)
        stamp=message.edit_date or message.date;stamp=stamp.timestamp() if hasattr(stamp,'timestamp') else float(stamp)
        target=await self.addressed_author(message,data['bot']);body=message.text or message.caption or '';name=message.from_user.full_name
        active=new=False
        async with self.lock(chat_id,uid):
            record_id=await asyncio.to_thread(rules.record,chat_id,uid,message.message_id,'message',stamp,body,target,name,message.message_thread_id)
            if time.monotonic()-self.cleanup_at>60:
                await asyncio.to_thread(rules.prune,time.time());self.cleanup_at=time.monotonic()
            if settings['enabled'] and await self.deadline(chat_id,uid,time.time())>time.time():
                if await self.remove(data['bot'],chat_id,message.message_id):await asyncio.to_thread(rules.mark,[record_id],'deleted')
                return None
            if settings['enabled'] and target and target!=uid and await self.is_staff(chat_id,target,data['bot']) is True and rules.matches(body,settings):
                active,new,until=await self.penalize(chat_id,uid,stamp,settings,data['bot'])
                if active:
                    await asyncio.to_thread(rules.mark,[record_id],'handled')
                    if await self.remove(data['bot'],chat_id,message.message_id):await asyncio.to_thread(rules.mark,[record_id],'deleted')
        if active:
            await self.enforce(data['bot'],chat_id,uid,until)
            if new:await self.announce(data['bot'],chat_id,uid,name,settings['minutes'],message.message_thread_id)
            # Cleanup releases the user's lock so new messages can be deleted
            # immediately while the historical IDs are being removed.
            await self.purge(data['bot'],chat_id,uid,settings)
            return None
        return await handler(event,data)

