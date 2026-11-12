"""Persistent group moderation rules, fifteen-minute journal and superadmin UI."""
import asyncio
import hashlib
import json
import re
import time
import unicodedata
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import text, Column, Integer, BigInteger, Float, String, Text, Boolean, UniqueConstraint, Index
import models
from utils import is_super_admin

router = Router(name='group_automoderation')
SETTING = 'scm_group_automoderation'
DEFAULT = {'enabled':True,'emojis':['🤡'],'words':[],'minutes':30,'history_minutes':15}
_cache = None
_cache_at = 0


class RecentEvent(models.Base):
    __tablename__ = 'scm_moderation_recent'
    __table_args__ = (UniqueConstraint('chat_id','user_id','message_id','kind',name='uq_mod_recent_event'), Index('ix_mod_recent_age','at'), Index('ix_mod_recent_user','chat_id','user_id','at'))
    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    user_id = Column(BigInteger, nullable=False)
    message_id = Column(BigInteger, nullable=False)
    kind = Column(String(12), nullable=False)
    at = Column(Float, nullable=False)
    body = Column(Text, nullable=False, default='')
    target_id = Column(BigInteger, nullable=True)
    display_name = Column(String(200), nullable=False, default='Пользователь')
    thread_id = Column(BigInteger, nullable=True)
    handled = Column(Boolean, nullable=False, default=False)
    deleted = Column(Boolean, nullable=False, default=False)


def init_storage():
    RecentEvent.__table__.create(bind=models.engine, checkfirst=True)


def clean_config(raw):
    value={**DEFAULT,**raw}
    value['enabled']=bool(value['enabled'])
    value['emojis']=list(dict.fromkeys(str(v).strip() for v in value.get('emojis',[]) if str(v).strip()))[:40]
    value['words']=list(dict.fromkeys(str(v).strip() for v in value.get('words',[]) if str(v).strip()))[:100]
    value['minutes']=max(1,min(180,int(value['minutes'])))
    value['history_minutes']=max(1,min(15,int(value['history_minutes'])))
    return value


def config(fresh=False):
    global _cache,_cache_at
    if not fresh and _cache is not None and time.monotonic()-_cache_at<2:return {**_cache,'emojis':list(_cache['emojis']),'words':list(_cache['words'])}
    with models.SessionLocal() as db:
        raw=db.query(models.Settings.value).filter_by(key=SETTING).scalar()
    _cache=clean_config(json.loads(raw) if raw else {})
    _cache_at=time.monotonic()
    return {**_cache,'emojis':list(_cache['emojis']),'words':list(_cache['words'])}


def save_config(action,value=None):
    global _cache,_cache_at
    # Settings rows are included in the existing SCM exports/backups.
    with models.SessionLocal() as db:
        if db.get_bind().dialect.name=='postgresql':db.execute(text('SELECT pg_advisory_xact_lock(:k)'),{'k':-716327800})
        row=db.query(models.Settings).filter_by(key=SETTING).with_for_update().first()
        data=clean_config(json.loads(row.value) if row else {})
        if action=='toggle':data['enabled']=not data['enabled']
        elif action in ('add_emoji','add_word'):
            key='emojis' if action=='add_emoji' else 'words';limit=40 if key=='emojis' else 100
            if not any(normalized(value)==normalized(v) for v in data[key]):
                if len(data[key])>=limit:raise ValueError('Список заполнен. Удалите ненужный пункт.')
                data[key].append(value)
        elif action in ('del_emoji','del_word'):
            key='emojis' if action=='del_emoji' else 'words';data[key]=[v for v in data[key] if item_token(v)!=value]
        elif action in ('minutes','history_minutes'):data[action]=int(value)
        data=clean_config(data)
        if row:row.value=json.dumps(data,ensure_ascii=False)
        else:db.add(models.Settings(key=SETTING,value=json.dumps(data,ensure_ascii=False)))
        db.commit()
    _cache=data;_cache_at=time.monotonic();return data


def normalized(text):
    return unicodedata.normalize('NFKC',text or '').casefold().replace('ё','е').replace('\ufe0f','').replace('\ufe0e','')


def matches(body,settings,reaction=False):
    text=normalized(body)
    if reaction:
        try:values=json.loads(body)
        except (ValueError,TypeError):values=[]
        return any(normalized(e)==normalized(v) for v in values for e in settings['emojis'])
    if any(normalized(v) in text for v in settings['emojis']):return True
    for word in settings['words']:
        value=normalized(word)
        if not value:continue
        left=r'(?<!\w)' if value[0].isalnum() else '';right=r'(?!\w)' if value[-1].isalnum() else ''
        if re.search(left+re.escape(value)+right,text):return True
    return False


