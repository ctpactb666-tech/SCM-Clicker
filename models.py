

from datetime import datetime
from sqlalchemy import create_engine, Column, Integer, BigInteger, String, Boolean, DateTime, Float,Text, Enum, UniqueConstraint, Index
from sqlalchemy.orm import declarative_base, sessionmaker
from config import config
import enum
import os


Base = declarative_base()

# Additive native credential tables; existing tables/data remain unchanged.
from party_android_store import install as _install_party_android_store
_install_party_android_store(Base.metadata)
# Security foundation tables are additive; no authentication route is enabled here.
from party_android_recovery import RECOVERY as _recovery_table, AUDIT as _recovery_audit_table
from party_android_recovery_proof import PROOFS as _recovery_proofs_table
from party_android_recovery_journal import JOURNAL as _identity_migration_journal, EVENTS as _identity_migration_events
from party_android_recovery_barrier import BARRIERS as _identity_migration_barriers
from party_android_device_approval import APPROVALS as _device_approvals_table, APPROVAL_LABELS as _device_approval_labels_table
from party_android_app_review import REQUESTS as _app_review_requests_table
from party_android_attestation_challenges import ATTESTATION_CHALLENGES as _attestation_challenges_table
from party_android_trusted_devices import DEVICES as _trusted_devices_table, CHALLENGES as _device_challenges_table
for _security_table in (_recovery_table, _recovery_audit_table, _recovery_proofs_table,
                        _identity_migration_journal, _identity_migration_events,
                        _identity_migration_barriers,
                        _device_approvals_table, _device_approval_labels_table, _trusted_devices_table, _device_challenges_table, _app_review_requests_table,
                        _attestation_challenges_table):
    _security_table.to_metadata(Base.metadata)

from party_android_chat import install as _install_party_android_chat
_install_party_android_chat(Base.metadata)
from party_android_profiles import install as _install_party_android_profiles
_install_party_android_profiles(Base.metadata)
from party_android_notifications import install as _install_party_android_notifications
_install_party_android_notifications(Base.metadata)
from party_android_delivery import install as _install_party_android_delivery
_install_party_android_delivery(Base.metadata)
from party_android_push import install as _install_party_android_push
_install_party_android_push(Base.metadata)
from party_android_about import install as _install_party_android_about
_install_party_android_about(Base.metadata)
from party_android_ton import install as _install_party_android_ton
_install_party_android_ton(Base.metadata)

from party_android_collections import install as _install_party_android_collections
_install_party_android_collections(Base.metadata)
from party_android_artwork import install as _install_party_android_artwork
_install_party_android_artwork(Base.metadata)


class ParticipantRole(enum.Enum):
    DONAT = "donat"
    RUBY = "ruby"
    GUEST = "guest"
    PENDING = "pending"


class Participant(Base):
    __tablename__ = 'participants'


    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, unique=True, nullable=False)
    name = Column(String(255), nullable=False)
    username = Column(String(255), nullable=True, index=True)
    phone = Column(String(20), nullable=True)
    game_nickname = Column(String(100), nullable=True)
    game_tag = Column(String(50), nullable=True, index=True)
    role = Column(Enum(ParticipantRole), default=ParticipantRole.PENDING, nullable=False, index=True)
    tickets = Column(Integer, default=0)
    ruby_amount = Column(Integer, default=0)
    total_price = Column(Integer, default=0)
    is_guest = Column(Boolean, default=False)
    # Стал гостем ИМЕННО через обмен Е-баллов (handle_guest_no_queue), а не
    # через обычный рандомайзер/ручной список - нужно отдельно, чтобы
    # ограничивать долю гостевых мест, которую можно занять за баллы (см.
    # get_plus_guest_slot_limit в handlers.py). Сбрасывается вместе с
    # is_guest при закрытии/завершении сбора (reset_participant_to_pending).
    guest_via_plus = Column(Boolean, default=False)
    paid = Column(Boolean, default=False)
    invite_sent = Column(Boolean, default=False)
    meeting_confirmed = Column(Boolean, default=False)

    # Заявка на роль, ожидающая проверки чека администратором
    pending_role = Column(Enum(ParticipantRole), nullable=True)
    pending_tickets = Column(Integer, default=0)
    pending_ruby_amount = Column(Integer, default=0)
    pending_total_price = Column(Integer, default=0)
    receipt_file_id = Column(String(255), nullable=True)
    receipt_status = Column(String(20), default='none')  # none / pending / approved / rejected
    receipt_admin_messages = Column(Text, nullable=True)  # JSON {admin_id: message_id} - чтобы обновить копии у ВСЕХ админов при подтверждении/отклонении
    external_member = Column(Boolean, default=False)  # добавлен админом вручную, не состоит в нашей группе - подписка не проверяется
    consent_given = Column(Boolean, default=False)
    consent_date = Column(DateTime, nullable=True)
    registered_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
    approved_at = Column(DateTime, nullable=True)  # когда впервые одобрили как донатера/спонсора - для сортировки списков по порядку оплаты, а не регистрации ника


