from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import receipt_discipline as discipline
from models import Base, PlusPoint, SalariedAdmin, Settings


def test_warnings_are_unique_and_third_revokes_role_and_balance(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'warnings.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(discipline, "SessionLocal", sessions)
    monkeypatch.setattr(discipline.config, "ADMIN_IDS", [10001])
    with sessions.begin() as session:
        session.add_all([
            Settings(key="dynamic_admin_ids", value="10002,10003"),
            PlusPoint(chat_id=-100, giver_id=10001, receiver_id=10002, amount=23),
            PlusPoint(chat_id=-200, giver_id=10001, receiver_id=10002, amount=10),
            PlusPoint(chat_id=-100, giver_id=10001, receiver_id=10003, amount=7),
            SalariedAdmin(chat_id=-100, user_id=10002),
        ])
        ids = [discipline.record_approval(session, 10002, 10004, "Сбор №1")
               for _ in range(3)]

    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = list(pool.map(lambda _: discipline.apply_warning(ids[0], 10001), range(2)))
    assert sum(decision.new for decision in decisions) == 1
    assert all(decision.level == 1 for decision in decisions)
    assert discipline.apply_warning(ids[1], 10001).level == 2
    third = discipline.apply_warning(ids[2], 10001)
    assert (third.level, third.points) == (3, 33)
    assert not discipline.apply_warning(ids[2], 10001).new
    with sessions() as session:
        assert session.query(Settings.value).filter_by(key="dynamic_admin_ids").scalar() == "10003"
        assert session.query(SalariedAdmin).count() == 0
        assert sum(row.amount for row in session.query(PlusPoint).filter_by(receiver_id=10002)) == 0
        assert sum(row.amount for row in session.query(PlusPoint).filter_by(receiver_id=10003)) == 7
    engine.dispose()
