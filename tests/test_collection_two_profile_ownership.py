"""Active game-profile isolation and safe correction of collection-2 ownership.

All tests use a disposable SQLite schema; never access the production database.
"""
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Database
from models import Base, CollectionEntry, CollectionEntryArchive, CollectionTopup, ParticipantRole


OWNER_ID = 9876543210


class SecondProfileRoundTwoOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.db() as db:
            db.configure_collection_slot(
                2, status="open", mode="manual",
                chat_id=-100222, topic_id=22,
                settings_json=(
                    '{"ticket_price":110,"ruby_price":20,'
                    '"max_donat":14,"max_ruby":6,"max_guest":0,'
                    '"max_tickets":70,"min_ruby":1,"min_tickets":1}'
                ),
            )
            db.add_participant({
                "user_id": OWNER_ID, "name": "Owner",
                "game_nickname": "Main Nick", "game_tag": "main123",
                "role": ParticipantRole.PENDING,
            })
            db.create_second_profile(
                OWNER_ID, "Owner", "", "Secondary Nick", "second456",
            )

    def tearDown(self):
        self.engine.dispose()

    def db(self):
        instance = Database.__new__(Database)
        instance.db = self.Session()
        return instance

    def seed_approved_main(self):
        with self.db() as db:
            slot = db.get_collection_slot(2)
            record = CollectionEntry(
                collection_id=slot.id, user_id=OWNER_ID,
                display_name="Owner", game_nickname="Main Nick",
                game_tag="main123", role="ruby", tickets=0,
                ruby_amount=400, total_price=0,
                receipt_file_id="original-confirmed-screenshot",
                receipt_status="approved",
                approved_at=datetime(2026, 10, 27, 8, 0, 0),
            )
            db.db.add(record)
            db.db.commit()
            return record.id

    def test_both_game_profiles_can_register_independently_to_same_second_round(self):
        with self.db() as db:
            main = db.register_collection_two(OWNER_ID, "ruby", 400)
            other = db.register_collection_two(-OWNER_ID, "ruby", 200)
            self.assertNotEqual(main.id, other.id)
            self.assertEqual(main.user_id, OWNER_ID)
            self.assertEqual(other.user_id, -OWNER_ID)
            self.assertEqual(other.game_nickname, "Secondary Nick")
            self.assertEqual(other.game_tag, "second456")
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 0)
            self.assertFalse(db._valid_collection_profile_id(-999))

    def test_transfer_keeps_approval_receipt_amount_and_topup(self):
        original_id = self.seed_approved_main()
        with self.db() as db:
            slot = db.get_collection_slot(2)
            db.db.add(CollectionTopup(
                collection_id=slot.id, user_id=OWNER_ID, role="ruby",
                quantity=100, unit_price=0, total_price=0,
                request_key="already-reviewed-topup", status="approved",
            ))
            db.db.commit()
            before = db.get_collection_entry(2, OWNER_ID)
            previous_approval = before.approved_at
            result = db.transfer_approved_collection_two_to_second_profile(
                OWNER_ID, expected_entry_id=original_id,
            )
            self.assertEqual(result["entry_id"], original_id)
            self.assertEqual(result["diamonds"], 400)
            self.assertEqual(result["moved_topups"], 1)
            self.assertIsNone(db.get_collection_entry(2, OWNER_ID))
            updated = db.get_collection_entry(2, -OWNER_ID)
            self.assertEqual(updated.id, original_id)
            self.assertEqual(updated.game_nickname, "Secondary Nick")
            self.assertEqual(updated.game_tag, "second456")
            self.assertEqual(updated.receipt_file_id, "original-confirmed-screenshot")
            self.assertEqual(updated.receipt_status, "approved")
            self.assertEqual(updated.ruby_amount, 400)
            self.assertEqual(updated.approved_at, previous_approval)
            self.assertEqual(
                db.get_collection_two_topups(user_id=-OWNER_ID)[0].quantity, 100
            )
            self.assertEqual(len(db.get_collection_entries(2)), 1)
            audit = db.db.query(CollectionEntryArchive).filter_by(
                collection_id=updated.collection_id,
                outcome="corrected_to_second_profile",
            ).all()
            self.assertEqual(len(audit), 1)
            self.assertEqual(audit[0].user_id, OWNER_ID)
            self.assertEqual(audit[0].ruby_amount, 400)
            with self.assertRaisesRegex(ValueError, "изменена"):
                db.transfer_approved_collection_two_to_second_profile(
                    OWNER_ID, expected_entry_id=original_id,
                )

    def test_pending_receipt_cannot_be_transferred(self):
        original_id = self.seed_approved_main()
        with self.db() as db:
            db.get_collection_entry(2, OWNER_ID).receipt_status = "pending"
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "Перенос допускается только"):
                db.transfer_approved_collection_two_to_second_profile(
                    OWNER_ID, expected_entry_id=original_id,
                )
            self.assertIsNotNone(db.get_collection_entry(2, OWNER_ID))
            self.assertIsNone(db.get_collection_entry(2, -OWNER_ID))

    def test_existing_second_profile_entry_blocks_transfer(self):
        original_id = self.seed_approved_main()
        with self.db() as db:
            db.register_collection_two(-OWNER_ID, "ruby", 200)
            with self.assertRaisesRegex(ValueError, "объединять"):
                db.transfer_approved_collection_two_to_second_profile(
                    OWNER_ID, expected_entry_id=original_id,
                )
            self.assertEqual(db.get_collection_entry(2, OWNER_ID).ruby_amount, 400)
            self.assertEqual(db.get_collection_entry(2, -OWNER_ID).ruby_amount, 200)

    def test_unfinished_topup_blocks_transfer_without_partial_changes(self):
        original_id = self.seed_approved_main()
        with self.db() as db:
            slot = db.get_collection_slot(2)
            db.db.add(CollectionTopup(
                collection_id=slot.id, user_id=OWNER_ID, role="ruby",
                quantity=200, unit_price=0, total_price=0,
                request_key="awaiting-proof", status="awaiting_receipt",
            ))
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "незавершённые докупки"):
                db.transfer_approved_collection_two_to_second_profile(
                    OWNER_ID, expected_entry_id=original_id,
                )
            self.assertIsNotNone(db.get_collection_entry(2, OWNER_ID))
            self.assertIsNone(db.get_collection_entry(2, -OWNER_ID))

    def test_cannot_delete_second_profile_after_transfer(self):
        original_id = self.seed_approved_main()
        with self.db() as db:
            db.transfer_approved_collection_two_to_second_profile(
                OWNER_ID, expected_entry_id=original_id,
            )
            with self.assertRaisesRegex(ValueError, "Второй профиль участвует"):
                db.delete_second_profile(OWNER_ID)
            self.assertIsNotNone(db.get_second_profile(OWNER_ID))
            self.assertIsNotNone(db.get_collection_entry(2, -OWNER_ID))


if __name__ == "__main__":
    unittest.main()
