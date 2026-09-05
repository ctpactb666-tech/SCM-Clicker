"""Alice (Yandex Dialogs) voice interface for SCM Party."""
from __future__ import annotations
import logging
import re
from typing import Any, Dict
from aiohttp import web
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import Database
from models import ParticipantRole
from alice_identity import ensure_alice_code, find_by_alice_code, find_identity_candidates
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
        amount_text=f"🎫 Билетов: {amount}" if role=="donat" else f"💎 Рубинов: {amount}"
        text=(f"🔔 <b>Новая заявка через Алису</b>\n\n👤 {participant.name}\n🎮 {participant.game_nickname or '—'}\n🏷 {participant.game_tag or '—'}\n🆔 Telegram: <code>{participant.user_id}</code>\n🔑 ID Алисы: <code>{alice_code}</code>\n🎟 Роль: <b>{label}</b>\n{amount_text}\n\n📌 Место предварительно забронировано\n⏳ Ожидается завершение записи, оплата и чек.\n\nОткройте SCM Party Bot и попросите клиента выбрать роль, оплатить участие и отправить чек.")
        markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🤖 Открыть SCM Party Bot",url="https://t.me/SCM_Clicker_bot")]])
        for aid in get_all_admin_ids():
            try: await bot.send_message(int(aid),text,parse_mode="HTML",reply_markup=markup)
            except Exception: log.exception("Не удалось уведомить администратора %s",aid)
    except Exception: log.exception("Ошибка уведомления админов")

async def alice_webhook(request: web.Request) -> web.Response:
    try:
        data=await request.json(); command=_text(data); normalized=_normalize(command); state=_state(data); new_session=bool(data.get("session",{}).get("new",False))
        if new_session or not command:return _reply("Привет! Я помогу с записью на SCM Party. Спросите: есть ли сегодня запись на пати?",{})
        if normalized in {"помощь","что ты умеешь","что умеешь"}:return _reply("Я могу проверить запись на SCM Party и принять заявку. Также я могу найти вас по персональному ID Алисы, имени или игровому тегу.",state)
        if any(x in normalized for x in ("есть сегодня","есть запись","есть места","кто записан","пати сегодня","на пати")) and not state.get("role"):return _reply(_status(),state)
        role=state.get("role") or _role_from_text(command)
        if not role:return _reply("Есть три варианта: донатер, спонсор или гость. Кем хотите быть?",state)
        if not state.get("role"):
            state["role"]=role
            if role=="guest":return _reply("Хорошо. Назовите ваш персональный ID Алисы, игровой тег или имя.",state)
            if role=="donat":return _reply("Хорошо. Сколько билетов хотите взять?",state)
            return _reply("Хорошо. Сколько рубинов хотите внести?",state)
        if role in {"donat","ruby"} and "amount" not in state:
            amount=_extract_number(command)
            if amount is None:return _reply("Назовите количество.",state)
            state["amount"]=amount;return _reply("Назовите ваш ID Алисы. Если его не знаете, скажите ваше имя или игровой тег.",state)
        if "identity" not in state:
            with Database() as db:
                code=_extract_number(command)
                participant=find_by_alice_code(db,command) if code is not None and len(re.sub(r"\D","",command))<=5 else None
                if not participant:
                    tag=_extract_tag(command)
                    if tag: participant=db.get_participant_by_tag(tag)
                if not participant:
                    candidates=find_identity_candidates(db,command,5)
                    if len(candidates)==1: participant=candidates[0]
                    elif candidates:
                        state["candidate_ids"]=[p.user_id for p in candidates]
                        names=[]
                        for i,p in enumerate(candidates,1): names.append(f"{i}: {p.name}, {p.game_tag or 'тег не указан'}")
                        return _reply("Я нашла несколько вариантов. Назовите номер нужного: " + "; ".join(names),state)
                if not participant:
                    return _reply("Я вас не нашла. Назовите ваш игровой тег или выберите из предложенных вариантов. Также можно назвать ID Алисы из профиля SCM Party Bot.",state)
                state["identity"]=participant.user_id; state["identity_name"]=participant.name; state["identity_tag"]=participant.game_tag or ""
            label={"donat":"донатер","ruby":"спонсор","guest":"гость"}[role]; amount=state.get("amount"); amount_text=f", {amount} {'билетов' if role=='donat' else 'рубинов'}" if amount else ""
            return _reply(f"Нашла вас: {state['identity_name']}. Игровой тег {state['identity_tag'] or 'не указан'}. Вы выбрали роль {label}{amount_text}. Сказать да для подтверждения?",state)
        if "candidate_ids" in state and normalized.isdigit():
            idx=int(normalized)-1
            if 0<=idx<len(state["candidate_ids"]):
                state["identity"]=state["candidate_ids"][idx]; state.pop("candidate_ids",None)
                with Database() as db:
                    p=db.get_participant(state["identity"]); state["identity_name"]=p.name if p else ""; state["identity_tag"]=p.game_tag if p else ""
                return _reply(f"Выбрано: {state['identity_name']}. Сказать да для подтверждения?",state)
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
                if role=="donat":db.update_participant(user_id,{"pending_role":ParticipantRole.DONAT,"pending_tickets":amount,"pending_ruby_amount":0,"pending_total_price":0})
                else:db.update_participant(user_id,{"pending_role":ParticipantRole.RUBY,"pending_tickets":0,"pending_ruby_amount":amount,"pending_total_price":0})
                code=ensure_alice_code(db,user_id)
                await _notify_admin(request,participant,role,amount,code)
                try:
                    from handlers import update_party_slots_message
                    if request.app.get("bot"):
                        await update_party_slots_message(request.app["bot"])
                except Exception:
                    log.exception("Не удалось обновить сообщение о свободных местах после заявки Алисы")
                label="донатера" if role=="donat" else "спонсора"
                return _reply(f"Заявка {label} создана. Место предварительно забронировано. Я передала информацию администратору. Для завершения регистрации откройте SCM Party Bot, выберите роль, оплатите участие и отправьте чек.",{},True)
        return _reply("Скажите да, чтобы подтвердить запись.",state)
    except Exception:
        log.exception("Ошибка Alice webhook");return _reply("Не удалось обработать запрос. Попробуйте ещё раз позже.",{},True)