class ParticipationHistory(Base):
    __tablename__ = 'participation_history'


    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    event_name = Column(String(255), nullable=False)
    event_date = Column(String(100), nullable=False)
    role = Column(Enum(ParticipantRole), nullable=False)
    tickets = Column(Integer, default=0)
    ruby_amount = Column(Integer, default=0)
    status = Column(String(50), default='active')
    created_at = Column(DateTime, default=datetime.now)


class UserRatingStats(Base):
    """Бейджи/рейтинг - сколько раз человек участвовал в УСПЕШНО завершённых
    сборах SCM Party (не считово, если сбор закрыли досрочно "⏸ Закрыть сбор" -
    засчитывается только настоящее "🎯 Завершить сбор"). Обнуляется раз в
    полгода целиком (см. Settings 'rating_period_start')."""
    __tablename__ = 'user_rating_stats'

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, unique=True, nullable=False, index=True)
    name = Column(String(255))
    username = Column(String(255), nullable=True)
    times_donat = Column(Integer, default=0)
    times_ruby = Column(Integer, default=0)
    times_guest = Column(Integer, default=0)
    tickets_total = Column(Integer, default=0)  # суммарно куплено билетов за все игры, где был донатером
    ruby_total = Column(Integer, default=0)     # суммарно потрачено рубинов за все игры, где был спонсором
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)



class Backup(Base):
    """Снимок всех участников (кто, роль, билеты/рубины, оплата) на момент
    создания - для восстановления, если данные случайно затёрты."""
    __tablename__ = 'backups'

    id = Column(Integer, primary_key=True)
    label = Column(String(255), nullable=True)
    data_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.now)


class UserCollection(Base):
    """Сбор, который создаёт ОБЫЧНЫЙ пользователь (не админ) - только за алмазы
    (рубины), с лимитом участников, который задаёт сам создатель при создании,
    без билетов и без привязки к номеру вечеринки общей SCM Party. Ведётся от
    лица создателя - админы за него ответственности не несут (проговаривается
    прямо в правилах при создании).

    Проходит стадии:
    'voting'   - идёт голосование в группе за время старта
    'voted'    - голосование завершено, создатель ещё не нажал "Запустить сбор"
    'active'   - сам сбор алмазов идёт, участники присоединяются и шлют чеки
    'finished' - завершён создателем (игра запущена, финальный список отправлен)
    'closed'   - аннулирован создателем ("Закрыть сбор") - всё сброшено
    """
    __tablename__ = 'user_collections'

    id = Column(Integer, primary_key=True)
    creator_id = Column(BigInteger, nullable=False, index=True)
    creator_name = Column(String(255))
    creator_username = Column(String(255), nullable=True)

    status = Column(String(20), default='voting', index=True)
    max_participants = Column(Integer, default=10)

    vote_options = Column(Text, nullable=False)  # "20:00,21:00,22:00" через запятую
    vote_duration_minutes = Column(Integer, default=30)
    vote_chat_id = Column(BigInteger, nullable=True)
    vote_message_id = Column(BigInteger, nullable=True)
    vote_ends_at = Column(DateTime, nullable=True)
    winner_time = Column(String(20), nullable=True)

    announce_chat_id = Column(BigInteger, nullable=True)
    announce_message_id = Column(BigInteger, nullable=True)

    created_at = Column(DateTime, default=datetime.now)
    started_at = Column(DateTime, nullable=True)   # когда создатель нажал "Запустить сбор"
    finished_at = Column(DateTime, nullable=True)


class UserCollectionVote(Base):
    """Один голос одного пользователя за один из вариантов времени в конкретном
    UserCollection - строго один голос на человека, изменить нельзя. Имя
    сохраняется прямо здесь (не через join), чтобы под кнопками голосования в
    группе можно было сразу показать "кто за что проголосовал"."""
    __tablename__ = 'user_collection_votes'

    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False)
    name = Column(String(255), nullable=True)
    time_option = Column(String(20), nullable=False)
    voted_at = Column(DateTime, default=datetime.now)


class UserCollectionParticipant(Base):
    """Участник сбора пользователя - только рубины/алмазы. Чек одобряет САМ
    создатель сбора (не админ бота) - ему в личку приходит скрин с кнопками
    'Одобрить'/'Отклонить'."""
    __tablename__ = 'user_collection_participants'

    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    name = Column(String(255))
    username = Column(String(255), nullable=True)
    game_nickname = Column(String(100), nullable=True)
    game_tag = Column(String(50), nullable=True)
    ruby_amount = Column(Integer, default=0)
    receipt_status = Column(String(20), default='pending')  # pending / approved / rejected
    receipt_file_id = Column(String(255), nullable=True)
    joined_at = Column(DateTime, default=datetime.now)


