"""Persistent, owner-reviewed blocks. Incidents use verified Telegram senders only."""
from datetime import datetime, timedelta
from sqlalchemy import text
from aiogram import Router, F
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import Database
from models import SecurityCase, BotUserBlock, Settings
from utils import is_super_admin, is_admin
from db_offload import run_background_db

router = Router(name='security_cases')


def valid_id(raw):
    raw = str(raw).strip()
    if not raw.isascii() or not raw.isdigit() or not 0 < int(raw) < 2**63:
        raise ValueError('Введите положительный Telegram ID цифрами.')
    return int(raw)


def _lock(session, uid):
    if session.get_bind().dialect.name == 'sqlite':
        session.execute(text('BEGIN IMMEDIATE'))
    else:
        session.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid': uid})


def _ban(session, uid, actor):
    if session.query(BotUserBlock).filter_by(user_id=uid).first() is None:
        session.add(BotUserBlock(user_id=uid, admin_id=actor))
        from party_android_store import invalidate_generation
        invalidate_generation(session, uid)


def seed_owner_block():
    """One-time explicit owner instruction; releasing it survives restarts."""
    uid = 1640409336
    with Database() as db:
        _lock(db.db, uid)
        key = 'security_seed_1640409336_v1'
        if db.db.query(Settings).filter_by(key=key).first():
            return
        _ban(db.db, uid, 806156388)
        case = db.db.get(SecurityCase, uid)
        if case is None:
            case = SecurityCase(user_id=uid)
            db.db.add(case)
        case.status = 'blocked'
        case.code = 'owner_instruction'
        case.reason = 'По указанию владельца: заявка без зарегистрированного игрового профиля.'
        db.db.add(Settings(key=key, value='done'))
        db.db.commit()


def record_admin_probe(uid):
    """Repeated privileged callbacks, never onboarding/typos/network failures.

    Caller must obtain uid from Telegram's authenticated update, not payload.
    Five attempts in ten minutes quarantine the real sender for owner review.
    """
    uid = valid_id(uid)
    if is_admin(uid):
        return False
    now = datetime.utcnow()
    with Database() as db:
        _lock(db.db, uid)
        case = db.db.get(SecurityCase, uid)
        if case and case.status in ('blocked', 'quarantined'):
            return True
        if case is None:
            case = SecurityCase(user_id=uid, attempts=0, window_started_at=now,
                                code='admin_probe', reason='Повторные обращения к закрытым кнопкам администратора.')
            db.db.add(case)
        if case.status == 'released' or now - case.window_started_at > timedelta(minutes=10):
            case.attempts = 0
            case.window_started_at = now
        case.attempts += 1
        case.updated_at = now
        case.code = 'admin_probe'
        case.reason = 'Повторные обращения к закрытым кнопкам администратора.'
        case.status = 'quarantined' if case.attempts >= 5 else 'watch'
        if case.status == 'quarantined':
            _ban(db.db, uid, 0)
        db.db.commit()
        return case.status == 'quarantined'


