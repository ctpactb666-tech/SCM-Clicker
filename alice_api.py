"""Alice (Yandex Dialogs) voice interface for SCM Party."""
from __future__ import annotations
import logging
import re
from typing import Any, Dict
from aiohttp import web
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import Database
from models import ParticipantRole
from alice_identity import ensure_alice_code, find_by_alice_code, mark_alice_pending, clear_alice_pending
log = logging.getLogger("scm.alice")

def _text(data: Dict[str, Any]) -> str: return str(data.get("request", {}).get("command") or "").strip()
def _state(data: Dict[str, Any]) -> Dict[str, Any]: return dict(data.get("state", {}).get("session") or {})
def _reply(text: str, state: Dict[str, Any] | None = None, end: bool = False) -> web.Response:
    body={"response":{"text":text[:5000],"tts":text[:5000],"end_session":end},"version":"1.0"}
    if state is not None: body["session_state"]=state
    return web.json_response(body)
def _normalize(s: str) -> str: return re.sub(r"\s+", " ", s.lower().replace("ё","е")).strip()
def _extract_number(s: str) -> int | None:
    m=re.search(r"\b(\d{1,5})\b",s); return int(m.group(1)) if m else None
def _extract_tag(s: str) -> str | None:
    m=re.search(r"(?:тег|тэг)\s*([a-z0-9]{2,20})",s,re.I)
    if m:return m.group(1)
    m=re.fullmatch(r"[a-z0-9]{2,20}",s.strip(),re.I)
    return m.group(0) if m else None
def _role_from_text(s: str) -> str | None:
    n=_normalize(s)
    if "донат" in n:return "donat"
    if "спонсор" in n or "рубин" in n:return "ruby"
    if "гост" in n:return "guest"
    return None

def _status() -> str:
    with Database() as db:
        open_=db.get_setting("collection_open","0")=="1"; date_text=db.get_setting("party_date","Сегодня")
        participants=db.get_all_participants()
        donat=len([p for p in participants if p.role==ParticipantRole.DONAT or p.pending_role==ParticipantRole.DONAT])
        ruby=len([p for p in participants if p.role==ParticipantRole.RUBY or p.pending_role==ParticipantRole.RUBY])
        guest=len([p for p in participants if p.role==ParticipantRole.GUEST])
        from handlers import get_max_donat,get_max_ruby,get_max_guest,get_min_tickets_effective,get_min_ruby_effective
        max_donat=get_max_donat(); max_ruby=get_max_ruby(); max_guest=get_max_guest(); min_tickets=get_min_tickets_effective(); min_ruby=get_min_ruby_effective()
    if not open_: return "Сейчас запись на SCM Party закрыта. Следите за следующим сбором."
    return " ".join([f"Да, запись на SCM Party открыта. {date_text}.",f"Донатеры: свободно {max(0,max_donat-donat)} мест, от {min_tickets} билетов.",f"Спонсоры: свободно {max(0,max_ruby-ruby)} мест, от {min_ruby} рубинов.",f"Гости: занято {guest} из {max_guest}.","Кем вы хотите быть?"])

async def _notify_admin(request: web.Request, participant, role: str, amount: int, alice_code: str):
    bot=request.app.get("bot")
    if not bot:return
    try:
        from handlers import get_all_admin_ids
        label="донатер" if role=="donat" else "спонсор"
        amount_text=f"🎫 Билетов: {amount}" if role=="donat" else f"💎 Алмазов/рубинов: {amount}"
        text=(f"🔔 <b>Новая заявка через Алису</b>\n\n"
              f"👤 {participant.name}\n"
              f"🔑 ID Алисы: <code>{alice_code}</code>\n"
              f"🎟 Роль: <b>{label}</b>\n"
              f"{amount_text}\n\n"
              f"📌 Место предварительно забронировано\n"
              f"⏳ На подтверждение в боте даётся 10 минут.\n\n"
              f"После подтверждения участия клиент получит реквизиты для оплаты и отправит чек в боте.")
        bot_username = None
        try:
            bot_username = (await bot.get_me()).username
        except Exception:
            pass
        bot_username = bot_username or "SCM_Party_bot"
        deep_link = f"https://t.me/{bot_username}?start=alice_{alice_code}"
        markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🤖 Открыть SCM Party Bot для участия",url=deep_link)]])
        message_map = {}
        for aid in get_all_admin_ids():
            try:
                sent = await bot.send_message(int(aid),text,parse_mode="HTML",reply_markup=markup)
                message_map[str(int(aid))] = sent.message_id
            except Exception:
                log.exception("Не удалось уведомить администратора %s",aid)
        with Database() as db:
            db.set_setting(f"alice_pending_admin_messages_{alice_code}", __import__('json').dumps(message_map, ensure_ascii=False))
    except Exception: log.exception("Ошибка уведомления админов")