class NicknameRegistry(Base):
    """Ники и теги, автоматически собранные из темы 'Ники и теги' в группе"""
    __tablename__ = 'nickname_registry'

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, unique=True, nullable=False)
    name = Column(String(255), nullable=True)
    game_nickname = Column(String(100), nullable=False)
    game_tag = Column(String(50), nullable=False)
    message_id = Column(BigInteger, nullable=True)  # id последнего сообщения "+ник/*ник" в группе - чтобы удалить его при смене ника
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class NicknameTopicMessage(Base):
    """A user-owned command posted in the registration topic.

    Telegram Bot API does not allow searching historical group messages,
    so we persist command IDs for later best-effort deletion.
    """
    __tablename__ = "nickname_topic_messages"
    __table_args__ = (UniqueConstraint('chat_id', 'message_id', name='uq_nick_command_chat_message'),)

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    chat_id = Column(BigInteger, nullable=False)
    message_id = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class NicknameDeletePrompt(Base):
    """The sole active user-confirmed deletion dialog in a group topic."""
    __tablename__ = "nickname_delete_prompts"

    user_id = Column(BigInteger, primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    topic_id = Column(BigInteger, nullable=False)
    command_message_id = Column(BigInteger, nullable=False)
    prompt_message_id = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class PrivateDeletePrompt(Base):
    """One short-lived /delete_me confirmation for a private Telegram chat.

    The message identity prevents replay of old confirmation buttons after
    a user creates a new profile.
    """
    __tablename__ = "private_delete_prompts"

    user_id = Column(BigInteger, primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    message_id = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class BotUserBlock(Base):
    """Persistent SCM bot ban, independent from profile deletion."""
    __tablename__ = 'bot_user_blocks'

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, unique=True, nullable=False, index=True)
    admin_id = Column(BigInteger, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class SecurityCase(Base):
    """Owner-reviewable security quarantine; no player profile is required."""
    __tablename__ = 'security_cases'
    user_id = Column(BigInteger, primary_key=True)
    status = Column(String(20), nullable=False, default='watch', index=True)
    code = Column(String(40), nullable=False)
    reason = Column(String(500), nullable=False)
    attempts = Column(Integer, nullable=False, default=1)
    window_started_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reviewed_by = Column(BigInteger, nullable=True)
    reviewed_at = Column(DateTime, nullable=True)


class CollectionSlot(Base):
    """Independent collection instance; slot 1 is legacy until handlers migrate."""
    __tablename__ = 'collection_slots'

    id = Column(Integer, primary_key=True)
    slot_number = Column(Integer, nullable=False, unique=True, index=True)
    status = Column(String(30), nullable=False, default='closed')
    mode = Column(String(30), nullable=True)
    chat_id = Column(BigInteger, nullable=True)
    topic_id = Column(Integer, nullable=True)
    announcement_message_id = Column(Integer, nullable=True)
    settings_json = Column(Text, nullable=False, default='{}')
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class CollectionEntry(Base):
    """Collection-specific registration and payment state; user profile stays global."""
    __tablename__ = 'collection_entries'
    __table_args__ = (UniqueConstraint('collection_id', 'user_id', name='uq_collection_entry_user'),)

    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    display_name = Column(String(255), nullable=False, default="")
    username = Column(String(255), nullable=False, default="")
    game_nickname = Column(String(100), nullable=False, default="")
    game_tag = Column(String(50), nullable=False, default="")
    role = Column(String(30), nullable=False, default='pending')
    tickets = Column(Integer, nullable=False, default=0)
    ruby_amount = Column(Integer, nullable=False, default=0)
    total_price = Column(Integer, nullable=False, default=0)
    receipt_file_id = Column(String(512), nullable=True)
    receipt_status = Column(String(30), nullable=False, default='pending')
    is_guest = Column(Boolean, nullable=False, default=False)
    joined_at = Column(DateTime, default=datetime.now)
    approved_at = Column(DateTime, nullable=True)



class CollectionTopup(Base):
    """Separate purchase request; never overwrite the original registration receipt."""
    __tablename__ = "collection_topups"
    __table_args__ = (UniqueConstraint("collection_id", "request_key", name="uq_collection_topup_request"),)

    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(64), nullable=False)
    role = Column(String(30), nullable=False)
    quantity = Column(Integer, nullable=False)
    unit_price = Column(Integer, nullable=False)
    total_price = Column(Integer, nullable=False)
    status = Column(String(30), nullable=False, default="awaiting_receipt", index=True)
    receipt_file_id = Column(String(512), nullable=True)
    reviewed_by = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=datetime.now, nullable=False)
    reviewed_at = Column(DateTime, nullable=True)


