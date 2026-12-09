"""Launch a fully configured slot-two draft only after publishing a new announcement."""
import hashlib
import json
import re
from party_android_chat import ChatError


def fingerprint(slot):
    return hashlib.sha256(json.dumps([slot.id, slot.status, slot.mode, slot.chat_id,
        slot.topic_id, slot.announcement_message_id, slot.settings_json, str(slot.updated_at)],
        ensure_ascii=False).encode()).hexdigest()


def validate(db, slot):
    from config import config
    from collector_config import validate_collector
    from models import CollectionEntry, CollectionTopup
    if not slot or slot.status != 'draft' or slot.mode not in ('auto','manual','test') or not slot.chat_id or not slot.topic_id:
        raise ValueError('Нужен подготовленный сбор №2 с привязанным топиком')
    chat = int(db._primary_live_setting('welcome_chat_id','') or config.REQUIRED_CHAT_ID_INT or 0)
    topic = int(db._primary_live_setting('welcome_topic_id','') or config.TOPIC_ID or 0)
    if (slot.chat_id,slot.topic_id)==(chat,topic): raise ValueError('Нужен отдельный топик сбора №2')
    if db.db.query(CollectionEntry).filter_by(collection_id=slot.id).count(): raise ValueError('В подготовке остались заявки')
    if db.db.query(CollectionTopup).filter_by(collection_id=slot.id).filter(CollectionTopup.status.in_(['pending_review','awaiting_receipt'])).count(): raise ValueError('В подготовке остались докупки')
    raw=json.loads(slot.settings_json or '{}')
    if not isinstance(raw,dict): raise ValueError('Некорректные настройки')
    validate_collector(raw.get('collector_nick'),raw.get('collector_tag'))
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',str(raw.get('start_time',''))): raise ValueError('Укажите время')
    if not isinstance(raw.get('announcement_text'),str) or not 1<=len(raw['announcement_text'].strip())<=3000: raise ValueError('Укажите анонс')
    for k,low,high in [('max_donat',0,1000),('max_ruby',0,1000),('max_guest',0,1000),('max_tickets',0,1000000),('min_tickets',0,1000),('min_ruby',0,1000),('ticket_price',1,1000000),('ruby_price',1,1000000)]:
        if type(raw.get(k)) is not int or not low<=raw[k]<=high: raise ValueError('Проверьте настройку '+k)
    if not (raw['max_donat'] or raw['max_ruby']): raise ValueError('Нет платных ролей')
    if raw['max_donat'] and (not 1<=raw['min_tickets']<=raw['max_tickets'] or not str(raw.get('payment_details') or '').strip()): raise ValueError('Проверьте билеты и реквизиты')
    if raw['max_ruby'] and not raw['min_ruby']: raise ValueError('Проверьте минимум алмазов')
    mode=raw.get('guest_admission_mode')
    if mode not in ('none','random','e','legacy') or (mode=='random' and not raw['max_donat']) or (mode=='e' and (type(raw.get('guest_e_cost')) is not int or not 1<=raw['guest_e_cost']<=10**9)):
        raise ValueError('Проверьте режим гостей')
    if raw.get('sponsor_payment_required') is True: raise ValueError('Спонсоры подтверждают алмазы без денежного перевода')
    raw['randomizer_triggered']=False
    for key in ('game_invitation','collector_round_token','last_auto_open_date'): raw.pop(key,None)
    raw.update(test_mode=(slot.mode=='test'), allow_donat=bool(raw['max_donat']),allow_ruby=bool(raw['max_ruby']),sponsor_payment_required=False)
    return raw


def prepare(db, actor, action, data):
    try:
        db._android_check_receipt_admin(actor)
        slot=db.get_collection_slot(2)
        raw=validate(db,slot)
        key=fingerprint(slot)
        if action=='open_preview': return dict(slot=2,revision=key,time=raw['start_time'],announcement=raw['announcement_text'],mode=slot.mode)
        if data.get('confirm') is not True or not isinstance(data.get('revision'),str): raise ChatError('invalid_confirmation')
        if key!=data['revision']: raise ValueError('Настройки изменились. Обновите экран.')
        return dict(slot=2,revision=key,actor=actor,chat=slot.chat_id,topic=slot.topic_id,mode=slot.mode,settings=raw)
    except PermissionError as e: raise ChatError('forbidden',403) from e
    except ValueError as e: raise ChatError(str(e),409) from e


def commit(plan,message_id):
    if plan['slot']==1:
        from party_android_wizard import commit_primary
        return commit_primary(plan,message_id)
    from database import Database
    try:
        with Database() as db:
            raw=dict(plan['settings'],collector_round_token=str(message_id))
            slot=db.launch_collection_two_from_wizard(mode=plan['mode'],settings=raw,announcement_message_id=message_id,android_actor=plan['actor'],android_revision=plan['revision'])
            return dict(ok=True,slot=2,round=str(message_id),status=slot.status)
    except PermissionError as e: raise ChatError('forbidden',403) from e
    except ValueError as e: raise ChatError(str(e),409) from e


async def publish(plan):
    from aiogram import Bot
    from config import config
    from handlers import scm_collection_announcement_keyboard, with_scm_notification_footer, update_collection_two_slots_message, update_party_slots_message
    from db_offload import run_background_db
    raw=plan['settings']
    slot=plan['slot']
    announcement=f"📣 SCM PARTY — СБОР №{slot}\n🕒 Время: {raw['start_time']}\n\n{raw['announcement_text']}"
    if raw['max_donat']: announcement+=f"\n🎫 Минимум билетов для дилера: {raw['min_tickets']}"
    if raw['max_ruby']: announcement+=f"\n💎 Минимум алмазов для участия: {raw['min_ruby']}"
    async with Bot(token=config.BOT_TOKEN).context() as bot:
        me=await bot.get_me()
        sent=await bot.send_message(plan['chat'],with_scm_notification_footer(announcement),message_thread_id=plan['topic'],reply_markup=scm_collection_announcement_keyboard(slot,me.username),parse_mode=None)
        try:
            result=await run_background_db(commit,plan,sent.message_id)
        except (ChatError,):
            try: await bot.delete_message(plan['chat'],sent.message_id)
            except Exception: pass
            raise
        try: result['board_refresh']=bool(await (update_party_slots_message(bot) if slot==1 else update_collection_two_slots_message(bot)))
        except Exception: result['board_refresh']=False
        return result
