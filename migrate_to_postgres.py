"""Перенос всех данных со старой базы (SQLite) на новую (PostgreSQL).

ЗАПУСК:
    python3 migrate_to_postgres.py "<SOURCE_URL>" "<TARGET_URL>"

Пример (SOURCE - текущая SQLite-база бота, TARGET - connection string из
кабинета bothost, вкладка "Базы данных PostgreSQL" -> "Scm cliker" ->
скопированная строка postgresql://...):

    python3 migrate_to_postgres.py "sqlite:///data/party.db" \\
        "postgresql://bothost_db_671aaba40b1a:ПАРОЛЬ@node1.pghost.ru:16118/bothost_db_671aaba40b1a"

Что делает:
1. Создаёт на TARGET всю схему (все таблицы) - так же, как это делает
   обычный запуск бота при первом старте (Base.metadata.create_all).
2. Копирует данные КАЖДОЙ таблицы из SOURCE в TARGET, сохраняя исходные
   ID (важно - хотя внешних ключей между таблицами нет, сохранять ID всё
   равно правильнее, чем терять их).
3. После копирования "переводит" счётчики автоинкремента PostgreSQL на
   актуальное значение (иначе следующая обычная вставка в боте попытается
   использовать уже занятый ID и упадёт с ошибкой уникальности).
4. НИЧЕГО не удаляет и не трогает в SOURCE - работает только на чтение
   оттуда.

Безопасно запускать повторно на ПУСТОЙ целевой базе. Если в целевой базе
уже что-то есть - скрипт остановится и не будет ничего перезаписывать
(проверяет это перед стартом), чтобы случайно не задвоить данные.
"""
import sys
from sqlalchemy import create_engine, MetaData, Table, select, text
from sqlalchemy.orm import sessionmaker


def main():
    if len(sys.argv) != 3:
        print("Использование: python3 migrate_to_postgres.py <SOURCE_URL> <TARGET_URL>")
        sys.exit(1)

    source_url, target_url = sys.argv[1], sys.argv[2]

    print(f"Источник (откуда копируем): {source_url.split('@')[-1] if '@' in source_url else source_url}")
    print(f"Назначение (куда копируем): {target_url.split('@')[-1] if '@' in target_url else target_url}")
    print()

    # Импортируем модели ПОСЛЕ того, как установили переменную окружения,
    # чтобы случайно не задеть боевую базу через обычный движок models.py -
    # для миграции нужны СВОИ, отдельные подключения к source и target.
    import os
    os.environ.setdefault('BOT_TOKEN', 'dummy:migration')
    os.environ['DATABASE_URL'] = source_url
    import models
    import clicker_api  # регистрирует таблицы кликера на той же Base.metadata

    source_engine = create_engine(source_url)
    target_engine = create_engine(target_url)

    # Схема на target - создаём все таблицы (если уже есть, create_all их не трогает).
    print("Создаю схему на целевой базе...")
    models.Base.metadata.create_all(target_engine)

    # Проверка безопасности: если в target уже ЕСТЬ данные хоть в одной
    # таблице - останавливаемся, чтобы не задвоить их повторным запуском.
    with target_engine.connect() as check_conn:
        for table in models.Base.metadata.sorted_tables:
            count = check_conn.execute(select(table)).first()
            if count is not None:
                print(f"\n❌ ОСТАНОВЛЕНО: в целевой базе уже есть данные (таблица '{table.name}' не пуста).")
                print("Если это ожидаемо (повторный запуск) - очистите целевую базу вручную и запустите снова.")
                sys.exit(1)

    total_rows = 0
    results = []

    with source_engine.connect() as src_conn, target_engine.connect() as tgt_conn:
        for table in models.Base.metadata.sorted_tables:
            try:
                rows = src_conn.execute(select(table)).mappings().all()
            except Exception as e:
                # Таблицы, которых нет в source (например, добавили позже) - пропускаем.
                results.append((table.name, 0, f"пропущено (нет в источнике: {e})"))
                continue

            if not rows:
                results.append((table.name, 0, "пусто"))
                continue

            tgt_conn.execute(table.insert(), [dict(r) for r in rows])
            tgt_conn.commit()
            total_rows += len(rows)
            results.append((table.name, len(rows), "OK"))
            print(f"  ✅ {table.name}: {len(rows)} строк")

        # Переводим счётчики автоинкремента PostgreSQL на актуальное
        # значение - без этого следующая ОБЫЧНАЯ вставка через бота
        # попытается взять ID=1 (или что там осталось в неиспользованной
        # последовательности) и упадёт с ошибкой уникальности, потому что
        # мы только что явно вставили строки с ID вплоть до реального максимума.
        if target_engine.dialect.name == 'postgresql':
            print("\nПеревожу счётчики автоинкремента PostgreSQL на актуальные значения...")
            for table in models.Base.metadata.sorted_tables:
                if 'id' not in table.columns:
                    continue
                try:
                    tgt_conn.execute(text(
                        f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {table.name}), 1), "
                        f"(SELECT MAX(id) FROM {table.name}) IS NOT NULL)"
                    ))
                except Exception as e:
                    print(f"  ⚠️ Не удалось перевести счётчик для {table.name}: {e}")
            tgt_conn.commit()

    print(f"\n{'='*50}")
    print(f"ГОТОВО. Всего перенесено строк: {total_rows}")
    print(f"{'='*50}")
    for name, count, status in results:
        if status not in ("пусто",):
            print(f"  {name}: {count} ({status})")


if __name__ == '__main__':
    main()