class CollectionEntryArchive(Base):
    """Immutable snapshot of a second-collection entry before a new round starts.

    Do not re-use old approved receipts in later rounds.
    """
    __tablename__ = "collection_entry_archive"

    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    display_name = Column(String(255), nullable=False, default="")
    username = Column(String(255), nullable=False, default="")
    game_nickname = Column(String(100), nullable=False, default="")
    game_tag = Column(String(50), nullable=False, default="")
    role = Column(String(30), nullable=False)
    tickets = Column(Integer, nullable=False, default=0)
    ruby_amount = Column(Integer, nullable=False, default=0)
    total_price = Column(Integer, nullable=False, default=0)
    receipt_file_id = Column(String(512), nullable=True)
    receipt_status = Column(String(30), nullable=False)
    is_guest = Column(Boolean, nullable=False, default=False)
    joined_at = Column(DateTime, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    outcome = Column(String(30), nullable=False)
    archived_at = Column(DateTime, default=datetime.now, nullable=False)



class Settings(Base):
    __tablename__ = 'settings'


    id = Column(Integer, primary_key=True)

    key = Column(String(100), unique=True, nullable=False)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class Statistic(Base):
    __tablename__ = 'statistics'


    id = Column(Integer, primary_key=True)
    key = Column(String(100), unique=True, nullable=False)
    value = Column(Integer, default=0)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class PartyEvent(Base):
    __tablename__ = 'party_events'


    id = Column(Integer, primary_key=True)
    event_name = Column(String(255), nullable=False)
    event_date = Column(String(100), nullable=False)
    status = Column(String(50), default='active')
    total_participants = Column(Integer, default=0)
    total_donat = Column(Integer, default=0)
    total_ruby = Column(Integer, default=0)
    total_revenue = Column(Integer, default=0)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)


class PartyReport(Base):
    __tablename__ = 'party_reports'


    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, nullable=False)
    report_data = Column(Text, nullable=True)
    generated_at = Column(DateTime, default=datetime.now)


class ChatMember(Base):
    """Модуль активности группы - запись об участнике: когда пришёл, когда
    последний раз писал. Пополняется обычными сообщениями в группе (и
    сообщением-приветствием при входе). Админов/создателя группы модуль не
    трогает (проверяется на лету через get_chat_member, не хранится тут
    отдельным полем)."""
    __tablename__ = 'activity_chat_members'

    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    full_name = Column(String(255), default="")
    username = Column(String(255), default="")
    verified = Column(Boolean, default=False)
    last_seen = Column(DateTime, default=datetime.now)
    joined_at = Column(DateTime, default=datetime.now)
    warned_at = Column(DateTime, nullable=True)  # больше не используется (раньше было для автокика)


class ChatActivityDaily(Base):
    """Сколько сообщений человек написал в группе за конкретный день - чтобы
    понимать РЕАЛЬНУЮ активность (сколько дней из последних N реально писал),
    а не только "когда последний раз" (last_seen может быть недавним из-за
    одного случайного сообщения, а до этого человек молчал неделями)."""
    __tablename__ = 'activity_daily'

    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    date = Column(String(10), nullable=False, index=True)  # 'YYYY-MM-DD'
    message_count = Column(Integer, default=0)
    # Отметился ли явно кнопкой "✅ Я здесь" в этот день - отдельно от
    # message_count, потому что это НАДЁЖНЕЕ пассивного трекинга по
    # сообщениям: человек мог просто читать чат и ничего не написать, но
    # реально быть "здесь" - или наоборот, написать одно случайное сообщение
    # и на самом деле не особо следить за темой.
    checked_in = Column(Boolean, default=False)
    # Напоминали ли уже сегодня этому человеку про "Я здесь" (после удаления
    # его сообщения) - чтобы не слать одно и то же на КАЖДОЕ следующее
    # сообщение, пока он не отметится, а только один раз за день.
    gate_nudged = Column(Boolean, default=False)
    # id сообщения-напоминания ("🔒 Имя, отметьтесь..."), чтобы удалить его,
    # как только человек всё-таки нажмёт "Я здесь" - не держать в чате
    # уже неактуальное напоминание.
    gate_nudge_message_id = Column(BigInteger, nullable=True)




class ClickerTapCreditReceipt(Base):
    """Unique tap credit posting in the BOT DB, committed with PlusPoint.

    A future Clicker outbox will store the matching event key locally before
    sending the award. The receipt makes retries safe without double credits.
    """
    __tablename__ = "clicker_tap_credit_receipts"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False)
    event_key = Column(String(80), nullable=False)
    credited_amount = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (
        UniqueConstraint("user_id", "event_key", name="uq_clicker_tap_credit"),
    )


