"""Проверка чеков за E-Cash, купленные свободной суммой по реквизитам.

Игрок в мини-аппе вводит сумму E-Cash -> сервер считает стоимость в рублях
(ecash_price_per_unit) и показывает реквизиты (ecash_payment_details) -
это делает clicker_api.py (/api/ecash/rate, /api/ecash/request). Дальше
игрок платит ВНЕ Telegram и присылает чек уже сюда, боту в личку - этот
файл слушает такие фото, но ТОЛЬКО от людей, у которых есть незавершённая
заявка (awaiting_receipt) - остальные фото в личке этот роутер не трогает
вообще, чтобы не мешать другим частям бота.

Namespace изолирован от основного handlers.py специально - узкая, отдельная
функциональность, не имеющая отношения к остальной логике бота."""
from datetime import datetime
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from models import SessionLocal
from clicker_api import ClickerEcashManualRequest, ClickerAccount, core_balance, setting
from config import config

import logging
logger = logging.getLogger('scm.ecash_manual')

ecash_manual_router = Router()


def _review_keyboard(request_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Принять", callback_data=f"ecashman_accept_{request_id}")],
        [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"ecashman_decline_{request_id}")],
    ])


async def _has_pending_ecash_receipt(message: Message) -> bool:
    """Фильтр, а не проверка внутри хендлера - это принципиально важно.

    БАГ, который это чинит: раньше эта же проверка ("есть ли незавершённая
    заявка на E-Cash") стояла ПЕРВОЙ строкой внутри самого хендлера, а сам
    хендлер был подписан на F.chat.type=="private", F.photo без всяких
    условий. В aiogram 3 совпадение фильтров декоратора - это и есть выбор
    финального обработчика апдейта: если хендлер выбран, дальнейшие роутеры
    (включая handlers.router с приёмом чеков за билеты SCM Party) уже не
    вызываются, даже если сам хендлер внутри просто делает `return` и ничего
    не отвечает. Из-за этого ЛЮБОЕ фото, присланное боту в личку - не только
    чек E-Cash, а вообще любое, включая чек за билет пати - молча
    проглатывалось именно тут: бот не отвечал вообще ничего, и до
    process_receipt в handlers.py апдейт не долетал.

    Перенос проверки в сам фильтр чинит это: если заявки на E-Cash нет,
    фильтр возвращает False, хендлер ниже для этого апдейта не выбирается,
    и aiogram сам передаёт апдейт следующему роутеру - там его как обычно
    подхватывает process_receipt или любой другой релевантный обработчик."""
    db = SessionLocal()
    try:
        req = db.query(ClickerEcashManualRequest).filter_by(
            user_id=message.from_user.id, status='awaiting_receipt'
        ).order_by(ClickerEcashManualRequest.id.desc()).first()
        return req is not None
    finally:
        db.close()


@ecash_manual_router.message(F.chat.type == "private", F.photo, _has_pending_ecash_receipt)
async def handle_ecash_receipt_photo(message: Message):
    """Фото в личке от человека с незавершённой заявкой на E-Cash - считаем
    чеком. Наличие заявки уже проверено фильтром _has_pending_ecash_receipt
    выше - сюда апдейт попадает, только если заявка реально есть."""
    db = SessionLocal()
    try:
        req = db.query(ClickerEcashManualRequest).filter_by(
            user_id=message.from_user.id, status='awaiting_receipt'
        ).order_by(ClickerEcashManualRequest.id.desc()).first()
        if not req:
            # Подстраховка на случай гонки (заявку отменили/обработали между
            # проверкой фильтра и телом хендлера) - в норме сюда не попадём.
            return

        file_id = message.photo[-1].file_id
        req.receipt_file_id = file_id
        req.status = 'pending_review'
        db.commit()

        requester_name = message.from_user.full_name
        username_note = f" (@{message.from_user.username})" if message.from_user.username else ""
        caption = (
            f"🧾 *Чек на покупку E-Cash*\n\n"
            f"От: {requester_name}{username_note} (ID {message.from_user.id})\n"
            f"Сумма: *{req.amount}* E-Cash\n"
            f"К оплате: *{req.price_rub}₽*\n\n"
            "Проверьте чек и примите решение:"
        )
        sent_ids = []
        for admin_id in config.SCM_ROOT_ADMINS:
            try:
                sent = await message.bot.send_photo(
                    admin_id, file_id, caption=caption,
                    reply_markup=_review_keyboard(req.id), parse_mode="Markdown"
                )
                sent_ids.append(f"{admin_id}:{sent.message_id}")
            except Exception as e:
                logger.warning(f"Не удалось отправить чек E-Cash админу {admin_id}: {e}")
        req.admin_message_ids = ",".join(sent_ids)
        db.commit()

        await message.answer("✅ Чек получен и отправлен на проверку администратору. Как только подтвердят - E-Cash зачислятся автоматически.")
    except Exception as e:
        db.rollback()
        logger.exception(f"Ошибка обработки чека E-Cash: {e}")
    finally:
        db.close()


