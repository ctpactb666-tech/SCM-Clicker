"""Real PostgreSQL locking, exclusively in a disposable CI schema."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
import database
import security_cases as security
from models import BotUserBlock, SecurityCase, Settings


@unittest.skipUnless(os.getenv('SCM_RATING_TEST_DATABASE_URL'), 'Separate PostgreSQL test service is not configured')
class SecurityPostgresConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema='scm_security_'+uuid4().hex[:12]
        cls.root=create_engine(os.environ['SCM_RATING_TEST_DATABASE_URL'])
        with cls.root.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine=cls.root.execution_options(schema_translate_map={None:cls.schema})
        for table in (BotUserBlock.__table__,SecurityCase.__table__,Settings.__table__):
            table.create(cls.engine)
        cls.sessions=sessionmaker(bind=cls.engine)

    @classmethod
    def tearDownClass(cls):
        with cls.root.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.root.dispose()

    def test_parallel_probes_keep_single_quarantine_and_block(self):
        uid=990076543
        with patch.object(database,'SessionLocal',self.sessions),patch.object(security,'is_admin',return_value=False):
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(security.record_admin_probe,[uid]*8))
        with self.sessions() as db:
            case=db.get(SecurityCase,uid)
            self.assertEqual((case.attempts,case.status),(5,'quarantined'))
            self.assertEqual(db.query(BotUserBlock).filter_by(user_id=uid).count(),1)

    def test_concurrent_bootstrap_does_not_reapply_released_owner_block(self):
        uid=1640409336
        with patch.object(database,'SessionLocal',self.sessions):
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda _:security.seed_owner_block(),range(6)))
            with self.sessions() as db:
                self.assertEqual(db.query(BotUserBlock).filter_by(user_id=uid).count(),1)
            with patch.object(security,'is_super_admin',side_effect=lambda actor:actor==806156388):
                security.review_case(uid,806156388,False)
            security.seed_owner_block()
        with self.sessions() as db:
            self.assertEqual(db.query(BotUserBlock).filter_by(user_id=uid).count(),0)
            self.assertEqual(db.get(SecurityCase,uid).status,'released')