class BankSalaryTaxRecord(Base):
    """Immutable receipt for an actual payroll credit and income-tax withholding.

    Gross and tax are posted to PlusPoint in the same database transaction.
    The recipient wallet receives gross minus tax; bank treasury receives tax.
    """
    __tablename__ = 'scm_bank_salary_taxes'
    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    gross = Column(BigInteger, nullable=False)
    tax = Column(BigInteger, nullable=False)
    net = Column(BigInteger, nullable=False)
    tax_bps = Column(Integer, nullable=False)
    salary_plus_id = Column(Integer, nullable=False, unique=True)
    tax_plus_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class BankPurchaseDetail(Base):
    """Immutable receipt metadata for an actual, committed E purchase.

    Primary identity is the PlusPoint id.  It is created in the same DB
    transaction as the charge, so the audit cannot outlive or predate payment.
    """
    __tablename__ = 'scm_bank_purchase_details'
    plus_point_id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    item = Column(String(120), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ClickerPurchaseReceipt(Base):
    """BOT-authoritative Clicker purchase, committed in the same transaction as E debit.

    The Clicker database stores only an idempotent local projection of this record.
    A crash between databases cannot erase the purchased entitlement.
    """
    __tablename__ = "clicker_purchase_receipts"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    kind = Column(String(24), nullable=False)  # upgrade | tour
    item_key = Column(String(50), nullable=False)
    price_e = Column(Integer, nullable=False)
    value = Column(Integer, nullable=False)
    target_level = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (
        UniqueConstraint("user_id", "request_key", name="uq_clicker_purchase_receipt"),
    )


class ClickerTransferReceipt(Base):
    """Deduplication ledger in the BOT database, committed with E postings.

    One caller-generated key per sender; unique constraint survives restarts.
    """
    __tablename__ = "clicker_transfer_receipts"
    id = Column(Integer, primary_key=True)
    sender_id = Column(BigInteger, nullable=False)
    request_key = Column(String(80), nullable=False)
    receiver_id = Column(BigInteger, nullable=False)
    debit_amount = Column(Integer, nullable=False)
    credited_amount = Column(Integer, nullable=False)
    commission_amount = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (
        UniqueConstraint("sender_id", "request_key", name="uq_clicker_transfer_receipt"),
    )


class ReceiptApplicationDecision(Base):
    """Immutable proof and reviewer snapshot for a reviewed application."""
    __tablename__ = "receipt_application_decisions"
    id = Column(Integer, primary_key=True)
    slot = Column(Integer, nullable=False, index=True)
    round_token = Column(String(128), nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False)
    topup_id = Column(Integer, nullable=True)
    receipt_file_id = Column(String(512), nullable=False)
    nickname = Column(String(100), nullable=False, default="")
    tag = Column(String(50), nullable=False, default="")
    role = Column(String(30), nullable=False)
    tickets = Column(Integer, nullable=False, default=0)
    diamonds = Column(Integer, nullable=False, default=0)
    price = Column(Integer, nullable=False, default=0)
    status = Column(String(20), nullable=False)
    reviewer_id = Column(BigInteger, nullable=True)
    reviewer_name = Column(String(255), nullable=False, default="")
    reviewer_role = Column(String(20), nullable=False, default="")
    approval_id = Column(Integer, nullable=True)
    reviewed_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ReceiptApproval(Base):
    __tablename__ = "receipt_approvals"

    id = Column(Integer, primary_key=True)
    admin_id = Column(BigInteger, nullable=False, index=True)
    player_id = Column(BigInteger, nullable=False)
    source = Column(String(60), nullable=False)
    contribution_id = Column(Integer, nullable=True, unique=True)
    approved_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    level = Column(Integer, nullable=True)
    supervisor_id = Column(BigInteger, nullable=True)
    disciplined_at = Column(DateTime, nullable=True, index=True)
    points_removed = Column(BigInteger, nullable=False, default=0)


class PlusPoint(Base):
    """Лог начислений "+" в группе - каждая строка = одно событие, а не
    просто суммарный счётчик. Хранится полным логом (не просто числом в
    Participant), чтобы можно было: (1) считать дневной лимит выдачи по
    giver_id за конкретный день, (2) списывать баллы при обмене на награду
    (гость без очереди) отдельной строкой с отрицательным amount, не теряя
    историю, (3) при желании посмотреть, кто кому и когда ставил +.

    Привязано к РЕАЛЬНОМУ Telegram user_id (не к синтетическому id второго
    профиля) - система репутации касается человека в группе, а не
    конкретного игрового профиля."""
    __tablename__ = 'plus_points'

    __table_args__ = (Index('ix_plus_points_chat_receiver', 'chat_id', 'receiver_id'),)

    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    giver_id = Column(BigInteger, nullable=False, index=True)
    receiver_id = Column(BigInteger, nullable=False, index=True)
    amount = Column(Integer, default=1)  # +1 обычное начисление, отрицательное - списание/обнуление
    reason = Column(String(30), default='group_plus')  # 'group_plus' / 'redeem_guest' / 'admin_reset' / 'admin_grant' / 'admin_deduct' / 'admin_direct_send' / 'salary'
    created_at = Column(DateTime, default=datetime.now)


class PlusResetRequest(Base):
    """Заявка на обнуление баллов - в отличие от начисления/списания (прямое
    действие любого админа из "🚫 НЕ ТРОГАТЬ"), полное обнуление считается
    более серьёзным/необратимым шагом - оформляется заявкой с причиной и
    требует подтверждения (принять/отказать) от кого-то из супер-админов,
    прежде чем реально произойдёт. Это не про права доступа (заявку тоже
    создают только из "🚫 НЕ ТРОГАТЬ", то есть тоже супер-админ) - это
    сознательная пауза/второй взгляд перед необратимым действием."""
    __tablename__ = 'plus_reset_requests'

    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    requested_by = Column(BigInteger, nullable=False)
    target_user_ids = Column(String(500), default="")  # через запятую
    reason = Column(String(500), default="")
    status = Column(String(20), default='pending', index=True)  # pending / accepted / declined
    admin_message_ids = Column(String(500), default="")  # "chat_id:msg_id,chat_id:msg_id" - чтобы после решения убрать кнопки у ВСЕХ разосланных копий, не только у той, с которой решение приняли
    created_at = Column(DateTime, default=datetime.now)
    decided_at = Column(DateTime, nullable=True)
    decided_by = Column(BigInteger, nullable=True)


class PlusWeeklyRank(Base):
    """Снимок топ-3 недели по приросту баллов "Е" - одна строка на человека
    на неделю (кто был на 1/2/3 месте). Нужна не просто для истории, а чтобы
    считать "удерживает позицию N недель подряд" (см. get_position_streak) -
    если 4 недели подряд человек на 1 месте - это и есть "держит 1 место
    месяц", начисляется бонус."""
    __tablename__ = 'plus_weekly_ranks'

    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    position = Column(Integer, nullable=False)  # 1 / 2 / 3
    week_points = Column(Integer, default=0)  # прирост баллов за эту неделю - для истории/показа
    week_start = Column(String(10), nullable=False, index=True)  # 'YYYY-MM-DD' - понедельник недели
    created_at = Column(DateTime, default=datetime.now)


class SalariedAdmin(Base):
    """Админ группы "на зарплате" - раз в месяц автоматически получает
    monthly_salary баллов "Е" (см. maybe_pay_salaries в handlers.py), плюс
    получает доступ к личной отправке баллов другим (кнопка "📤 Отправить
    Е-баллы" в профиле, до 50/сутки). Такие люди ИСКЛЮЧЕНЫ из рейтинга по
    Е-баллам и еженедельного топ-3 - зарплата не должна выглядеть как
    "выигрыш" в конкурентной системе."""
    __tablename__ = 'salaried_admins'

    id = Column(Integer, primary_key=True)
    chat_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    monthly_salary = Column(Integer, default=0)
    last_paid_at = Column(DateTime, nullable=True)
    added_at = Column(DateTime, default=datetime.now)


class Giveaway(Base):
    """Розыгрыш - параллельная от основного сбора SCM Party система: за деньги
    покупаешь "вечеринки" (билеты) на конкретный турнир/ивент, при достижении
    порога (raffle_threshold) попадаешь в сам розыгрыш ценного приза (⭐ в
    списке). Публикуется фото/видео + описание в привязанный топик
    (get_giveaway_chat_id/topic_id), список участников - отдельным сообщением
    следом, которое обновляется (редактируется) при каждом новом участнике."""
    __tablename__ = 'giveaways'

    id = Column(Integer, primary_key=True)
    is_active = Column(Boolean, default=True)

    media_file_id = Column(String(500), default="")
    media_type = Column(String(20), default="")  # 'photo' | 'video'
    description = Column(Text, default="")

    event_day = Column(Integer, default=0)
    event_month = Column(Integer, default=0)
    event_year = Column(Integer, default=0)
    event_time = Column(String(20), default="")

    payment_method = Column(String(30), default="")
    payment_phone = Column(String(100), default="")
    payment_bank = Column(String(100), default="")
    payment_comment = Column(String(300), default="")

    total_tickets = Column(Integer, default=0)
    min_tickets = Column(Integer, default=1)
    raffle_threshold = Column(Integer, default=1)

    media_chat_id = Column(BigInteger, default=0)
    media_message_id = Column(BigInteger, default=0)
    list_chat_id = Column(BigInteger, default=0)
    list_message_id = Column(BigInteger, default=0)

    created_at = Column(DateTime, default=datetime.now)


class GiveawayParticipant(Base):
    """Один участник розыгрыша - купленные "вечеринки" (билеты), статус
    оплаты (pending - ждём чек/подтверждение, paid - подтверждено и уже в
    публичном списке, rejected - чек отклонён)."""
    __tablename__ = 'giveaway_participants'

    id = Column(Integer, primary_key=True)
    giveaway_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)

    name = Column(String(255), default="")
    username = Column(String(255), default="")
    game_nickname = Column(String(255), default="")
    game_tag = Column(String(255), default="")

    tickets = Column(Integer, default=0)
    status = Column(String(20), default='pending')
    receipt_file_id = Column(String(500), default="")

    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)



