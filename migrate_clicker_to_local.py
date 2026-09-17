"""Перенос ДАННЫХ КЛИКЕРА (только clicker_* таблиц) со старой общей базы
(PostgreSQL, где сейчас реально лежат энергия/уровень/подарки игроков) на
НОВУЮ отдельную локальную базу кликера - после перехода на архитектуру
"кликер на своей базе, бот на PostgreSQL".

ЗАПУСК (на сервере, там же, где сейчас лежит старая база):
    python3 migrate_clicker_to_local.py "<СТАРЫЙ_POSTGRES_URL>" "<НОВЫЙ_CLICKER_DATABASE_URL>"

Пример:
    python3 migrate_clicker_to_local.py \\
        "postgresql://bothost_db_671aaba40b1a:ПАРОЛЬ@node1.pghost.ru:16118/bothost_db_671aaba40b1a" \\
        "sqlite:///data/clicker.db"

Что делает:
1. Импортирует clicker_api.py с НОВЫМ CLICKER_DATABASE_URL - это само по
   себе создаёт схему на новой базе И заполняет каталог подарков/апгрейдов/
   заданий/настроек значениями ПО УМОЛЧАНИЮ (обычное поведение при первом
   запуске кликера).
2. Проверяет: если в НОВОЙ базе уже есть реальные игроки (ClickerAccount) -
   останавливается, чтобы не задвоить перенос при повторном запуске.
3. Полностью очищает clicker_* таблицы в НОВОЙ базе (убирает те самые
   значения по умолчанию из шага 1) - дальше все данные придут из старой
   базы, включая то, что админ там настраивал вручную (цены подарков,
   уровни апгрейдов и т.п.), а не заново из кода.
4. Копирует данные КАЖДОЙ clicker_* таблицы из старой базы в новую,
   сохраняя исходные ID (SQLite сам продолжит нумерацию после них - в
   отличие от PostgreSQL, отдельно переводить счётчики не нужно).
5. НИЧЕГО не удаляет и не трогает в старой базе - работает на чтение
   оттуда, и не трогает там таблицы САМОГО БОТА (Participant, Settings,
   PlusPoint и т.п.) - только clicker_*.
"""
import sys
import os


def main():
    if len(sys.argv) != 3:
        print("Использование: python3 migrate_clicker_to_local.py <СТАРЫЙ_POSTGRES_URL> <НОВЫЙ_CLICKER_DATABASE_URL>")
        sys.exit(1)

    old_url, new_url = sys.argv[1], sys.argv[2]
    print(f"Источник (старая база, где сейчас лежат данные кликера): {old_url.split('@')[-1] if '@' in old_url else old_url}")
    print(f"Назначение (новая отдельная база кликера): {new_url}")
    print()

    os.environ.setdefault('BOT_TOKEN', 'dummy:migration')
    os.environ.setdefault('DATABASE_URL', old_url)
    os.environ['CLICKER_DATABASE_URL'] = new_url

    from sqlalchemy import create_engine, select, inspect as sa_inspect
    import clicker_api  # регистрирует таблицы кликера и создаёт схему + сидит дефолты на НОВОЙ базе

    old_engine = create_engine(old_url)
    old_inspector = sa_inspect(old_engine)

    with clicker_api.engine.connect() as check_conn:
        existing = check_conn.execute(select(clicker_api.ClickerAccount)).first()
        if existing is not None:
            print("❌ ОСТАНОВЛЕНО: в новой базе кликера уже есть реальные аккаунты игроков.")
            print("Похоже, перенос уже выполнялся. Если это ожидаемо (повторный запуск) - ")
            print("вручную очистите файл новой базы и запустите заново.")
            sys.exit(1)

    print("Очищаю значения по умолчанию (каталог подарков/апгрейдов/заданий/настроек),")
    print("созданные при первом импорте clicker_api.py - дальше все данные придут из старой базы.")
    with clicker_api.engine.begin() as clean_conn:
        for table in reversed(clicker_api.Base.metadata.sorted_tables):
            clean_conn.execute(table.delete())

    total = 0
    results = []
    with old_engine.connect() as src_conn, clicker_api.engine.connect() as tgt_conn:
        for table in clicker_api.Base.metadata.sorted_tables:
            if not old_inspector.has_table(table.name):
                results.append((table.name, 0, "пропущено (таблицы нет в источнике - новая, ещё не появилась в старой базе)"))
                continue
            # БАГ, который это чинит: старая база могла быть создана более
            # ранней версией кода - без каких-то новых колонок, добавленных
            # уже после того, как источник в последний раз обновлялся
            # (например auto_earned_today - появилась в этой же сессии
            # работы). Раньше select(table) брал ВСЕ колонки из ТЕКУЩЕЙ
            # модели и падал на "column ... does not exist", если в реальной
            # старой базе такой колонки ещё нет. Теперь берём ПЕРЕСЕЧЕНИЕ -
            # только те колонки, что реально существуют в источнике; поля,
            # которых там нет, останутся с значением по умолчанию (это же
            # применится при первом обращении к записи через account()).
            existing_cols = {c['name'] for c in old_inspector.get_columns(table.name)}
            select_cols = [c for c in table.columns if c.name in existing_cols]
            missing_cols = [c.name for c in table.columns if c.name not in existing_cols]
            try:
                rows = src_conn.execute(select(*select_cols)).mappings().all()
            except Exception as e:
                # PostgreSQL "отравляет" всю транзакцию после ошибки - без
                # rollback ВСЕ последующие таблицы падали бы с
                # "current transaction is aborted", даже будучи сами по себе
                # корректными. Проверено на реальном прогоне.
                src_conn.rollback()
                results.append((table.name, 0, f"пропущено (ошибка чтения: {e})"))
                continue
            if not rows:
                results.append((table.name, 0, "пусто"))
                continue
            tgt_conn.execute(table.insert(), [dict(r) for r in rows])
            tgt_conn.commit()
            total += len(rows)
            note = "OK" if not missing_cols else f"OK (в старой базе не было полей: {', '.join(missing_cols)} - остались по умолчанию)"
            results.append((table.name, len(rows), note))
            print(f"  ✅ {table.name}: {len(rows)} строк" + (f" ({note})" if missing_cols else ""))

    print(f"\n{'='*50}")
    print(f"ГОТОВО. Всего перенесено строк: {total}")
    print(f"{'='*50}")
    for name, count, status in results:
        if status != "пусто":
            print(f"  {name}: {count} ({status})")


if __name__ == '__main__':
    main()
