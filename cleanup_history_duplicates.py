#!/usr/bin/env python3
"""
cleanup_history_duplicates.py - РАЗОВЫЙ скрипт очистки "Истории участия".

ЗАЧЕМ ЭТОТ СКРИПТ
------------------
До недавнего фикса запись в participation_history (экран "📋 История участия")
писалась на КАЖДОЕ подтверждение чека - в том числе на докупки. Из-за этого
за один и тот же реальный сбор у человека в истории плодилось несколько строк
подряд с разным (растущим) числом билетов/рубинов вместо одной строки с
итоговым количеством.

Текущий код это уже не делает (история пишется один раз - при "🎯 Завершить
сбор", с итоговым количеством) - но старые дублирующиеся строки, созданные ДО
фикса, остались висеть в базе. Этот скрипт схлопывает их в базе один раз,
вручную запускается на сервере, автоматически НЕ вызывается ботом.

ЧТО ДЕЛАЕТ
----------
Группирует все строки participation_history по (user_id, role, календарный
день created_at). Внутри каждой группы, где строк больше одной - оставляет
ОДНУ (с максимальным количеством билетов/рубинов в группе - это и есть
итоговое значение, т.к. старые строки уже были "нарастающими снимками", а не
отдельными покупками), остальные удаляет. event_name/event_date берутся из
самой свежей строки в группе (created_at - самый поздний).

Строки, у которых в группе только ОДНА запись, не трогает вообще.

Если у пользователя в один день были ДЕЙСТВИТЕЛЬНО два разных полноценных
сбора с одной и той же ролью (например реально играл дважды за день) - они
тоже схлопнутся в одну запись с максимальным количеством билетов/рубинов
(меньший результат "потеряется" из отображаемой истории, хотя физически
билеты/рубины у человека никак не меняются - это только про экран истории).
Если для вас это важно - скажите ДО запуска, логика группировки по дню
(а не по конкретному событию) может быть сужена.

КАК ЗАПУСКАТЬ
-------------
1. Положите этот файл В КОРЕНЬ проекта на сервере (туда же, где bot.py,
   database.py, models.py) - скрипту нужны эти модули рядом.
2. Сначала БЕЗ флагов - это только ПОКАЖЕТ, что будет сделано, ничего не
   тронет в базе:

       python3 cleanup_history_duplicates.py

3. Если результат устраивает - запустите с флагом --apply, чтобы реально
   применить изменения:

       python3 cleanup_history_duplicates.py --apply

Скрипт ничего не удаляет из основной таблицы участников (participants) -
трогает ТОЛЬКО таблицу participation_history (экран "История участия").
Билеты/рубины/роли текущих участников никак не затрагиваются.
"""

import argparse
import sys
from collections import defaultdict
from datetime import datetime

from models import SessionLocal, ParticipationHistory


def main():
    parser = argparse.ArgumentParser(description="Схлопывает дублирующиеся строки в 'Истории участия' (один день = одна запись).")
    parser.add_argument('--apply', action='store_true', help="Реально применить изменения (без флага - только показывает, что будет сделано).")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        rows = db.query(ParticipationHistory).order_by(ParticipationHistory.created_at).all()
        print(f"Всего строк в participation_history: {len(rows)}")

        groups = defaultdict(list)
        for r in rows:
            day_key = r.created_at.strftime('%Y-%m-%d') if r.created_at else 'unknown'
            groups[(r.user_id, r.role, day_key)].append(r)

        dup_groups = {k: v for k, v in groups.items() if len(v) > 1}

        if not dup_groups:
            print("✅ Дублей не найдено - база уже чистая, менять нечего.")
            return

        print(f"\nНайдено групп с дублями: {len(dup_groups)}")
        print("━" * 60)

        total_to_delete = 0
        plan = []  # (keep_row, delete_rows, merged_tickets, merged_ruby)

        for (user_id, role, day_key), group_rows in sorted(dup_groups.items(), key=lambda kv: kv[0][2]):
            # Самая свежая строка группы - у неё берём event_name/event_date для итоговой записи
            newest = max(group_rows, key=lambda r: r.created_at or datetime.min)
            max_tickets = max((r.tickets or 0) for r in group_rows)
            max_ruby = max((r.ruby_amount or 0) for r in group_rows)
            to_delete = [r for r in group_rows if r.id != newest.id]

            print(
                f"\n👤 user_id={user_id} | роль={role.value} | день={day_key} | строк: {len(group_rows)}"
            )
            for r in sorted(group_rows, key=lambda r: r.created_at or datetime.min):
                mark = "оставить (обновим числа)" if r.id == newest.id else "удалить"
                print(
                    f"   • id={r.id} создано={r.created_at} "
                    f"билетов={r.tickets} рубинов={r.ruby_amount} -> {mark}"
                )
            print(f"   ➜ итог: билетов={max_tickets}, рубинов={max_ruby} (в записи id={newest.id})")

            total_to_delete += len(to_delete)
            plan.append((newest, to_delete, max_tickets, max_ruby))

        print("\n" + "━" * 60)
        print(f"ИТОГО: строк будет удалено {total_to_delete}, останется по одной записи на группу ({len(dup_groups)} записей будут обновлены итоговыми числами).")

        if not args.apply:
            print("\nℹ️  Это был предпросмотр (dry-run) - в базе ничего не менялось.")
            print("Если результат устраивает, запустите: python3 cleanup_history_duplicates.py --apply")
            return

        print("\n⏳ Применяю изменения...")
        for newest, to_delete, max_tickets, max_ruby in plan:
            newest.tickets = max_tickets
            newest.ruby_amount = max_ruby
            for r in to_delete:
                db.delete(r)
        db.commit()
        print(f"✅ Готово! Удалено строк: {total_to_delete}. Обновлено итоговых записей: {len(dup_groups)}.")

    finally:
        db.close()


if __name__ == "__main__":
    main()