# Создание движка и сессии
# connect_args: check_same_thread=False - разрешаем использовать соединение из разных
# asyncio-задач (бот однопоточный, но обработчики чередуются в event loop);
# timeout=15 - если БД на секунду занята другим запросом, ждём вместо мгновенного
# "database is locked". WAL-режим (ниже) даёт читателям и писателю работать
# параллельно, не блокируя друг друга - именно это раньше вызывало случайные
# "Произошла ошибка" на ровном месте при обычных нажатиях кнопок.
_connect_args = {}
_pool_kwargs = {}
if config.DATABASE_URL.startswith('sqlite'):
    _connect_args = {'check_same_thread': False, 'timeout': 15}
elif config.DATABASE_URL.startswith('postgresql'):
    # Bound libpq connection establishment independently of pool checkout.
    _connect_args = {'connect_timeout': 5}
    # PostgreSQL по умолчанию у SQLAlchemy разрешает всего 5+10=15
    # одновременных подключений (pool_size=5, max_overflow=10) - при
    # реальной нагрузке (бот+Алиса+кликер в потоках, см. _offload в
    # clicker_api.py) это становится новым узким местом вместо старого
    # SQLite-ограничения на одного писателя. Проверено нагрузочным тестом:
    # без этой настройки PostgreSQL оказался МЕДЛЕННЕЕ SQLite под той же
    # нагрузкой (300 запросов) именно из-за очереди за свободным
    # подключением из пула, а не из-за самой базы.
    # Числа ниже с запасом, а не впритык: у самого PostgreSQL сервера
    # обычно max_connections=100 по умолчанию - если занять пулом все 100,
    # не останется места ни на что другое (админка, мониторинг, другой
    # процесс). 20+30=50 оставляет существенный запас; можно увеличить,
    # если реальный сервер настроен на больший лимит подключений.
    _pool_kwargs = {'pool_size': max(1, int(os.getenv('SCM_BOT_PG_POOL_SIZE', '20'))), 'max_overflow': max(0, int(os.getenv('SCM_BOT_PG_MAX_OVERFLOW', '30'))), 'pool_timeout': max(1, int(os.getenv('SCM_BOT_PG_POOL_TIMEOUT', '30'))), 'pool_pre_ping': True}