def review_case(uid, actor, block, *, reason=None):
    if not is_super_admin(actor):
        raise ValueError('Доступ только суперадминистратору.')
    uid = valid_id(uid)
    if uid == actor or is_super_admin(uid):
        raise ValueError('Нельзя блокировать владельца бота.')
    with Database() as db:
        if block:
            from account_sanction import lock_collections
            lock_collections(db)
            db._lock_plus_wallet(uid)
            if is_admin(uid):
                raise ValueError("Администраторов SCM блокировать нельзя")
        else:
            _lock(db.db, uid)
        row = db.db.query(BotUserBlock).filter_by(user_id=uid).with_for_update().first()
        if block and row is not None and row.admin_id > 0:
            # Never transfer authorship or republish an existing manual ban.
            return False
        if not block and row is not None:
            db._assert_block_release_owner(row, actor)
        if not block and row is None:
            existing_case = db.db.get(SecurityCase, uid)
            if existing_case is None or existing_case.status == 'released':
                return False
        if block and reason is not None and not 1 <= len(reason.strip()) <= 500:
            raise ValueError('Укажите причину блокировки (1–500 символов).')
        case = db.db.get(SecurityCase, uid)
        if case is None:
            case = SecurityCase(user_id=uid, code='manual', reason='Ручное решение суперадминистратора.')
            db.db.add(case)
        if block:
            if row is None:
                _ban(db.db, uid, actor)
            else:
                # Explicit owner confirmation upgrades automated quarantine.
                row.admin_id = actor
            from account_sanction import stage_sanction
            stage_sanction(db, uid, actor)
            if reason is not None:
                case.reason = reason.strip()
                db._record_manual_block_reason(uid, actor, case.reason)
        else:
            if row is not None:
                db.db.delete(row)
                from account_sanction import mark_release
                mark_release(db.db,uid)
            db.db.query(Settings).filter_by(key=f"manual_bot_block_reason:{uid}").delete()
        case.status = 'blocked' if block else 'released'
        case.reviewed_by = actor
        case.reviewed_at = case.updated_at = datetime.utcnow()
        db.db.commit()
        return True


def case_page(page):
    page = max(0, min(int(page), 100000))
    with Database() as db:
        rows = db.db.query(SecurityCase, BotUserBlock.admin_id).outerjoin(
            BotUserBlock, BotUserBlock.user_id == SecurityCase.user_id
        ).filter(SecurityCase.status != 'released').order_by(
            SecurityCase.updated_at.desc(), SecurityCase.user_id).offset(page*10).limit(11).all()
        return [(r.user_id, r.status, r.attempts, r.reason, owner)
                for r, owner in rows[:10]], len(rows) > 10


class SecurityState(StatesGroup):
    user_id = State()
    reason = State()
    confirm = State()


async def show_list(message, page=0, *, actor_id=None):
    rows, more = await run_background_db(case_page, page)
    lines = ['🛡 Блокировка — список на проверку']
    buttons = [[InlineKeyboardButton(text='⛔ Блокировать по ID', callback_data='security_add')]]
    for uid, status, attempts, reason, owner in rows:
        label = {'watch': 'На проверке', 'quarantined': 'Автоблокировка', 'blocked': 'Заблокирован'}.get(status, status)
        lines.append(f'\nID {uid} | {label} | попыток: {attempts}\n{reason}')
        if owner:
            lines.append(f'Автор блокировки: ID {owner}')
        if owner and owner != actor_id:
            lines.append('Снять блокировку может только её автор.')
            continue
        actions = []
        if owner is None:
            actions.append(InlineKeyboardButton(text=f'⛔ Блокировать {uid}', callback_data=f'security_keep:{uid}'))
        actions.append(InlineKeyboardButton(text=f'🔓 Разблокировать {uid}', callback_data=f'security_release:{uid}'))
        buttons.append(actions)
    nav = []
    if page:
        nav.append(InlineKeyboardButton(text='←', callback_data=f'security_page:{page-1}'))
    if more:
        nav.append(InlineKeyboardButton(text='→', callback_data=f'security_page:{page+1}'))
    if nav:
        buttons.append(nav)
    if not rows:
        lines.append('\nСписок пуст.')
    await message.answer('\n'.join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode=None)


@router.message(F.text == '🛡 Блокировка')
async def panel(message, state):
    if not is_super_admin(message.from_user.id):
        return
    await state.clear()
    await show_list(message, actor_id=message.from_user.id)


def app_review_page(actor_id):
    from party_android_app_review import AppReviewStore
    from party_android_store import AuthStore
    return AppReviewStore(AuthStore()).pending(actor_id)


