"""Private superadmin report of guest E and pass use."""
from aiogram import F, Router
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import Database
from db_offload import run_background_db
from guest_usage import collect_usage, display_time
from utils import is_super_admin

router = Router(name="guest_usage_admin")
SLOTS = {0: "Оба сбора", 1: "Сбор №1", 2: "Сбор №2"}
METHODS = {0: "Е и пропуски", 1: "Только Е", 2: "Только пропуски"}


class AuditState(StatesGroup):
    search = State()


def button(label, action, *args):
    return InlineKeyboardButton(text=label, callback_data=":".join(map(str, ("gueststats", action, *args))))


def load(days, offset, slot, method):
    with Database() as db:
        return collect_usage(db, days, offset, slot, method)


def summary(row):
    return f"{row['e']+row['pass']} раз · {row['days']} дн. · Е: {row['e']} · 🎟: {row['pass']} · возвраты: {row['returned']}" + (" · ⛔ заблокирован" if row.get("blocked") else "")


def header(report, days, slot, method):
    return (f"📊 Статистика гостей — {days} дней\n"
            f"{display_time(report['start']):%d.%m.%Y %H:%M} — {display_time(report['end']):%d.%m.%Y %H:%M}\n"
            f"{SLOTS[slot]} · {METHODS[method]}\n"
            "Записи гостем, не подтверждение присутствия в игре.")