if config.DATABASE_URL.startswith('sqlite:///') and not config.DATABASE_URL.startswith('sqlite:////'):
    import os as _os
    _db_path = config.DATABASE_URL[len('sqlite:///'):]
    _parent = _os.path.dirname(_db_path)
    if _parent:
        _os.makedirs(_parent, exist_ok=True)
engine = create_engine(config.DATABASE_URL, echo=config.DEBUG, connect_args=_connect_args, **_pool_kwargs)

if config.DATABASE_URL.startswith('sqlite'):
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

SessionLocal = sessionmaker(bind=engine)


def _get_sqlalchemy_column_type_sql(column) -> str:
    """Возвращает SQL-тип колонки для ALTER TABLE ADD COLUMN.

    БАГ, который это чинит: раньше типы были захардкожены под SQLite
    (DATETIME, INTEGER-как-булево) - на PostgreSQL "DATETIME" не
    существующий тип вообще (нужен TIMESTAMP), а "BOOLEAN DEFAULT 0/1"
    PostgreSQL отклоняет как несовпадение типов (нужно TRUE/FALSE).
    Проверено реальной автомиграцией на настоящем PostgreSQL - без этой
    правки колонки Boolean/DateTime просто не добавлялись бы при переходе
    со старой схемы на новую."""
    from sqlalchemy import Integer, BigInteger, String, Boolean, DateTime, Float, Text, Enum as SAEnum
    is_postgres = engine.dialect.name == 'postgresql'
    col_type = column.type
    # ВАЖНО: BigInteger - подклассIntegerа в SQLAlchemy, поэтому проверка
    # именно BigInteger должна идти ДО общей проверки Integer - иначе
    # BigInteger-колонка (chat_id и т.п.) при автодобавлении получила бы
    # обычный INTEGER (32 бита) вместо BIGINT, и ровно та же ошибка
    # "integer out of range" повторилась бы уже для будущих обновлений схемы.
    if isinstance(col_type, BigInteger):
        return "BIGINT"
    if isinstance(col_type, Integer):
        return "INTEGER"
    if isinstance(col_type, Float):
        return "DOUBLE PRECISION" if is_postgres else "REAL"
    if isinstance(col_type, (String, SAEnum)):
        return "TEXT"
    if isinstance(col_type, Boolean):
        return "BOOLEAN"
    if isinstance(col_type, DateTime):
        return "TIMESTAMP" if is_postgres else "DATETIME"
    if isinstance(col_type, Text):
        return "TEXT"
    return "TEXT"