@router.message(F.text == '🛡 Проверка приложений')
async def app_review_panel(message, state):
    # Telegram's sender and private-chat context are independent of APK input.
    if not message.from_user or message.chat.type != 'private' or not is_super_admin(message.from_user.id):
        return
    from party_android_app_review import AppReviewError
    try:
        rows = await run_background_db(app_review_page, message.from_user.id)
    except AppReviewError:
        await message.answer('Доступ к очереди недоступен.', parse_mode=None)
        return
    await state.clear()
    lines = ['🛡 Проверка приложений',
             'Серверная проверка приложения ещё не подключена. Решения и предоставление доступа недоступны.']
    for row in rows[:10]:
        lines.append(f"\nID {row['user_id']} | {row['device_label']}\nКлюч: {row['key_fingerprint']}\nЗаявка: {row['request_id']}")
    if len(rows) > 10:
        lines.append(f'\nПоказаны первые 10 заявок из {len(rows)}.')
    if not rows:
        lines.append('\nАктивных заявок нет.')
    await message.answer('\n'.join(lines), parse_mode=None)


@router.callback_query(F.data.startswith('security_'))
async def action(callback, state):
    if not is_super_admin(callback.from_user.id):
        await callback.answer('Доступ запрещён', show_alert=True)
        return
    value = callback.data
    try:
        if value == 'security_add':
            await state.set_state(SecurityState.user_id)
            await callback.message.answer('Введите Telegram ID для блокировки. /cancel — отмена.')
        elif value.startswith('security_page:'):
            await show_list(callback.message, max(0, int(value.split(':')[1])), actor_id=callback.from_user.id)
        elif value.startswith(('security_keep:', 'security_release:')):
            uid = valid_id(value.split(':')[1])
            block = value.startswith('security_keep:')
            if block:
                await state.clear()
                await state.update_data(security_uid=uid)
                await state.set_state(SecurityState.reason)
                await callback.message.answer('Введите причину блокировки (1–500 символов). Оба сбора, Е и игровой прогресс будут очищены без возврата. Причина будет отправлена пользователю и в группу. /cancel — отмена.')
            else:
                await callback.answer('Разблокировка выполняется…')
                try:
                    changed = await run_background_db(review_case, uid, callback.from_user.id, False)
                except ValueError as exc:
                    await callback.message.answer(str(exc))
                    return
                except Exception:
                    import logging
                    logging.getLogger(__name__).exception('Manual security release failed')
                    await callback.message.answer('Не удалось подтвердить результат разблокировки. Проверьте список перед повтором.')
                    return
                if not changed:
                    await callback.message.answer('Запись уже обработана.')
                    await show_list(callback.message, actor_id=callback.from_user.id)
                    return
                from account_sanction import sync_clicker
                await run_background_db(sync_clicker, uid, False)
                from handlers import safe_send_message, get_required_chat_id
                def release_target():
                    with Database() as db:
                        p=db.get_participant(uid)
                        return f'{p.game_nickname or p.name or uid} · тег {p.game_tag or "—"}' if p else f'Telegram ID {uid}'
                target=await run_background_db(release_target)
                dm=await safe_send_message(callback.bot,uid,'✅ Доступ к сервисам SCM восстановлен. Повторная регистрация в боте не требуется. Аннулированные данные не восстанавливаются.',parse_mode=None)
                group=await run_background_db(get_required_chat_id)
                sent=bool(group) and await safe_send_message(callback.bot,group,f'✅ Доступ к сервисам SCM восстановлен.\nПользователь: {target}',parse_mode=None)
                if not dm or not sent:
                    await callback.message.answer(f'Разблокировка сохранена. Доставка: ЛС {"да" if dm else "нет"}, группа {"да" if sent else "нет"}.')
                await show_list(callback.message, actor_id=callback.from_user.id)
                return
        elif value.startswith('security_confirm:'):
            uid = valid_id(value.split(':')[1])
            data = await state.get_data()
            if await state.get_state() != SecurityState.confirm.state or data.get('security_uid') != uid:
                raise ValueError('Подтверждение устарело. Введите ID заново.')
            reason = data.get('security_reason')
            if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
                raise ValueError('Сначала укажите причину блокировки.')
            await state.clear()
            await callback.answer('Блокировка выполняется…')
            await callback.message.answer('⏳ Блокировка выполняется. Дождитесь результата; повторное подтверждение не требуется.')
            try:
                changed = await run_background_db(lambda: review_case(uid, callback.from_user.id, True, reason=reason))
            except ValueError as exc:
                await callback.message.answer(str(exc))
                return
            except Exception:
                import logging
                logging.getLogger(__name__).exception('Manual security block failed')
                await callback.message.answer('Не удалось подтвердить результат блокировки. Проверьте список перед повтором.')
                return
            if changed:
                from account_sanction import sync_clicker
                from handlers import safe_send_message, get_required_chat_id, update_party_slots_message, update_collection_two_slots_message
                try:
                    await run_background_db(sync_clicker, uid, True)
                except Exception:
                    await callback.message.answer("Блокировка сохранена. Очистка Clicker ожидает повторной синхронизации.")
                for refresh in (update_party_slots_message, update_collection_two_slots_message):
                    try:
                        await refresh(callback.bot)
                    except Exception:
                        await callback.message.answer("Не удалось обновить табло сбора.")
                actor = callback.from_user
                name = f'@{actor.username}' if actor.username else actor.full_name
                def target_label():
                    with Database() as db:
                        p = db.get_participant(uid)
                        return f'{p.game_nickname or p.name or uid} · тег {p.game_tag or "—"}' if p else f'Telegram ID {uid}'
                target = await run_background_db(target_label)
                details = f'Причина: {reason}\nСуперадминистратор: {name}'
                try:
                    await callback.bot.send_message(uid, f'⛔ Ваш доступ ко всем сервисам SCM заблокирован. Обе заявки удалены, Е и игровой прогресс аннулированы.\n{details}', parse_mode=None)
                    dm = True
                except Exception as exc:
                    import logging
                    logging.getLogger(__name__).warning('Security block DM failed: uid=%s error=%s', uid, type(exc).__name__)
                    dm = False
                group = await run_background_db(get_required_chat_id)
                sent = bool(group) and await safe_send_message(callback.bot, group, f'⛔ Доступ ко всем сервисам SCM заблокирован.\nПользователь: {target}\n{details}', parse_mode=None)
                if not dm or not sent:
                    await callback.message.answer(f'Блокировка сохранена. Доставка: ЛС {"да" if dm else "нет"}, группа {"да" if sent else "нет"}.')
            else:
                await callback.message.answer('Пользователь уже заблокирован. Автор блокировки не изменён.')
            await show_list(callback.message, actor_id=callback.from_user.id)
            return
        await callback.answer()
    except (ValueError, IndexError) as exc:
        await callback.answer(str(exc), show_alert=True)


