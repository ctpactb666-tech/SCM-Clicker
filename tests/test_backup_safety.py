from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, Backup


def test_no_automatic_removal_by_default(monkeypatch):
    monkeypatch.delenv('SCM_AUTO_DELETE_BACKUPS', raising=False)
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    db = Database.__new__(Database)
    db.db = session
    try:
        session.add(Backup(label='old', data_json='[]', created_at=datetime(2020, 1, 1)))
        session.commit()
        assert db.cleanup_old_backups(days=3) == 0
        assert session.query(Backup).count() == 1
        session.add(Backup(label='wrong format', data_json='{"format":"scm_collection_2_v1"}'))
        session.commit()
        backup = session.query(Backup).filter_by(label='wrong format').one()
        with pytest.raises(ValueError):
            db.restore_backup(backup.id)
    finally:
        session.close()
        engine.dispose()