def migrate_db():
    """
    Автомиграция: добавляет недостающие колонки в уже существующие таблицы
    SQLite, не удаляя и не трогая существующие данные.

    Нужно, потому что Base.metadata.create_all() создаёт таблицы ТОЛЬКО если
    их ещё нет - если модель изменилась (добавили поле), а таблица уже
    существует, create_all() её не обновит, и будет падать
    "no such column: ...".
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing_tables = inspector.get_table_names()

    # Разовая уборка "осиротевших" таблиц - остались от удалённых фич (премиум,
    # Blackjack, голосование за время). Автомиграция раньше умела только
    # ДОБАВЛЯТЬ колонки/индексы, но никогда не удаляла целые таблицы - они
    # молча копились мёртвым весом в файле базы. Список зашит явно (а не
    # "всё, чего нет в текущих моделях"), чтобы случайно не снести что-то
    # чужое/будущее по ошибке.
    REMOVED_TABLES = ('premium_slots', 'premium_payments', 'blackjack_teams', 'time_polls', 'time_votes', 'activity_pending_verifications', 'bot_topic_bindings', 'refund_carryover')
    with engine.connect() as conn:
        for table_name in REMOVED_TABLES:
            if table_name not in existing_tables:
                continue
            try:
                conn.execute(text(f'DROP TABLE IF EXISTS {table_name}'))
                conn.commit()
                print(f"✅ Миграция: удалена неиспользуемая таблица {table_name}")
            except Exception as e:
                print(f"⚠️ Миграция: не удалось удалить таблицу {table_name}: {e}")
                conn.rollback()

    # Reflect existing PostgreSQL columns and indexes in batches rather than
    # sending two catalog requests per table over the database connection.
    # SQLite retains its established per-table migration path.
    pg_columns = pg_indexes = None
    if engine.dialect.name == 'postgresql':
        names = [table.name for table in Base.metadata.sorted_tables if table.name in existing_tables]
        if names:
            pg_columns = inspector.get_multi_columns(filter_names=names)
            pg_indexes = inspector.get_multi_indexes(filter_names=names)

    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue  # новую таблицу create_all() создаст сам

            columns = pg_columns.get((table.schema, table.name)) if pg_columns is not None else None
            if columns is None:
                columns = inspector.get_columns(table.name)
            existing_columns = {col['name'] for col in columns}

            for column in table.columns:
                if column.name in existing_columns:
                    continue

                col_type_sql = _get_sqlalchemy_column_type_sql(column)
                default_clause = ""
                is_postgres = engine.dialect.name == 'postgresql'

                if column.default is not None and column.default.is_scalar:
                    default_val = column.default.arg
                    if isinstance(default_val, bool):
                        # БАГ, который это чинит: "DEFAULT 0/1" на булевой
                        # колонке PostgreSQL отклоняет как несовпадение
                        # типов (нужно TRUE/FALSE) - SQLite же понимает
                        # только 0/1 (у него нет отдельного булевого литерала).
                        if is_postgres:
                            default_clause = f" DEFAULT {'TRUE' if default_val else 'FALSE'}"
                        else:
                            default_clause = f" DEFAULT {1 if default_val else 0}"
                    elif isinstance(default_val, (int, float)):
                        default_clause = f" DEFAULT {default_val}"
                    elif isinstance(default_val, str):
                        escaped = default_val.replace("'", "''")
                        default_clause = f" DEFAULT '{escaped}'"

                try:
                    conn.execute(text(
                        f'ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type_sql}{default_clause}'
                    ))
                    conn.commit()
                    print(f"✅ Миграция: добавлена колонка {table.name}.{column.name}")
                except Exception as e:
                    # БАГ, который это чинит: PostgreSQL (в отличие от SQLite)
                    # "отравляет" всю транзакцию после первой же ошибки -
                    # без rollback ВСЕ последующие ALTER TABLE в этом же
                    # соединении падали бы с "current transaction is
                    # aborted", даже если сами по себе были бы корректны.
                    # Проверено реальным прогоном на PostgreSQL.
                    conn.rollback()
                    print(f"⚠️ Миграция {table.name}.{column.name}: {e}")

            # Индексы (index=True в модели) - create_all() создаёт их только для
            # НОВЫХ таблиц. Для уже существующих таблиц (как у всех, кто уже
            # пользуется ботом) нужно добавлять их отдельно - иначе, например,
            # поиск по game_tag/фильтр по role годами делают full table scan по
            # мере роста базы (участники не удаляются, только сбрасываются в
            # PENDING), и бот со временем начинает всё заметнее "тупить".
            indexes = pg_indexes.get((table.schema, table.name)) if pg_indexes is not None else None
            if indexes is None:
                indexes = inspector.get_indexes(table.name)
            existing_indexes = {ix['name'] for ix in indexes}
            for column in table.columns:
                if not column.index:
                    continue
                index_name = f"ix_{table.name}_{column.name}"
                if index_name in existing_indexes:
                    continue
                try:
                    conn.execute(text(
                        f'CREATE INDEX IF NOT EXISTS {index_name} ON {table.name} ({column.name})'
                    ))
                    conn.commit()
                    print(f"✅ Миграция: добавлен индекс {index_name}")
                except Exception as e:
                    # Та же защита от "отравленной" транзакции, что и для
                    # колонок выше - на всякий случай, чтобы одна неудачная
                    # попытка не заблокировала остальные индексы в этом же
                    # соединении на PostgreSQL.
                    conn.rollback()
                    print(f"⚠️ Миграция индекса {index_name}: {e}")

            # Explicit composite indexes also need migration on existing tables.
            for index in table.indexes:
                if index.name != 'ix_plus_points_chat_receiver' or index.name in existing_indexes:
                    continue
                try:
                    index.create(bind=conn, checkfirst=True)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise


def init_db():
    """Инициализация базы данных"""
    Base.metadata.create_all(engine)
    migrate_db()
    from deployment_checks import require_schema
    require_schema(engine, Base.metadata)
    print("✅ База данных SCM Party инициализирована")




# Bank counter-entries share PlusPoint transactions and the standard backup schema.
from bank_ledger import install as _install_bank_ledger
BankTotals, BankLedger = _install_bank_ledger(PlusPoint, Base.metadata)