@ecash_manual_router.callback_query(F.data.startswith("ecashman_accept_"))
async def handle_ecash_manual_accept(callback: CallbackQuery):
    request_id = int(callback.data[len("ecashman_accept_"):])
    await _resolve_ecash_manual_request(callback, request_id, approve=True)


@ecash_manual_router.callback_query(F.data.startswith("ecashman_decline_"))
async def handle_ecash_manual_decline(callback: CallbackQuery):
    request_id = int(callback.data[len("ecashman_decline_"):])
    await _resolve_ecash_manual_request(callback, request_id, approve=False)


async def _resolve_ecash_manual_request(callback: CallbackQuery, request_id: int, approve: bool):
    if callback.from_user.id not in config.SCM_ROOT_ADMINS:
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    db = SessionLocal()
    try:
        req = db.query(ClickerEcashManualRequest).filter_by(id=request_id).first()
        if not req:
            await callback.answer("Заявка не найдена", show_alert=True)
            return
        if req.status != 'pending_review':
            await callback.answer("Заявка уже обработана кем-то другим", show_alert=True)
            return

        if approve:
            account = db.query(ClickerAccount).filter_by(user_id=req.user_id).first()
            if not account:
                account = ClickerAccount(user_id=req.user_id, e_balance=core_balance(db, req.user_id), e_cash=0)
                db.add(account)
                db.flush()
            account.e_cash = (account.e_cash or 0) + req.amount

        req.status = 'approved' if approve else 'rejected'
        req.reviewed_at = datetime.utcnow()
        req.reviewed_by = callback.from_user.id
        db.commit()

        decision_label = "✅ ПРИНЯТО" if approve else "❌ ОТКЛОНЕНО"
        decider_name = callback.from_user.full_name

        # Снимаем кнопки со ВСЕХ разосланных копий (не только с той, с
        # которой нажали), чтобы никто другой не попытался решить уже
        # решённую заявку повторно на своей копии.
        if req.admin_message_ids:
            for entry in req.admin_message_ids.split(","):
                try:
                    admin_id_str, msg_id_str = entry.split(":")
                    target_admin_id, target_msg_id = int(admin_id_str), int(msg_id_str)
                except ValueError:
                    continue
                try:
                    if target_admin_id == callback.from_user.id and target_msg_id == callback.message.message_id:
                        await callback.bot.edit_message_caption(
                            chat_id=target_admin_id, message_id=target_msg_id,
                            caption=(callback.message.caption or "") + f"\n\n{decision_label} - {decider_name}",
                            parse_mode="Markdown"
                        )
                    else:
                        await callback.bot.edit_message_reply_markup(
                            chat_id=target_admin_id, message_id=target_msg_id, reply_markup=None
                        )
                except Exception:
                    pass

        try:
            if approve:
                await callback.bot.send_message(
                    req.user_id,
                    f"✅ Чек подтверждён! Начислено *{req.amount}* E-Cash.\n\nПотратить можно в SCM Clicker → 🎁 Подарки.",
                    parse_mode="Markdown"
                )
            else:
                await callback.bot.send_message(
                    req.user_id,
                    "❌ Чек не подтверждён администратором. Если это ошибка - напишите в поддержку, или создайте новую заявку на пополнение E-Cash.",
                )
        except Exception as e:
            logger.warning(f"Не удалось уведомить {req.user_id} о решении по E-Cash: {e}")

        await callback.answer("Готово")
    except Exception as e:
        db.rollback()
        logger.exception(f"Ошибка при решении по заявке E-Cash: {e}")
        await callback.answer("❌ Ошибка, попробуйте ещё раз", show_alert=True)
    finally:
        db.close()