async def show(message, days, offset, slot, method, page=0, query=""):
    report = await run_background_db(load, days, offset, slot, method)
    rows = report["rows"]
    if query:
        rows = [r for r in rows if query.casefold().lstrip("@") in r["search"]]
    page = max(0, min(page, max(0, (len(rows)-1)//8)))
    lines = [header(report, days, slot, method),
             f"Игроков: {len(rows)} · Е: {sum(r['e'] for r in rows)} · пропуски: {sum(r['pass'] for r in rows)} · возвраты: {sum(r['returned'] for r in rows)}",
             "Нажмите на игрока для истории. Сначала самые частые записи."]
    def mark(n, active, label):
        return ("✓ " if n == active else "") + label
    keys = [
        [button(mark(n,days,f"{n} дней"),"list",n,0,slot,method,0) for n in (7,14,30)],
        [button(mark(n,slot,SLOTS[n]),"list",days,offset,n,method,0) for n in (0,1,2)],
        [button(mark(n,method,METHODS[n]),"list",days,offset,slot,n,0) for n in (0,1,2)],
        [button("◀ Пред. период","list",days,min(12,offset+1),slot,method,0),
         button("Текущий","list",days,0,slot,method,0),
         button("След. период ▶","list",days,max(0,offset-1),slot,method,0)],
        [button("🔎 Поиск по нику / тегу / ID","search",days,offset,slot,method)]
    ]
    if query:
        lines.append("Поиск: " + query)
    for row in rows[page*8:(page+1)*8]:
        lines.append(f"\n{row['name'][:80]} · {row['tag'][:40] or '—'}\nID {row['uid']} · {summary(row)}")
        keys.append([button(f"{row['name'][:32]} · {row['e']+row['pass']} раз","user",days,offset,slot,method,row["uid"],0)])
    if not rows:
        lines.append("\nНет записей за выбранный период.")
    nav = []
    if page and not query:
        nav.append(button("◀ Назад","list",days,offset,slot,method,page-1))
    if (page+1)*8 < len(rows) and not query:
        nav.append(button("Далее ▶","list",days,offset,slot,method,page+1))
    if nav:
        keys.append(nav)
    if query and len(rows)>8:
        lines.append("Первые 8 совпадений. Уточните запрос.")
    lines.append("\nСтарые пропуски без номера сбора показаны только в «Оба сбора». Возвраты исключены из итогов.")
    await message.answer("\n".join(lines), parse_mode=None, reply_markup=InlineKeyboardMarkup(inline_keyboard=keys))


async def detail(message, days, offset, slot, method, uid, page):
    report = await run_background_db(load, days, offset, slot, method)
    row = next((r for r in report["rows"] if r["uid"]==uid),None)
    if row is None:
        await message.answer("За выбранный период записей нет.")
        return
    history = row["history"]
    page=max(0,min(page,(len(history)-1)//12))
    lines=[header(report,days,slot,method), f"👤 {row['name'][:100]} · тег {row['tag'][:50] or '—'}",
           f"Telegram ID: {uid}",summary(row),
           f"Сбор №1: {sum(v['slot']==1 and not v['returned'] for v in history)} · "
           f"№2: {sum(v['slot']==2 and not v['returned'] for v in history)} · "
           f"не установлен: {sum(v['slot']==0 and not v['returned'] for v in history)}"]
    for v in history[page*12:(page+1)*12]:
        place=f"Сбор №{v['slot']}" if v["slot"] else "Сбор не установлен (старая запись)"
        pay=f"🪙 {v['amount']} Е · операция #{v['id']}" if v["kind"]=="e" else f"🎟 пропуск #{v['id']}"
        lines.append(f"\n{display_time(v['at']):%d.%m.%Y %H:%M:%S} · {place}\n{pay} · " +
                     ("↩ Возвращено" if v["returned"] else "✅ Использовано"))
    nav=[]
    if page:
        nav.append(button("◀ Назад","user",days,offset,slot,method,uid,page-1))
    if (page+1)*12<len(history):
        nav.append(button("Далее ▶","user",days,offset,slot,method,uid,page+1))
    keys=[nav] if nav else []
    keys.append([button("📋 Все пользователи","list",days,offset,slot,method,0)])
    await message.answer("\n".join(lines),parse_mode=None,reply_markup=InlineKeyboardMarkup(inline_keyboard=keys))


@router.message(F.text=="📊 Статистика гостей", F.chat.type=="private")
async def open_audit(message,state):
    if not is_super_admin(message.from_user.id):
        return
    await state.clear()
    await show(message,7,0,0,0)


@router.callback_query(F.data.startswith("gueststats:"))
async def callback_audit(callback,state):
    if not is_super_admin(callback.from_user.id) or not callback.message or callback.message.chat.type!="private":
        await callback.answer("Доступ запрещён",show_alert=True)
        return
    try:
        parts=callback.data.split(":")
        action=parts[1]
        days,offset,slot,method=map(int,parts[2:6])
        if days not in (7,14,30) or not 0<=offset<=12 or slot not in SLOTS or method not in METHODS:
            raise ValueError()
        if action=="list" and len(parts)==7:
            page=int(parts[6])
            await state.clear()
            await callback.answer()
            await show(callback.message,days,offset,slot,method,page)
        elif action=="user" and len(parts)==8:
            uid,page=map(int,parts[6:])
            if not 0<uid<2**63:
                raise ValueError()
            await state.clear()
            await callback.answer()
            await detail(callback.message,days,offset,slot,method,uid,page)
        elif action=="search" and len(parts)==6:
            await state.set_state(AuditState.search)
            await state.update_data(guest_audit=[days,offset,slot,method])
            await callback.answer()
            await callback.message.answer("Введите ник, тег или Telegram ID. /cancel — отмена.")
        else:
            raise ValueError()
    except (ValueError,IndexError):
        await callback.answer("Некорректный запрос",show_alert=True)


@router.message(AuditState.search,F.chat.type=="private")
async def search_audit(message,state):
    if not is_super_admin(message.from_user.id):
        await state.clear()
        return
    q=(message.text or "").strip()
    if q in ("/cancel","🔙 Назад","🔙 Назад к панели"):
        await state.clear()
        await message.answer("Поиск отменён.")
        return
    if not 1<=len(q)<=80:
        await message.answer("Введите от 1 до 80 символов.")
        return
    data=await state.get_data()
    await state.clear()
    await show(message,*data.get("guest_audit",[7,0,0,0]),query=q)
