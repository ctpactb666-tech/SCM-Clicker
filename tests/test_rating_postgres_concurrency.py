"""Real PostgreSQL rating races; only a disposable CI schema is ever touched."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from database import Database
from models import ParticipantRole, UserRatingStats


@unittest.skipUnless(os.getenv("SCM_RATING_TEST_DATABASE_URL"), "Separate PostgreSQL rating test service is not configured")
class RatingPostgresConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = "scm_rating_" + uuid4().hex[:12]
        cls.root = create_engine(os.environ["SCM_RATING_TEST_DATABASE_URL"])
        with cls.root.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{cls.schema}"'))
        cls.engine = cls.root.execution_options(schema_translate_map={None: cls.schema})
        UserRatingStats.__table__.create(cls.engine)
        cls.sessions = sessionmaker(bind=cls.engine)

    @classmethod
    def tearDownClass(cls):
        with cls.root.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{cls.schema}" CASCADE'))
        cls.root.dispose()

    def credit(self, uid, roles):
        barrier = Barrier(len(roles))
        def attempt(role):
            with self.sessions() as session:
                db = Database.__new__(Database)
                db.db = session
                # Existing cached stats must be refreshed after the SQL increment.
                loaded = session.query(UserRatingStats).filter_by(user_id=uid).first()
                before = loaded.times_guest if loaded else None
                barrier.wait(timeout=20)
                db._stage_completed_rating_credit(uid, "Guest", None, role, tickets=2, ruby_amount=5)
                if loaded is not None and role == ParticipantRole.GUEST:
                    self.assertGreater(loaded.times_guest, before)
                session.commit()
        with ThreadPoolExecutor(max_workers=len(roles)) as executor:
            list(executor.map(attempt, roles))

    def test_parallel_first_scores_create_one_row_and_keep_every_guest_credit(self):
        uid = 990001
        self.credit(uid, [ParticipantRole.GUEST] * 8)
        with self.sessions() as session:
            rows = session.query(UserRatingStats).filter_by(user_id=uid).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].times_guest, 8)

    def test_parallel_roles_do_not_overwrite_other_roles_or_existing_scores(self):
        uid = 990002
        with self.sessions() as session:
            session.add(UserRatingStats(user_id=uid, name="Guest", times_guest=7))
            session.commit()
        self.credit(uid, [ParticipantRole.GUEST, ParticipantRole.DONAT, ParticipantRole.RUBY,
                          ParticipantRole.GUEST, ParticipantRole.DONAT, ParticipantRole.RUBY,
                          ParticipantRole.GUEST, ParticipantRole.DONAT])
        with self.sessions() as session:
            row = session.query(UserRatingStats).filter_by(user_id=uid).one()
            self.assertEqual((row.times_guest, row.times_donat, row.times_ruby), (10, 3, 2))
            self.assertEqual((row.tickets_total, row.ruby_total), (6, 10))


if __name__ == "__main__":
    unittest.main()