def record(chat_id,uid,mid,kind,at,body,target_id=None,name='Пользователь',thread_id=None):
    with models.SessionLocal() as db:
        row=db.query(RecentEvent).filter_by(chat_id=chat_id,user_id=uid,message_id=mid,kind=kind).first()
        if row is None:
            row=RecentEvent(chat_id=chat_id,user_id=uid,message_id=mid,kind=kind,at=at,body=body[:4096],target_id=target_id,display_name=name[:200],thread_id=thread_id);db.add(row)
        elif at>row.at or (at==row.at and body!=row.body):
            row.at=at;row.body=body[:4096];row.target_id=target_id;row.display_name=name[:200];row.thread_id=thread_id;row.handled=False
        elif target_id and not row.target_id:row.target_id=target_id
        db.flush();event_id=row.id;db.commit();return event_id


def prune(now):
    with models.SessionLocal() as db:
        db.query(RecentEvent).filter(RecentEvent.at<now-900).delete(synchronize_session=False);db.commit()


def recent(now):
    with models.SessionLocal() as db:
        db.query(RecentEvent).filter(RecentEvent.at<now-900).delete(synchronize_session=False)
        rows=db.query(RecentEvent).filter(RecentEvent.at>=now-900,RecentEvent.handled==False).order_by(RecentEvent.at).all()
        result=[{c.name:getattr(r,c.name) for c in RecentEvent.__table__.columns} for r in rows];db.commit();return result


def messages_for(chat_id,uid,cutoff):
    with models.SessionLocal() as db:
        return [(r.id,r.message_id) for r in db.query(RecentEvent).filter(RecentEvent.chat_id==chat_id,RecentEvent.user_id==uid,RecentEvent.kind=='message',RecentEvent.at>=cutoff,RecentEvent.deleted==False).order_by(RecentEvent.at.desc()).all()]


def mark(ids,field):
    if not ids:return
    with models.SessionLocal() as db:
        db.query(RecentEvent).filter(RecentEvent.id.in_(ids)).update({field:True},synchronize_session=False);db.commit()


def item_token(value):return hashlib.sha256(value.encode()).hexdigest()[:12]


class EditRule(StatesGroup):
    value = State()