@router.message(SecurityState.user_id)
async def input_id(message, state):
    if not is_super_admin(message.from_user.id):
        return
    if message.text == '/cancel':
        await state.clear()
        await message.answer('Отменено.')
        return
    try:
        uid = valid_id(message.text)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(security_uid=uid)
    await state.set_state(SecurityState.reason)
    await message.answer('Введите причину блокировки (1–500 символов). Она будет отправлена пользователю и в общую группу. /cancel — отмена.')


@router.message(SecurityState.reason)
async def input_reason(message, state):
    if not is_super_admin(message.from_user.id):
        await state.clear()
        return
    reason = (message.text or '').strip()
    if reason == '/cancel':
        await state.clear()
        await message.answer('Отменено.')
        return
    if not 1 <= len(reason) <= 500:
        await message.answer('Введите причину от 1 до 500 символов.')
        return
    data = await state.get_data()
    uid = data.get('security_uid')
    if not isinstance(uid, int):
        await state.clear()
        await message.answer('Запрос устарел.')
        return
    await state.update_data(security_reason=reason)
    await state.set_state(SecurityState.confirm)
    await message.answer(f'Заблокировать Telegram ID {uid}?\nПричина: {reason}', parse_mode=None,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='⛔ Подтвердить', callback_data=f'security_confirm:{uid}')]]))
