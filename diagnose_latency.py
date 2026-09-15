"""Диагностика задержек - запускать ПРЯМО на сервере бота (там же, где
запущен сам бот), через веб-терминал bothost.

ЗАПУСК:
    python3 diagnose_latency.py "postgresql://bothost_db_671aaba40b1a:ПАРОЛЬ@node1.pghost.ru:16118/bothost_db_671aaba40b1a"

Показывает:
1. Сколько времени уходит на простое TCP-подключение к серверу базы.
2. Сколько времени уходит на самый простой запрос (SELECT 1).
3. Сколько времени уходит на настоящий вызов payload() (то же самое, что
   происходит при обычном тапе/открытии профиля) - и сколько отдельных
   SQL-запросов он делает внутри.

Не трогает и не меняет никакие данные - только читает.
"""
import sys
import time


def main():
    if len(sys.argv) != 2:
        print("Использование: python3 diagnose_latency.py <DATABASE_URL>")
        sys.exit(1)

    db_url = sys.argv[1]

    print("=== 1. Время TCP-подключения к серверу базы ===")
    import socket
    from urllib.parse import urlparse
    parsed = urlparse(db_url)
    t0 = time.monotonic()
    try:
        port = parsed.port or 5432
        s = socket.create_connection((parsed.hostname, port), timeout=10)
        s.close()
        print(f"Подключение установлено за {(time.monotonic()-t0)*1000:.1f} мс")
    except Exception as e:
        print(f"❌ Не удалось подключиться: {e}")
        sys.exit(1)

    print("\n=== 2. Время одного простого SQL-запроса (SELECT 1) ===")
    from sqlalchemy import create_engine, text
    engine = create_engine(db_url)
    with engine.connect() as conn:
        # Первый запрос - включает установку соединения СREDENTIALS, SSL-handshake и т.п.
        t0 = time.monotonic()
        conn.execute(text("SELECT 1"))
        print(f"Первый запрос (с установкой соединения): {(time.monotonic()-t0)*1000:.1f} мс")

        # Повторные запросы на ТОМ ЖЕ соединении - чистое время одного round-trip.
        times = []
        for _ in range(10):
            t0 = time.monotonic()
            conn.execute(text("SELECT 1"))
            times.append((time.monotonic()-t0)*1000)
        print(f"10 повторных запросов на том же соединении: среднее {sum(times)/len(times):.1f} мс, "
              f"мин {min(times):.1f} мс, макс {max(times):.1f} мс")
        print("(это и есть цена ОДНОГО обращения к базе по сети - именно на неё умножается")
        print(" количество запросов внутри каждого действия в кликере)")

    print("\n=== 3. Настоящий вызов payload() (то, что происходит при каждом тапе) ===")
    import os
    os.environ.setdefault('BOT_TOKEN', 'dummy:diag')
    os.environ['DATABASE_URL'] = db_url

    import sqlalchemy
    from sqlalchemy import event
    query_count = [0]
    @event.listens_for(sqlalchemy.engine.Engine, "before_cursor_execute")
    def _count(*a, **kw):
        query_count[0] += 1

    import models, clicker_api
    from clicker_api import payload, SessionLocal

    db = SessionLocal()
    # Берём ЛЮБОГО реального существующего пользователя из базы для честного теста.
    from models import Participant
    p = db.query(Participant).first()
    if not p:
        print("❌ В базе нет ни одного участника - не на ком проверить.")
        sys.exit(1)

    query_count[0] = 0
    t0 = time.monotonic()
    payload(db, p.user_id)
    elapsed = time.monotonic() - t0
    print(f"payload() для user_id={p.user_id}: {elapsed*1000:.1f} мс, SQL-запросов внутри: {query_count[0]}")
    db.close()

    print("\n=== ИТОГ ===")
    print(f"Если 'среднее время одного запроса' из пункта 2 умножить на количество")
    print(f"запросов из пункта 3 - это и есть основная причина задержки на каждый тап.")


if __name__ == '__main__':
    main()