def keyboard(cfg,section='home'):
    rows=[]
    if section=='home':
        rows=[[InlineKeyboardButton(text='🟢 Включено' if cfg['enabled'] else '⚪ Выключено',callback_data='amod:toggle')],[InlineKeyboardButton(text=f"Смайлики · {len(cfg['emojis'])}",callback_data='amod:emojis'),InlineKeyboardButton(text=f"Слова · {len(cfg['words'])}",callback_data='amod:words')],[InlineKeyboardButton(text=f"Ограничение · {cfg['minutes']} мин",callback_data='amod:minutes')],[InlineKeyboardButton(text=f"Очистка прошлых · {cfg['history_minutes']} мин",callback_data='amod:history_minutes')],[InlineKeyboardButton(text=f"Проверить последние {cfg['history_minutes']} минут",callback_data='amod:scan')]]
        rows.append([InlineKeyboardButton(text='🔊 Размьютить участника',callback_data='amod:unmute')])
    else:
        key='emojis' if section=='emojis' else 'words';kind='emoji' if key=='emojis' else 'word'
        rows=[[InlineKeyboardButton(text='➕ Добавить смайлик' if key=='emojis' else '➕ Добавить слово или фразу',callback_data='amod:add_'+kind)]]
        rows.extend([InlineKeyboardButton(text='🗑 '+value[:48],callback_data='amod:del_'+kind+':'+item_token(value))] for value in cfg[key])
        rows.append([InlineKeyboardButton(text='‹ К настройкам',callback_data='amod:home')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def settings_text(cfg,section='home'):
    if section=='emojis':return 'Смайлики автомодерации\n\n'+(' '.join(cfg['emojis']) or 'Список пуст.')+'\n\nДля обычного участника за такой ответ или реакцию на администратора применяется ограничение. Администраторы бота и группы освобождены от этого правила.'
    if section=='words':return 'Слова и фразы автомодерации\n\n'+('\n'.join('• '+v for v in cfg['words']) or 'Список пуст.')+'\n\nРегистр не важен. Правило срабатывает, когда обычный участник отвечает администратору бота или группы либо явно упоминает его. Между администраторами эти слова разрешены.'
    return ('Автомодерация группы · '+('включена' if cfg['enabled'] else 'выключена')+f"\n\nОтвет, реакция или явное обращение обычного участника к администратору бота или группы с настроенным смайликом или словом: ограничение на {cfg['minutes']} мин. Бот удаляет сообщения пользователя и его записи за предыдущие {cfg['history_minutes']} мин.\n\nАдминистраторы бота, суперадминистраторы и администраторы группы освобождены от правила. Команда /мут доступна всем этим администраторам и открывает личный список для снятия мьюта. В группе публикуется одно уведомление о нарушении. Проверка истории работает по сообщениям, которые бот получил; анонимного автора реакции Telegram не раскрывает.")


async def render_panel(message,state,section='home',edit=False):
    await state.clear();cfg=await asyncio.to_thread(config)
    kwargs={'text':settings_text(cfg,section),'reply_markup':keyboard(cfg,section),'parse_mode':None}
    if edit:await message.edit_text(**kwargs)
    else:await message.answer(**kwargs)


@router.message(F.chat.type=='private',F.text=='🛡 Автомодерация')
async def panel(message,state:FSMContext):
    if not is_super_admin(message.from_user.id):return
    await render_panel(message,state)


@router.callback_query(F.data.startswith('amod:'))
async def click(callback,state:FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type!='private':
        await callback.answer('Только для суперадминистратора',show_alert=True);return
    await callback.answer()
    action=callback.data.split(':',2)[1]
    if action=='unmute':
        await state.clear()
        from clown_moderation import moderation_service
        if moderation_service:await moderation_service.panel_mute_menu(callback.bot,callback.from_user.id)
        return
    if action in ('home','emojis','words'):
        await render_panel(callback.message,state,action,edit=True);return
    if action in ('add_emoji','add_word','minutes','history_minutes'):
        await state.set_state(EditRule.value);await state.update_data(moderation_field=action)
        prompt={'add_emoji':'Отправьте один смайлик для добавления.','add_word':'Отправьте одно слово или фразу для добавления (до 80 символов).','minutes':'Введите длительность ограничения в минутах: от 1 до 180.','history_minutes':'Введите окно очистки прошлых сообщений: от 1 до 15 минут.'}[action]
        await callback.message.edit_text(prompt,reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Отмена',callback_data='amod:home')]]),parse_mode=None);return
    if action=='scan':
        from clown_moderation import moderation_service
        if moderation_service:
            users,deleted=await moderation_service.scan(callback.bot)
            await callback.message.answer(f'Проверка доступного журнала завершена. Нарушителей: {users}. Удалено сообщений: {deleted}.',parse_mode=None)
        return
    if action=='toggle' or action.startswith('del_'):
        value=callback.data.split(':',2)[2] if action.startswith('del_') else None
        await asyncio.to_thread(save_config,action,value)
        await render_panel(callback.message,state,'emojis' if action=='del_emoji' else 'words' if action=='del_word' else 'home',edit=True)
        if action=='toggle':
            from clown_moderation import moderation_service
            if moderation_service:await moderation_service.scan(callback.bot)


@router.message(EditRule.value,F.chat.type=='private')
async def input_rule(message,state:FSMContext):
    if not is_super_admin(message.from_user.id):await state.clear();return
    value=(message.text or '').strip();action=(await state.get_data()).get('moderation_field')
    if value in ('Отмена','🔙 Назад к панели','🛡 Автомодерация'):
        await render_panel(message,state);return
    if action=='add_emoji':
        if not 1<=len(value)<=32 or any(c.isalnum() or c.isspace() for c in value) or not any(ord(c)>=0x2300 for c in value):
            await message.answer('Пришлите один смайлик без текста.',parse_mode=None);return
    elif action=='add_word':
        if not 1<=len(value)<=80 or '\n' in value:
            await message.answer('Пришлите одно слово или фразу до 80 символов.',parse_mode=None);return
    elif action in ('minutes','history_minutes'):
        maximum=180 if action=='minutes' else 15
        if not value.isdigit() or not 1<=int(value)<=maximum:
            await message.answer(f'Введите число от 1 до {maximum}.',parse_mode=None);return
    else:await state.clear();return
    try:await asyncio.to_thread(save_config,action,value)
    except ValueError as exc:await message.answer(str(exc),parse_mode=None);return
    await render_panel(message,state,'emojis' if action=='add_emoji' else 'words' if action=='add_word' else 'home')
    from clown_moderation import moderation_service
    if moderation_service:await moderation_service.scan(message.bot)
