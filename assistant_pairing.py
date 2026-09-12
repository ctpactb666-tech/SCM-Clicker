from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message
from models import AssistantPairing, SessionLocal, Participant
from datetime import datetime

assistant_pair_router = Router()

@assistant_pair_router.message(CommandStart(deep_link=True))
async def assistant_pair_start(message: Message, command):
    args = (command.args or '').strip()
    if not args.startswith('assistant_'):
        return
    nonce = args[len('assistant_'):].strip()
    if len(nonce) < 24:
        await message.answer('❌ Код подключения недействителен или устарел. Откройте SCM Assistant и начните привязку заново.')
        return
    db = SessionLocal()
    try:
        row = db.query(AssistantPairing).filter_by(nonce=nonce).first()
        if not row:
            await message.answer('❌ Код подключения не найден. Откройте SCM Assistant и повторите привязку.')
            return
        if row.expires_at < datetime.utcnow() or row.used_at is not None:
            await message.answer('❌ Код подключения истёк. Откройте SCM Assistant и повторите привязку.')
            return

        user_id = int(message.from_user.id)
        participant = db.query(Participant).filter_by(user_id=user_id).first()
        if participant is None:
            await message.answer('❌ Подключение доступно только пользователям SCM Clicker. Сначала подключитесь к SCM Clicker, затем повторите привязку.')
            return

        row.user_id = user_id
        db.commit()
        await message.answer('✅ SCM Assistant успешно подключён! Вернитесь в приложение — данные SCM загрузятся автоматически.')
    except Exception:
        db.rollback()
        await message.answer('❌ Не удалось завершить подключение. Повторите привязку через SCM Assistant.')
    finally:
        db.close()
