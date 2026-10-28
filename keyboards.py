"""
keyboards.py - Все клавиатуры SCM Party Bot
"""

from typing import List, Optional, Dict
from aiogram.types import (
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from utils import sanitize_text
from config import config


class Keyboards:
    """Все клавиатуры бота"""

    # ===== ГЛАВНОЕ МЕНЮ (кнопки ПОД полем ввода текста) =====
    @staticmethod
    def main_keyboard(is_admin_user: bool = False) -> ReplyKeyboardMarkup:
        """
        Постоянное меню внизу экрана (Reply-клавиатура).
        Показывается после /start и остаётся под полем ввода.

        Победитель/Оплата/Гости убраны отсюда - это функции админ-панели,
        не нужны как быстрый доступ в общем меню.

        "🎁 Розыгрыши" - ВСЕГДА видна всем (не только пока есть активный
        розыгрыш), чтобы не пропадала/появлялась непредсказуемо - при
        отсутствии активного розыгрыша сам обработчик кнопки просто скажет
        об этом, а не прячет саму кнопку.
        """
        keyboard = [
            [KeyboardButton(text="🎟 УЧАСТВОВАТЬ")],
            [KeyboardButton(text="🎁 Розыгрыши")],
            [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="📋 Список")],
            [KeyboardButton(text="📊 Статистика"), KeyboardButton(text="🏆 Рейтинг")],
            [KeyboardButton(text="🆘 Поддержка"), KeyboardButton(text="ℹ️ Помощь")],
        ]

        # БАГ, который это чинит: кнопка "🎮 SCM Clicker" раньше жила прямо в
        # общем reply-меню под полем ввода (вперемешку с "Участвовать",
        # "Профиль" и т.д.) - по просьбе перенесена в нативную menu-button
        # Telegram (значок слева от поля ввода, рядом со смайликами) - см.
        # bot.set_chat_menu_button в bot.py. Reply-кнопку отсюда убрали
        # совсем, чтобы Mini App не дублировался в двух местах одновременно.

        if is_admin_user:
            keyboard.append([KeyboardButton(text="⚙️ Панель администратора")])

        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Выберите действие..."
        )

    @staticmethod
    def collection_selection_reply(first_time: str = "", second_time: str = "") -> ReplyKeyboardMarkup:
        """Collection choice is a real Telegram reply keyboard below input."""
        one = "🟢 Сбор №1" + (f" — {first_time}" if first_time else "")
        two = "🔵 Сбор №2" + (f" — {second_time}" if second_time else "")
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text=one)],
                [KeyboardButton(text=two)],
                [KeyboardButton(text="⬅️ Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Выберите сбор...",
        )

    @staticmethod
    def collection_two_role_reply(*, dealer: bool, sponsor: bool,
                                  guest: bool, e_guest_cost: int = 0) -> ReplyKeyboardMarkup:
        """Slot-2 role selection shown below the text field, not inline."""
        rows = []
        if dealer:
            rows.append([KeyboardButton(text="🎟 Дилер — сбор №2")])
        if sponsor:
            rows.append([KeyboardButton(text="💎 Спонсор — сбор №2")])
        if guest:
            rows.append([KeyboardButton(text="🎲 Гость — сбор №2")])
        if e_guest_cost:
            rows.append([KeyboardButton(text=f"🎖 Гость за {e_guest_cost} Е — сбор №2")])
        rows.append([KeyboardButton(text="⬅️ Назад")])
        return ReplyKeyboardMarkup(
            keyboard=rows, resize_keyboard=True,
            input_field_placeholder="Выберите роль сбора №2...",
        )

    @staticmethod
    def admin_collection_roster_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📋 Точный список №1"), KeyboardButton(text="📋 Точный список №2")],
                [KeyboardButton(text="📋 Компактный №1"), KeyboardButton(text="📋 Компактный №2")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ], resize_keyboard=True, input_field_placeholder="Список: выберите сбор...",
        )

    # ===== АДМИН-ПАНЕЛЬ: КОРЕНЬ + СТАТИЧНЫЕ ПОДМЕНЮ (reply-кнопки снизу вместо инлайна) =====
    # Экраны со списками, где нужен конкретный ID записи (бэкапы, участники,
    # активность и т.д.) ОСТАЮТСЯ инлайн-сообщениями - reply-кнопки технически
    # не могут нести ID конкретной записи, только статичный текст. Поэтому
    # переведены на reply только те уровни, что представляют собой фиксированный
    # список пунктов меню (не зависящий от количества записей в базе).
    @staticmethod
    def admin_root_keyboard(show_danger_zone: bool = True, show_collection_start: bool = True) -> ReplyKeyboardMarkup:
        keyboard = [
            [KeyboardButton(text="🎮 Пригласить в игру")],
        ]
        if show_collection_start:
            # БАГ, который это чинит: пока уже идёт какой-то сбор (обычный или
            # тестовый), эти три кнопки всё равно были видны и нажимаемы -
            # случайный повторный запуск поверх уже открытого сбора путал
            # настройки (лимиты/оплату/анонс) без явной ошибки для админа.
            # Прячем физически, а не просто блокируем при нажатии.
            keyboard.append([KeyboardButton(text="🤖 Авторежим")])
            keyboard.append([KeyboardButton(text="🕹 Ручной сбор")])
            keyboard.append([KeyboardButton(text="🧪 Тестовый сбор")])
        keyboard += [
            [KeyboardButton(text="🎁 Розыгрыш")],
            [KeyboardButton(text="🎛 Управление SCM вечеринок")],
            [KeyboardButton(text="👥 Управление Учас/Гос")],
            [KeyboardButton(text="📊 Статистика SCM")],
            [KeyboardButton(text="📋 Финальный список")],
            [KeyboardButton(text="✅ Завершить/закрыть сбор")],
        ]
        if show_danger_zone:
            keyboard.append([KeyboardButton(text="👑 Супер админ панель")])
        keyboard.append([KeyboardButton(text="🔙 Главное меню")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Панель администратора..."
        )

    @staticmethod
    def admin_finish_close_reply() -> ReplyKeyboardMarkup:
        """"✅ Завершить/закрыть сбор" - объединяет две ПРИНЦИПИАЛЬНО разные по
        последствиям кнопки на одном экране с объяснением, чтобы админ не
        путал их: "Завершить" учитывает участие в рейтинге и увеличивает
        счётчик вечеринок, "Закрыть" - чистая отмена без этого. Сами
        обработчики этих кнопок не изменились - реагируют по тексту, откуда
        бы кнопку ни нажали."""
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🎯 Завершить сбор")],
                [KeyboardButton(text="⏸ Закрыть сбор")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Завершить/закрыть сбор..."
        )

    @staticmethod
    def admin_test_collection_reply(test_active: bool) -> ReplyKeyboardMarkup:
        keyboard = [[KeyboardButton(text="🔍 Сбор проверка")]]
        if test_active:
            keyboard.append([KeyboardButton(text="✅ Перевести в реальный сбор")])
        # "❌ Завершить тестовый сбор" видна всегда, не только пока
        # test_active - обработчик сам вежливо сообщает "сбор не идёт", если
        # нажать её впустую, ничего не ломает.
        keyboard.append([KeyboardButton(text="❌ Завершить тестовый сбор")])
        keyboard.append([KeyboardButton(text="🔙 Назад к панели")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Тестовый сбор..."
        )

    @staticmethod
    def admin_giveaway_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="➕ Создать розыгрыш")],
                [KeyboardButton(text="📋 Список розыгрыша"), KeyboardButton(text="🧾 Все чеки")],
                [KeyboardButton(text="➕ Добавить вручную"), KeyboardButton(text="❌ Удалить из списка")],
                [KeyboardButton(text="🏁 Завершить розыгрыш")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Розыгрыш..."
        )

    @staticmethod
    def admin_manual_collection_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🎫 Сбор только Дилеры")],
                [KeyboardButton(text="💎 Сбор только Спонсоры")],
                [KeyboardButton(text="🎫💎 Дилеры и Спонсоры")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Ручной сбор..."
        )

    @staticmethod
    def admin_manage_scm_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="💰 Настройка оплаты/доп. пакетов")],
                [KeyboardButton(text="🔎 Занятые места и чеки")],
                [KeyboardButton(text="📝 Настройка Анонса")],
                [KeyboardButton(text="📣 Рассылка")],
                [KeyboardButton(text="➕ Система +")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Управление SCM вечеринок..."
        )

    @staticmethod
    def admin_plus_system_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📋 Список баллов")],
                [KeyboardButton(text="🔄 Обнулить пользователю")],
                [KeyboardButton(text="➕ Добавить в текущий сбор")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Система +..."
        )

    @staticmethod
    def admin_activity_list_nav_reply(page: int, total_pages: int) -> ReplyKeyboardMarkup:
        """Листание "Посмотреть активность" снизу - без единой инлайн-кнопки в
        самом сообщении со списком (по просьбе: сверху только текст списка)."""
        keyboard = []
        nav_row = []
        if page > 0:
            nav_row.append(KeyboardButton(text="◀️ Пред"))
        if page < total_pages - 1:
            nav_row.append(KeyboardButton(text="След ▶️"))
        if nav_row:
            keyboard.append(nav_row)
        keyboard.append([KeyboardButton(text="🔙 Назад")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder=f"Страница {page + 1}/{total_pages}..."
        )

    @staticmethod
    def admin_users_list_reply(page: int, total_pages: int) -> ReplyKeyboardMarkup:
        keyboard = [[KeyboardButton(text="🔎 Поиск по нику/тегу")]]
        nav_row = []
        if page > 0:
            nav_row.append(KeyboardButton(text="◀️ Пред"))
        if page < total_pages - 1:
            nav_row.append(KeyboardButton(text="След ▶️"))
        if nav_row:
            keyboard.append(nav_row)
        keyboard.append([KeyboardButton(text="🔙 Назад")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard, resize_keyboard=True,
            input_field_placeholder="Поиск по нику или тегу..."
        )

    @staticmethod
    def admin_manage_users_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="➕ Создать / Добавить участников бота")],
                [KeyboardButton(text="👤 Управление пользователями")],
                [KeyboardButton(text="👥 Участники сборов №1/№2")],
                [KeyboardButton(text="🎲 Гости SCM")],
                [KeyboardButton(text="👥 Активность пользователей")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Управление Учас/Гос..."
        )

    @staticmethod
    def admin_manage_users_users_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="👥 Пользователи бота")],
                [KeyboardButton(text="🚫 Без регистрации")],
                [KeyboardButton(text="🔎 Поиск по нику/тегу")],
                [KeyboardButton(text="⛔ Заблокированные")],
                [KeyboardButton(text="🗑 Удаление участников")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Управление пользователями..."
        )

    @staticmethod
    def admin_create_add_users_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="➕ Создать пользователя")],
                [KeyboardButton(text="➕ Добавить в участники сбора")],
                [KeyboardButton(text="🗑 Удалить с текущего сбора")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Создать/Добавить участников..."
        )

    @staticmethod
    def admin_danger_zone_reply(show_admin_management: bool = False) -> ReplyKeyboardMarkup:
        """show_admin_management - кнопки "Добавить администратора"/"Удалить
        админа" видят ТОЛЬКО супер-админы из .env (is_super_admin), а не любой
        админ - иначе динамически добавленный админ мог бы сам себя или кого-то
        ещё бесконтрольно повышать/понижать. Именно поэтому это параметр
        клавиатуры (кнопки физически отсутствуют для остальных), а не только
        проверка внутри обработчика."""
        keyboard = [
            [KeyboardButton(text="💾 Бэкапы")],
            [KeyboardButton(text="📤 Экспорт SCM")],
            [KeyboardButton(text="📦 Экспорт SCM + Clicker ZIP")],
            [KeyboardButton(text="📥 Импорт SCM")],
            [KeyboardButton(text="👥 Привязка к группе")],
            [KeyboardButton(text="📂 Топики сборов")],
            [KeyboardButton(text="🔄 Рассылка обновлений")],
            [KeyboardButton(text="🔁 Повторить анонс сбора")],
            [KeyboardButton(text="🔗 Пригласить по ID")],
            [KeyboardButton(text="🔄 Сброс SCM")],
        ]
        if show_admin_management:
            keyboard.append([KeyboardButton(text="➕ Добавить администратора")])
            keyboard.append([KeyboardButton(text="➖ Удалить админа")])
            keyboard.append([KeyboardButton(text="➕ Управление системой +")])
        keyboard.append([KeyboardButton(text="🔙 Назад к панели")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Супер админ панель..."
        )

    @staticmethod
    def admin_scm_settings_reply() -> ReplyKeyboardMarkup:
        """Shared settings route to each collection through slot pickers."""
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📊 Настроить пороги")],
                [KeyboardButton(text="💰 Настройка оплаты")],
                [KeyboardButton(text="📦 Докупить пакеты")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Настройки вечеринок..."
        )

    @staticmethod
    def admin_announce_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✏️ Редактировать")],
                [KeyboardButton(text="📤 Отправить анонс в группу")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Настройка Анонса..."
        )

    @staticmethod
    def admin_guests_reply() -> ReplyKeyboardMarkup:
        """"🔢 Сколько гостей" (лимит гостей), "📋 Список гостей" и
        "♻️ Сброс в ожидание" убраны - лимит гостей теперь задаётся прямо
        при открытии сбора (🤖 Авторежим / 🕹 Ручной сбор), а список гостей
        и так виден в "📋 Финальный список". Рандомайзер оставлен - его
        можно запустить вручную досрочно, не дожидаясь автозапуска при
        заполнении мест."""
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🗑 Удалить гостя")],
                [KeyboardButton(text="🎲 Запустить рандомайзер")],
                [KeyboardButton(text="📋 Предварительный список гостей")],
                [KeyboardButton(text="✍️ Вставить список гостей")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Гости SCM..."
        )

    @staticmethod
    def admin_final_list_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📋 Компактный список")],
                [KeyboardButton(text="📄 Экспорт в JSON"), KeyboardButton(text="📊 Экспорт в Excel")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Финальный список..."
        )

    @staticmethod
    def admin_group_binding_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="✏️ Изменить группу подписки")],
                [KeyboardButton(text="🏠 Привязка к комнате (ники)")],
                [KeyboardButton(text="📢 Привязка к комнате (приветствие/анонс)")],
                [KeyboardButton(text="📌 Привязка чата рассылок")],
                [KeyboardButton(text="🎁 Привязка топика (розыгрыш)")],
                [KeyboardButton(text="⭐️ Привязка топика (Е-баллы)")],
                [KeyboardButton(text="🔄 Проверить настройки")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Привязка к группе..."
        )

    @staticmethod
    def admin_activity_reply(enabled: bool, gate_enabled: bool = False) -> ReplyKeyboardMarkup:
        """Подраздел "Активность пользователей" - тоже статичный набор пунктов
        (не список с ID), поэтому тоже переведён на reply-кнопки, вложен на
        уровень глубже корня - "Назад" ведёт не в корень, а в родительский
        раздел "Управление Учас/Гос" (handle_admin_activity_back_btn)."""
        toggle_label = "🔴 Выключить модуль" if enabled else "🟢 Включить модуль"
        gate_label = "🔓 Выключить барьер до отметки" if gate_enabled else "🔒 Включить барьер до отметки"
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="📊 Посмотреть активность")],
                [KeyboardButton(text="✅ Список отметившихся")],
                [KeyboardButton(text="❌ Список НЕ отметившихся")],
                [KeyboardButton(text="🗑 Удалить вручную")],
                [KeyboardButton(text=toggle_label)],
                [KeyboardButton(text=gate_label)],
                [KeyboardButton(text="🔄 Проверить сейчас")],
                [KeyboardButton(text="♻️ Сбросить активность")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Активность пользователей..."
        )

    # ===== МЕНЮ ПРОФИЛЯ (подменяет главное меню, пока человек "внутри" профиля) =====
    @staticmethod
    def profile_menu_keyboard(topup_text: str = "", show_cancel: bool = False,
                               usercol_text: str = "", switcher_rows: Optional[List[List[str]]] = None,
                               show_send_plus: bool = False, *,
                               cancel_primary: bool = False,
                               cancel_secondary: bool = False) -> ReplyKeyboardMarkup:
        """Функции профиля (История/Сбор за алмазы/Докупка/Переключение профилей)
        снизу экрана вместо инлайн-кнопок под сообщением - выход обратно кнопкой
        "🔙 Главное меню".
        show_send_plus - "📤 Отправить Е-баллы" - только зарплатным админам
        группы (см. is_salaried_admin), обычным участникам недоступно."""
        keyboard = []
        if topup_text:
            keyboard.append([KeyboardButton(text=topup_text)])
        if show_cancel or cancel_primary or cancel_secondary:
            keyboard.append([KeyboardButton(text="❌ Отменить участие в сборе")])
        keyboard.append([KeyboardButton(text="📋 История участия")])
        # "✏️ Сменить ник/тег" убрана по просьбе - смена ника/тега теперь
        # только командами /nickname и /tag прямо в чате бота (так же, как
        # раньше писали "+ник .../тег ..." в теме "Ники и теги"), а не
        # отдельной кнопкой-мастером в профиле.
        # Пользовательское создание сбора за алмазы отключено: функция не используется.
        # «Мой сбор» при уже существующем старом/активном сборе остаётся доступным.
        if usercol_text and usercol_text != "💎 Создать сбор (за алмазы)":
            keyboard.append([KeyboardButton(text=usercol_text)])
        # По просьбе - кнопка "📤 Отправить Е-баллы" убрана из профиля.
        # "Е"-баллы теперь только через Кликер, ручная отправка не нужна
        # (show_send_plus параметр оставлен в сигнатуре ради обратной
        # совместимости вызовов, но больше ни на что не влияет).
        for row in (switcher_rows or []):
            keyboard.append([KeyboardButton(text=t) for t in row])
        keyboard.append([KeyboardButton(text="🔙 Главное меню")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Меню профиля..."
        )

    # ===== МЕНЮ РЕЙТИНГА =====
    @staticmethod
    def rating_menu_keyboard() -> ReplyKeyboardMarkup:
        """Вкладки рейтинга снизу вместо инлайн под сообщением. Множественное
        число ("Донатеры"/"Спонсоры"/"Гости") специально - "Донатер"/"Спонсор"
        в единственном числе уже заняты клавиатурой выбора роли при регистрации,
        совпадение текста сломало бы её (см. role_selection_keyboard)."""
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🏆 Общий"), KeyboardButton(text="💰 Донатеры")],
                [KeyboardButton(text="💎 Спонсоры"), KeyboardButton(text="🎲 Гости")],
                [KeyboardButton(text="🔙 Главное меню")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Меню рейтинга..."
        )

    # ===== МЕНЮ ПОДДЕРЖКИ =====
    @staticmethod
    def support_menu_keyboard() -> ReplyKeyboardMarkup:
        """Меню обращения в поддержку: возврат в главное меню."""
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔙 Главное меню")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Меню поддержки..."
        )

    # ===== МЕНЮ ПОМОЩИ =====
    @staticmethod
    def help_menu_reply(is_admin_user: bool = False, is_super_admin_user: bool = False) -> ReplyKeyboardMarkup:
        """Стартовый экран "Помощь" - reply-кнопки, а не инлайн, как и весь
        остальной бот (инлайн тут ломает вид - зелёные кнопки прилипают прямо
        под сообщением ВМЕСТО обычной панели снизу, а не вместе с ней).
        "Раздел администратора" - только для админов, физически нет кнопки
        для остальных, а не просто спрятанный текст."""
        keyboard = [
            [KeyboardButton(text="👤 Раздел участника")],
            [KeyboardButton(text="📌 Полезные возможности")],
        ]
        if is_admin_user:
            keyboard.append([KeyboardButton(text="⚙️ Раздел администратора")])
        if is_super_admin_user:
            keyboard.append([KeyboardButton(text="👑 Раздел супер-админа")])
        keyboard.append([KeyboardButton(text="🔙 Главное меню")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Выберите раздел помощи..."
        )

    @staticmethod
    def help_detail_reply(section: str) -> ReplyKeyboardMarkup:
        """Chapter navigation for the actual help topics, under the text input."""
        from help_guides import HELP_GROUPS
        keyboard = [[KeyboardButton(text=name)] for name in HELP_GROUPS.get(section, [])]
        keyboard += [
            [KeyboardButton(text="🔙 К разделам помощи")],
            [KeyboardButton(text="🔙 Главное меню")],
        ]
        return ReplyKeyboardMarkup(
            keyboard=keyboard, resize_keyboard=True,
            input_field_placeholder="Выберите тему справки...",
        )

    @staticmethod
    def help_back_reply() -> ReplyKeyboardMarkup:
        """Клавиатура для конкретного раздела помощи (участник/возможности/админ) -
        назад к списку разделов или сразу в главное меню."""
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔙 К разделам помощи")],
                [KeyboardButton(text="🔙 Главное меню")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Помощь..."
        )

    # ===== ПОДТВЕРЖДЕНИЕ РОЛИ ГОСТЯ =====
    @staticmethod
    def role_selection_keyboard(show_donat: bool = True, show_ruby: bool = True, show_guest: bool = True, show_guest_no_queue: bool = False) -> ReplyKeyboardMarkup:
        """Выбор роли - кнопки снизу вместо inline (как в остальном меню).

        show_guest - "🎲 Хочу быть гостем" ЗАЯВЛЯЕТ желание, не назначает роль
        напрямую (роль остаётся PENDING, участник просто помечается флагом
        is_guest=True). Финально гостем становится только через рандомайзер
        или ручное решение админа - см. is_guest в handlers.py/database.py.

        show_guest_no_queue - "🎖 Гость без очереди" - награда системы
        "+": у человека накопилось 100+ баллов репутации в группе, есть
        свободные гостевые места - роль назначается СРАЗУ, без рандомайзера/
        ручного списка, 100 баллов списываются.

        show_donat/show_ruby - при "Ручном сборе" с одной ролью (например
        только дилеры) кнопка недоступной роли физически не показывается,
        а не просто блокируется при нажатии - человек не должен даже видеть
        роль, которой в этом сборе нет."""
        keyboard = []
        if show_donat:
            keyboard.append([KeyboardButton(text="💰 Донатер")])
        if show_ruby:
            keyboard.append([KeyboardButton(text="💎 Спонсор")])
        if show_guest:
            keyboard.append([KeyboardButton(text="🎲 Хочу быть гостем")])
        if show_guest_no_queue:
            keyboard.append([KeyboardButton(text="🎖 Гость без очереди")])
        keyboard.append([KeyboardButton(text="⬅️ Назад")])
        return ReplyKeyboardMarkup(
            keyboard=keyboard,
            resize_keyboard=True,
            input_field_placeholder="Выберите роль..."
        )

    @staticmethod
    def back_only_keyboard() -> ReplyKeyboardMarkup:
        """Просто кнопка Назад - для шагов ввода суммы/чека"""
        return ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="⬅️ Назад")]],
            resize_keyboard=True
        )

    # ===== ПРОВЕРКА ЧЕКА АДМИНОМ (inline - привязано к конкретной заявке) =====
    @staticmethod
    def receipt_review_keyboard(user_id: int, token: str = "") -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"receipt_approve_{user_id}_{token}")],
                [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"receipt_reject_{user_id}_{token}")],
                [InlineKeyboardButton(text="❓ Вопрос", callback_data=f"receipt_question_{user_id}")]
            ]
        )

    @staticmethod
    def admin_delete_warning() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Согласен, продолжить", callback_data="admin_participants")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]
            ]
        )

    @staticmethod
    def admin_guest_roll_count(free_slots: int, available_count: int) -> InlineKeyboardMarkup:
        """Быстрый выбор количества гостей для рандомайзера, с учётом свободных мест"""
        presets = [n for n in (1, 3, 5, 10) if n <= min(free_slots, available_count)]
        if not presets:
            presets = [min(free_slots, available_count)]
        row = [InlineKeyboardButton(text=f"🎲 {n}", callback_data=f"admin_guest_roll_pick_{n}") for n in presets]
        return InlineKeyboardMarkup(
            inline_keyboard=[
                row,
                [InlineKeyboardButton(text="✏️ Своё число", callback_data="admin_guest_roll_custom")],
                [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_guests")]
            ]
        )

    @staticmethod
    def admin_guest_roll_preview() -> InlineKeyboardMarkup:
        # "🔄 Перебросить" убрана намеренно - возможность перекидывать рандом,
        # пока не выпадет нужный результат, обесценивает саму идею честного
        # случайного выбора. Остаётся подтвердить как есть или отменить целиком.
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подтвердить и уведомить", callback_data="admin_guest_roll_confirm")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_guests")]
            ]
        )

    @staticmethod
    def admin_back() -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔙 Назад в админку SCM", callback_data="admin_main")]
            ]
        )

    @staticmethod
    def admin_participants_list(participants: List, page: int = 0, per_page: int = 15) -> InlineKeyboardMarkup:
        """Список участников с кнопками удаления - с постраничной навигацией,
        чтобы не упираться в потолок Telegram по числу кнопок в одном сообщении."""
        builder = InlineKeyboardBuilder()
        start = page * per_page
        chunk = participants[start:start + per_page]

        for p in chunk:
            is_no_id = -1000000 < p.user_id < 0
            emoji = ("🚫" if is_no_id else "💰" if p.role.value == 'donat'
                     else "💎" if p.role.value == 'ruby' else "🎲")
            name = (p.game_nickname or p.name or str(p.user_id))[:25]
            tag = (p.game_tag or '—')[:15]
            builder.button(
                text=f"❌ {emoji} {name} / {tag}",
                callback_data=f"admin_remove_{p.user_id}"
            )
        builder.adjust(1)

        total_pages = max(1, (len(participants) + per_page - 1) // per_page)
        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"admin_participants_page_{page - 1}"))
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if start + per_page < len(participants):
            nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"admin_participants_page_{page + 1}"))
        if nav_row:
            builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text="🔍 Поиск по ID/тегу", callback_data="admin_participants_search"))
        builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users"))
        return builder.as_markup()

    @staticmethod
    def admin_remove_from_collection_list(chunk: List, page: int, total_pages: int, selected: set) -> InlineKeyboardMarkup:
        """"Удалить с текущего сбора" - список с чекбоксами (мульти-выбор),
        в отличие от admin_participants_list, где каждая кнопка удаляет
        мгновенно по одному тапу. Здесь тап только переключает галочку,
        реальное удаление - отдельным подтверждением после выбора всех
        нужных за один заход."""
        builder = InlineKeyboardBuilder()

        for p in chunk:
            mark = "✅" if p.user_id in selected else "☐"
            emoji = "💰" if p.role.value == 'donat' else "💎" if p.role.value == 'ruby' else "🎲"
            builder.button(
                text=f"{mark} {emoji} {sanitize_text(p.name)}",
                callback_data=f"admin_rfc_toggle_{p.user_id}:{page}"
            )
        builder.adjust(1)

        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"admin_rfc_page_{page - 1}"))
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"admin_rfc_page_{page + 1}"))
        if nav_row:
            builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text=f"🗑 Убрать выбранных ({len(selected)})", callback_data="admin_rfc_confirm"))
        builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users"))
        return builder.as_markup()

    @staticmethod
    def admin_plus_control_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                # "Начислить баллы"/"Удалить баллы" убраны по просьбе - то же
                # самое (начисление/списание Е-баллов) уже есть в самом
                # Кликере, дублировать в боте незачем.
                [KeyboardButton(text="📩 Заявки на обнуление")],
                [KeyboardButton(text="✏️ Редактор лимита для гостя")],
                [KeyboardButton(text="🎯 Лимиты гостем")],
                [KeyboardButton(text="💼 Зарплата админов группы")],
                [KeyboardButton(text="🔙 Назад к панели")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Управление системой +..."
        )

    @staticmethod
    def admin_salary_menu_reply() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="➕ Добавить админа группы")],
                [KeyboardButton(text="➖ Удалить админа группы")],
                [KeyboardButton(text="📋 Список админов")],
                [KeyboardButton(text="💰 Настроить зарплату")],
                [KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
            input_field_placeholder="Зарплата админов группы..."
        )

    @staticmethod
    def admin_plus_pick_users_list(chunk: List, page: int, total_pages: int, selected: set, action: str) -> InlineKeyboardMarkup:
        """Чекбокс-список для выбора получателей - общий для всех трёх
        сценариев (начислить/списать/заявка на обнуление), action в
        callback_data разводит их друг от друга ('grant'/'deduct'/'reset').
        chunk - список ChatMember (не Participant, как в admin_rfc) - тут
        выбираем ЛЮБОГО отслеживаемого в группе, не только текущих участников
        сбора."""
        builder = InlineKeyboardBuilder()
        for m in chunk:
            mark = "✅" if m.user_id in selected else "☐"
            label = f"@{m.username}" if m.username else m.full_name
            builder.button(
                text=f"{mark} {sanitize_text(label)}",
                callback_data=f"plusadm_toggle_{action}_{m.user_id}:{page}"
            )
        builder.adjust(1)

        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"plusadm_page_{action}_{page - 1}"))
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"plusadm_page_{action}_{page + 1}"))
        if nav_row:
            builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text=f"➡️ Далее ({len(selected)})", callback_data=f"plusadm_next_{action}"))
        builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel"))
        return builder.as_markup()

    @staticmethod
    def plus_reset_request_review_keyboard(request_id: int) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Принять", callback_data=f"plusreq_accept_{request_id}")],
            [InlineKeyboardButton(text="❌ Отказать", callback_data=f"plusreq_decline_{request_id}")],
        ])

    @staticmethod
    def plus_reset_pick_list(chunk: List, page: int, total_pages: int) -> InlineKeyboardMarkup:
        """Выбор ОДНОГО человека для заявки на обнуление - тап сразу выбирает
        (не чекбоксы, как у начислить/списать - тут цель одна, подтверждение
        через галочку не нужно). Плюс кнопка ввести ID/тег/username вручную -
        быстрее, если админ уже знает, кого искать, не листая страницы."""
        builder = InlineKeyboardBuilder()
        for m in chunk:
            label = f"@{m.username}" if m.username else m.full_name
            builder.button(text=sanitize_text(label), callback_data=f"plusreset_pick_{m.user_id}")
        builder.adjust(1)

        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"plusreset_page_{page - 1}"))
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"plusreset_page_{page + 1}"))
        if nav_row:
            builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text="✏️ Ввести ID/тег/username вручную", callback_data="plusreset_manual"))
        builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel"))
        return builder.as_markup()

    @staticmethod
    def salary_add_pick_list(chunk: List, page: int, total_pages: int) -> InlineKeyboardMarkup:
        """Выбор ОДНОГО человека для добавления на зарплату - тот же паттерн,
        что и plus_reset_pick_list (тап = выбор, плюс ручной ввод ID/тега)."""
        builder = InlineKeyboardBuilder()
        for m in chunk:
            label = f"@{m.username}" if m.username else m.full_name
            builder.button(text=sanitize_text(label), callback_data=f"salaryadd_pick_{m.user_id}")
        builder.adjust(1)

        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"salaryadd_page_{page - 1}"))
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"salaryadd_page_{page + 1}"))
        if nav_row:
            builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text="✏️ Ввести ID/тег/username вручную", callback_data="salaryadd_manual"))
        builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel"))
        return builder.as_markup()

    @staticmethod
    def salary_remove_pick_list(chunk: List, page: int, total_pages: int) -> InlineKeyboardMarkup:
        """Выбор ОДНОГО зарплатного админа для удаления из списка - только
        те, кто УЖЕ на зарплате (не весь чат), поэтому без ручного ввода
        ID - если человека нет в списке, значит его и не за что удалять."""
        builder = InlineKeyboardBuilder()
        for m, salary in chunk:
            label = f"@{m.username}" if m and m.username else (m.full_name if m else "?")
            builder.button(text=f"{sanitize_text(label)} ({salary})", callback_data=f"salaryrm_pick_{m.user_id}")
        builder.adjust(1)

        nav_row = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"salaryrm_page_{page - 1}"))
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"salaryrm_page_{page + 1}"))
        if nav_row:
            builder.row(*nav_row)

        builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel"))
        return builder.as_markup()

