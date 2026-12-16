"""Verify background claims yield without weakening exclusive locking."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine
from party_android_push import locked


@pytest.mark.skipif(os.getenv("SCM_MIGRATION_PG_TEST") != "1", reason="Disposable PostgreSQL CI only")
def test_background_push_yields_to_active_chat_readers():
    engine = create_engine("postgresql+psycopg2://scm_test:scm_test_only@localhost:5432/scm_validation")
    def attempt():
        with locked(engine, background=True) as conn:
            return conn is not None
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            with locked(engine, read_only=True):
                futures = [pool.submit(attempt) for _ in range(20)]
                assert all(not f.result(timeout=5) for f in futures)
            assert pool.submit(attempt).result(timeout=5)
            with locked(engine):
                assert not pool.submit(attempt).result(timeout=5)
            assert pool.submit(attempt).result(timeout=5)
    finally:
        engine.dispose()
