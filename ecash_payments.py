"""Подтверждение оплаты E-Cash через Telegram Stars.

Намеренно вынесено в отдельный файл, а не дописано в handlers.py - это
узкая, самодостаточная функциональность (2 хендлера), не имеющая отношения
к остальной логике бота. Счёт создаётся на стороне clicker_api.py
(createInvoiceLink), а вот ПОДТВЕРЖДЕНИЕ оплаты и начисление E-Cash
обязаны идти через сам Bot API (pre_checkout_query + successful_payment) -
это НЕЛЬЗЯ доверить фронтенду мини-аппа, иначе любой человек мог бы просто
вызвать API и "подтвердить" себе оплату без реальных Stars.
"""
from datetime import datetime
from aiogram import Router, F
from aiogram.types import Message, PreCheckoutQuery

from models import SessionLocal
from clicker_api import ClickerEcashPurchase, ClickerAccount, core_balance

import logging
logger = logging.getLogger('scm.ecash_payments')

ecash_payments_router = Router()


@ecash_payments_router.pre_checkout_query()
async def handle_ecash_pre_checkout(query: PreCheckoutQuery):
    """Telegram спрашивает подтверждение ПЕРЕД списанием Stars - у нас нет
    оговорок (товар всегда доступен, цена фиксирована в момент выставления
    счёта), поэтому всегда подтверждаем. Если бы товар мог закончиться
    (например ограниченный лимит) - здесь была бы проверка с ok=False."""
    try:
        await query.answer(ok=True)
    except Exception as e:
        logger.warning(f"Не удалось подтвердить pre_checkout_query: {e}")


@ecash_payments_router.message(F.successful_payment)
async def handle_ecash_successful_payment(message: Message):
    """Реальное зачисление E-Cash - только здесь, только после того, как
    Telegram подтвердил, что Stars реально списаны. payload содержит
    'ecash:{user_id}:{package_key}:{timestamp}', созданный в clicker_api.py
    при выставлении счёта - сверяем именно ту запись, чтобы не начислить
    дважды по одному и тому же платежу и не перепутать сумму."""
    payment = message.successful_payment
    payload = payment.invoice_payload
    if not payload.startswith('ecash:'):
        return  # не наш платёж (на случай, если бот когда-нибудь примет другие инвойсы)

    db = SessionLocal()
    try:
        purchase = db.query(ClickerEcashPurchase).filter_by(payload=payload).first()
        if not purchase:
            logger.warning(f"successful_payment без соответствующей записи покупки: {payload}")
            await message.answer("⚠️ Оплата получена, но не удалось найти заявку - напишите администратору.")
            return
        if purchase.status == 'paid':
            # Повторный webhook/дубль апдейта от Telegram - не начисляем второй раз.
            return

        account = db.query(ClickerAccount).filter_by(user_id=purchase.user_id).first()
        if not account:
            account = ClickerAccount(user_id=purchase.user_id, e_balance=core_balance(db, purchase.user_id), e_cash=0)
            db.add(account)
            db.flush()

        account.e_cash = (account.e_cash or 0) + purchase.amount
        purchase.status = 'paid'
        purchase.paid_at = datetime.utcnow()
        db.commit()

        await message.answer(
            f"✅ Оплата получена! Начислено *{purchase.amount}* E-Cash.\n\n"
            "Потратить можно в SCM Clicker → 🎁 Подарки.",
            parse_mode="Markdown"
        )
    except Exception as e:
        db.rollback()
        logger.exception(f"Ошибка обработки successful_payment: {e}")
        await message.answer("⚠️ Оплата получена, но произошла ошибка при начислении - напишите администратору.")
    finally:
        db.close()
