"""SCM primary game identity must agree with the nickname topic, not leak to profile #2.

All tests use an isolated temporary SQLite database, NEVER Bothost production data.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, CollectionEntry, ParticipantRole


USER_ID = 848484
SECOND_ID = -USER_ID
OTHER_ID = 950005


class NicknameIdentityConsistencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-identity-")
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "identity.db"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = patch("database.SessionLocal", sessionmaker(bind=engine))
        sessions.start()
        self.addCleanup(sessions.stop)
        Database._settings_cache.clear()
        with Database() as db:
            db.add_participant({
                "user_id": USER_ID, "name": "Диана", "username": "diana",
                "game_nickname": "Диана", "game_tag": "163812",
                "role": ParticipantRole.PENDING,
            })
            db.create_second_profile(USER_ID, "Диана", "diana",
                                     "Вторая Диана", "SECOND-12")
            db.configure_collection_slot(2, status="open")
            slot = db.get_collection_slot(2)
            db.db.add_all([
                CollectionEntry(
                    collection_id=slot.id, user_id=USER_ID,
                    display_name="Диана", game_nickname="Диана",
                    game_tag="163812", role="ruby", ruby_amount=42,
                    receipt_status="approved",
                ),
                CollectionEntry(
                    collection_id=slot.id, user_id=SECOND_ID,
                    display_name="Вторая Диана", game_nickname="Вторая Диана",
                    game_tag="SECOND-12", role="donat", tickets=2,
                    receipt_status="approved",
                ),
            ])
            db.db.commit()

    def _entry(self, db, uid):
        return db.get_collection_entry(2, uid)

    def test_topic_registration_updates_only_primary_profile_and_live_roster(self):
        with Database() as db:
            db.save_nickname_tag(USER_ID, "Диана", "Диана новая",
                                 "163812-new", message_id=990)
            primary = db.get_participant(USER_ID)
            secondary = db.get_second_profile(USER_ID)
            self.assertEqual((primary.game_nickname, primary.game_tag),
                             ("Диана новая", "163812-new"))
            self.assertEqual((secondary.game_nickname, secondary.game_tag),
                             ("Вторая Диана", "SECOND-12"))
            self.assertEqual((self._entry(db, USER_ID).game_tag,
                              self._entry(db, SECOND_ID).game_tag),
                             ("163812-new", "SECOND-12"))
            self.assertEqual(self._entry(db, USER_ID).ruby_amount, 42)
            self.assertEqual(self._entry(db, SECOND_ID).tickets, 2)
            self.assertEqual(db.get_nickname_tag(USER_ID).message_id, 990)
            self.assertEqual([p.user_id for p in db.search_bot_users("163812-new")],
                             [USER_ID])

    def test_explicit_primary_admin_update_reaches_registry_but_role_change_does_not(self):
        with Database() as db:
            db.save_nickname_tag(USER_ID, "Диана", "Диана", "163812", message_id=90)
            db.update_participant(USER_ID, {"game_tag": "163812-edited"})
            self.assertEqual(db.get_nickname_tag(USER_ID).game_tag, "163812-edited")
            self.assertEqual(self._entry(db, USER_ID).game_tag, "163812-edited")
            db.update_participant(USER_ID, {"role": ParticipantRole.GUEST})
            self.assertEqual(db.get_nickname_tag(USER_ID).game_tag, "163812-edited")
            db.update_participant(SECOND_ID, {"game_tag": "second-only"})
            self.assertEqual(db.get_nickname_tag(USER_ID).game_tag, "163812-edited")
            self.assertEqual(db.get_participant(USER_ID).game_tag, "163812-edited")
            self.assertEqual(db.get_second_profile(USER_ID).game_tag, "second-only")

    def test_legacy_suffix_in_topic_registry_is_repaired_idempotently(self):
        with Database() as db:
            db.save_nickname_tag(USER_ID, "Диана", "Диана", "163812")
            # Simulate historical drift, not a new command.
            db.get_nickname_tag(USER_ID).game_tag = "163812_дубль"
            db.db.commit()
            self.assertEqual(db.reconcile_legacy_duplicate_tags(), (1, 0))
            self.assertEqual(db.get_nickname_tag(USER_ID).game_tag, "163812_дубль")
            self.assertEqual(db.reconcile_legacy_duplicate_tags(dry_run=False), (1, 0))
            self.assertEqual(db.get_nickname_tag(USER_ID).game_tag, "163812")
            self.assertEqual(db.get_participant(USER_ID).game_tag, "163812")
            self.assertEqual(db.reconcile_legacy_duplicate_tags(dry_run=False), (0, 0))

    def test_legacy_suffix_in_primary_is_repaired_without_changing_second(self):
        with Database() as db:
            db.save_nickname_tag(USER_ID, "Диана", "Диана", "163812")
            db.get_participant(USER_ID).game_tag = "163812_дубль"
            db.db.commit()
            self.assertEqual(db.reconcile_legacy_duplicate_tags(dry_run=False), (1, 0))
            self.assertEqual(db.get_participant(USER_ID).game_tag, "163812")
            self.assertEqual(db.get_second_profile(USER_ID).game_tag, "SECOND-12")
            self.assertEqual(self._entry(db, USER_ID).game_tag, "163812")

    def test_ambiguous_suffix_or_other_owner_must_never_be_rewritten(self):
        with Database() as db:
            db.save_nickname_tag(USER_ID, "Диана", "Диана", "163812")
            db.get_nickname_tag(USER_ID).game_tag = "163812_дубль"
            db.add_participant({
                "user_id": OTHER_ID, "name": "Other player",
                "game_nickname": "Other player", "game_tag": "163812",
                "role": ParticipantRole.PENDING,
            })
            self.assertEqual(db.reconcile_legacy_duplicate_tags(dry_run=False), (0, 1))
            self.assertEqual(db.get_nickname_tag(USER_ID).game_tag, "163812_дубль")
            db.get_participant(OTHER_ID).game_tag = "OTHER"
            db.get_nickname_tag(USER_ID).game_tag = "SOMETHING_ELSE_дубль"
            db.db.commit()
            self.assertEqual(db.reconcile_legacy_duplicate_tags(dry_run=False), (0, 1))
            self.assertEqual(db.get_participant(USER_ID).game_tag, "163812")

    def test_literal_tag_lookup_does_not_treat_underscore_or_percent_as_wildcards(self):
        with Database() as db:
            db.add_participant({
                "user_id": OTHER_ID, "name": "Another Player",
                "game_nickname": "Other", "game_tag": "163812Aдубль",
                "role": ParticipantRole.PENDING,
            })
            # The wildcard spelling previously matched the other player
            # despite the sought tag not existing in the database.
            self.assertIsNone(db.get_participant_by_tag("163812_дубль"))
            self.assertIsNone(db.get_participant_by_tag("163812%"))
            self.assertEqual(db.search_bot_users("163812_дубль"), [])
            self.assertEqual(db.search_bot_users("163812%"), [])
            db.update_participant(OTHER_ID, {"game_tag": "163812_дубль"})
            self.assertEqual(db.get_participant_by_tag("163812_дубль").user_id, OTHER_ID)
            self.assertEqual([p.user_id for p in db.search_bot_users("163812_дубль")], [OTHER_ID])
            self.assertEqual(db.get_participant_by_tag("163812").user_id, USER_ID)

    def test_second_profile_suffix_is_never_treated_as_primary_duplicate(self):
        with Database() as db:
            db.save_nickname_tag(USER_ID, "Диана", "Диана", "163812")
            db.update_participant(SECOND_ID, {"game_tag": "163812_дубль"})
            self.assertEqual(db.reconcile_legacy_duplicate_tags(dry_run=False), (0, 0))
            self.assertEqual(db.get_second_profile(USER_ID).game_tag, "163812_дубль")
            self.assertEqual(db.get_participant(USER_ID).game_tag, "163812")


if __name__ == "__main__":
    unittest.main()