async def alice_webhook(request: web.Request) -> web.Response:
    try:
        data=await request.json(); command=_text(data); normalized=_normalize(command); state=_state(data); new_session=bool(data.get("session",{}).get("new",False))
        if new_session or not command:return _reply("Привет! Я помогу с записью на SCM Party. Спросите: есть ли сегодня запись на пати?",{})
        if normalized in {"помощь","что ты умеешь","что умеешь"}:return _reply("Я могу проверить запись на SCM Party и принять заявку. Для заявки нужен ваш персональный пятизначный ID Алисы из профиля SCM Party Bot.",state)
        if any(x in normalized for x in ("есть сегодня","есть запись","есть места","кто записан","пати сегодня","на пати")) and not state.get("role"):return _reply(_status(),state)
        role=state.get("role") or _role_from_text(command)
        if not role:return _reply("Есть три варианта: донатер, спонсор или гость. Кем хотите быть?",state)
        if not state.get("role"):
            state["role"]=role
            if role=="guest":return _reply("Хорошо. Назовите ваш персональный пятизначный ID Алисы из профиля SCM Party Bot.",state)
            if role=="donat":return _reply("Хорошо. Сколько билетов хотите взять?",state)
            return _reply("Хорошо. Сколько рубинов хотите внести?",state)
        if role in {"donat","ruby"} and "amount" not in state:
            amount=_extract_number(command)
            if amount is None:return _reply("Назовите количество.",state)
            from handlers import get_party_info
            party_info=get_party_info()
            minimum=party_info["min_tickets"] if role=="donat" else party_info["min_ruby"]
            maximum=100 if role=="donat" else 10000
            if amount < minimum or amount > maximum:
                unit="билетов" if role=="donat" else "рубинов"
                return _reply(f"Количество должно быть от {minimum} до {maximum} {unit}. Назовите нужное количество.",state)
            state["amount"]=amount;return _reply("Назовите ваш персональный пятизначный ID Алисы из профиля SCM Party Bot.",state)
        if "identity" not in state:
            digits = re.sub(r"\D", "", command)
            if len(digits) != 5:
                return _reply("Назовите ваш персональный пятизначный ID Алисы из профиля SCM Party Bot.",state)
            with Database() as db:
                participant=find_by_alice_code(db,digits)
                if not participant:
                    return _reply("Такого ID Алисы я не нашла. Проверьте пятизначный код в профиле SCM Party Bot и назовите его ещё раз.",state)
                state["identity"]=participant.user_id
                state["identity_name"]=participant.name
            label={"donat":"донатер","ruby":"спонсор","guest":"гость"}[role]
            amount=state.get("amount")
            amount_text=f", {amount} {'билетов' if role=='donat' else 'рубинов'}" if amount else ""
            return _reply(f"ID Алисы подтверждён. Я нашла профиль: {state['identity_name']}. Вы выбрали роль {label}{amount_text}. Сказать да для подтверждения?",state)

        if normalized in {"да","подтверждаю","подтвердить","верно","давай","согласен","согласна"}:
            amount=int(state.get("amount",0)); user_id=int(state["identity"])
            with Database() as db:
                participant=db.get_participant(user_id)
                if not participant:return _reply("Профиль не найден. Откройте SCM Party Bot и зарегистрируйтесь.",{},True)
                if participant.role!=ParticipantRole.PENDING:return _reply("Этот профиль уже участвует в текущем сборе и роль повторно выбрать нельзя.",{},True)
                target_role=ParticipantRole.DONAT if role=="donat" else ParticipantRole.RUBY if role=="ruby" else ParticipantRole.GUEST
                ok,reason=db.can_assign_role(user_id,target_role)
                if role=="guest":
                    if not ok and "гост" in reason.lower():return _reply(f"Не удалось подать заявку: {reason}.",{},True)
                    db.update_participant(user_id,{"is_guest":True});return _reply("Заявка кандидата в гости принята. Если администратор выберет вас, вы получите место на пати.",{},True)
                if not ok:return _reply(reason+". Выберите другую роль или попробуйте позже.",{},True)
                if role=="donat":
                    from handlers import get_price_per_ticket
                    db.update_participant(user_id,{"pending_role":ParticipantRole.DONAT,"pending_tickets":amount,"pending_ruby_amount":0,"pending_total_price":amount*get_price_per_ticket()})
                else:
                    db.update_participant(user_id,{"pending_role":ParticipantRole.RUBY,"pending_tickets":0,"pending_ruby_amount":amount,"pending_total_price":0})
                mark_alice_pending(db, user_id)
                code=ensure_alice_code(db,user_id)
                await _notify_admin(request,participant,role,amount,code)
                try:
                    from handlers import update_party_slots_message
                    if request.app.get("bot"):
                        await update_party_slots_message(request.app["bot"])
                except Exception:
                    log.exception("Не удалось обновить сообщение о свободных местах после заявки Алисы")
                label="донатера" if role=="donat" else "спонсора"
                bot_obj = request.app.get("bot")
                bot_username = None
                if bot_obj:
                    try:
                        bot_username = (await bot_obj.get_me()).username
                    except Exception:
                        bot_username = None
                bot_username = bot_username or "SCM_Party_bot"
                bot_link=f"https://t.me/{bot_username}?start=alice_{code}"
                return _reply(f"Заявка {label} создана. Место предварительно забронировано. Откройте SCM Party Bot по ссылке: {bot_link}. В боте вы увидите вашу заявку и кнопку «Подтвердить участие». После подтверждения бот покажет реквизиты для оплаты. После оплаты отправьте фото чека в боте. До подтверждения чека место остаётся за вами.",{},True)
        return _reply("Скажите да, чтобы подтвердить запись.",state)
    except Exception:
        log.exception("Ошибка Alice webhook");return _reply("Не удалось обработать запрос. Попробуйте ещё раз позже.",{},True)
