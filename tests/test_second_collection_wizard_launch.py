"""Atomic two-slot wizard publication database regression tests."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base


SETTINGS = {
    "start_time": "21:00",
    "announcement_text": "Second collection",
    "ticket_price": 50,
    "ruby_price": 10,
    "max_donat": 5,
    "max_ruby": 3,
    "max_guest": 2,
    "auto_open_enabled": False,
}


class WizardLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-wizard-")
        self.engine = create_engine("sqlite:///" + os.path.join(self.temp.name, "db.sqlite3"))
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.db() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11,
                                         settings_json=json.dumps({"seed": "first"}))
            db.configure_collection_slot(2, status="draft", chat_id=-100222, topic_id=22,
                                         settings_json=json.dumps({"seed": "second"}))
            db.set_setting("party_time", "14:00")
            db.set_setting("collection_open", "1")
            db.set_setting("price_per_ticket", "999")

    def db(self):
        d = Database.__new__(Database)
        d.db = self.Session()
        return d

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def test_slot_two_launch_preserves_first_slot_and_global_settings(self):
        with self.db() as db:
            result = db.launch_collection_two_from_wizard(
                mode="manual", settings=dict(SETTINGS), announcement_message_id=321
            )
            self.assertEqual(result.status, "open")
            self.assertEqual(result.mode, "manual")
            self.assertEqual(result.announcement_message_id, 321)
            self.assertEqual(json.loads(result.settings_json)["start_time"], "21:00")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(json.loads(db.get_collection_slot(1).settings_json), {"seed": "first"})
            self.assertEqual(db.get_setting("party_time"), "14:00")
            self.assertEqual(db.get_setting("collection_open"), "1")
            self.assertEqual(db.get_setting("price_per_ticket"), "999")

    def test_double_publish_rejected_and_original_announcement_preserved(self):
        with self.db() as db:
            db.launch_collection_two_from_wizard(
                mode="auto", settings=dict(SETTINGS), announcement_message_id=301
            )
        with self.db() as db:
            with self.assertRaisesRegex(ValueError, "подготовке"):
                db.launch_collection_two_from_wizard(
                    mode="auto", settings=dict(SETTINGS), announcement_message_id=302
                )
        with self.db() as db:
            self.assertEqual(db.get_collection_slot(2).announcement_message_id, 301)
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_invalid_settings_do_not_mutate_any_collection(self):
        invalid = [
            dict(SETTINGS, ruby_price=0),
            dict(SETTINGS, max_guest=1001),
            dict(SETTINGS, start_time="28:00"),
            dict(SETTINGS, announcement_text=""),
        ]
        for values in invalid:
            with self.subTest(values=values), self.db() as db:
                with self.assertRaises(ValueError):
                    db.launch_collection_two_from_wizard(
                        mode="test", settings=values, announcement_message_id=22
                    )
                self.assertEqual(db.get_collection_slot(2).status, "draft")
                self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_missing_topic_blocks_launch(self):
        with self.db() as db:
            slot = db.get_collection_slot(2)
            slot.topic_id = None
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "привяжите топик"):
                db.launch_collection_two_from_wizard(
                    mode="test", settings=dict(SETTINGS), announcement_message_id=22
                )
            self.assertEqual(db.get_collection_slot(1).status, "open")
    def test_test_round_signups_are_free_then_receipts_required_after_conversion(self):
        from models import Backup
        with self.db() as db:
            db.launch_collection_two_from_wizard(
                mode="test", settings=dict(SETTINGS), announcement_message_id=501
            )
            participant = db.register_collection_two(900001, "donat", 1)
            self.assertEqual(participant.receipt_status, "not_required")
            self.assertIsNotNone(participant.approved_at)
            with self.assertRaisesRegex(ValueError, "тестового"):
                db.submit_collection_receipt(2, 900001, "test-file")
            recipients = db.convert_collection_two_test_to_real()
            self.assertEqual(recipients, [900001])
            self.assertGreaterEqual(db.db.query(Backup).count(), 1)
            self.assertEqual(db.get_collection_slot(2).mode, "auto")
            self.assertFalse(json.loads(db.get_collection_slot(2).settings_json)["test_mode"])
            row = db.get_collection_entry(2, 900001)
            self.assertEqual(row.receipt_status, "not_submitted")
            self.assertIsNone(row.approved_at)
            db.submit_collection_receipt(2, 900001, "real-payment-file")
            db.review_collection_receipt(2, 900001, True)
            self.assertEqual(db.get_collection_entry(2, 900001).receipt_status, "approved")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_setting("party_time"), "14:00")

    def test_sponsor_can_prove_rubies_without_monetary_charge(self):
        with self.db() as db:
            settings = dict(SETTINGS, sponsor_payment_required=False)
            db.launch_collection_two_from_wizard(
                mode="manual", settings=settings, announcement_message_id=505
            )
            entry = db.register_collection_two(900002, "ruby", 3)
            self.assertEqual(entry.total_price, 0)
            db.submit_collection_receipt(2, 900002, "ruby-proof-image")
            db.review_collection_receipt(2, 900002, True)
            self.assertEqual(db.get_collection_entry(2, 900002).receipt_status, "approved")
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_legacy_sponsor_cash_flag_cannot_charge_for_diamonds(self):
        """Even an old restored wizard flag must not convert diamonds to rubles."""
        with self.db() as db:
            settings = dict(SETTINGS, sponsor_payment_required=True)
            db.launch_collection_two_from_wizard(
                mode="manual", settings=settings, announcement_message_id=507
            )
            sponsor = db.register_collection_two(900004, "ruby", 4)
            self.assertEqual(sponsor.ruby_amount, 4)
            self.assertEqual(sponsor.total_price, 0)
            db.submit_collection_receipt(2, 900004, "diamond-confirmation")
            db.review_collection_receipt(2, 900004, True)
            approved = db.get_collection_entry(2, 900004)
            self.assertEqual(approved.receipt_status, "approved")
            self.assertEqual(approved.total_price, 0)
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_slot_two_auto_randomizer_runs_once_only_after_verified_roles_fill(self):
        settings = dict(
            SETTINGS,
            max_donat=1, max_ruby=1, max_guest=1,
            auto_randomizer_enabled=True, randomizer_triggered=False,
            sponsor_payment_required=False,
        )
        with self.db() as db:
            db.launch_collection_two_from_wizard(
                mode="auto", settings=settings, announcement_message_id=601
            )
            db.set_setting("randomizer_triggered", "legacy-first-value")
            db.register_collection_two(920001, "donat", 1)
            db.register_collection_two(920002, "ruby", 1)
            db.register_collection_two(920003, "guest")
            db.register_collection_two(920004, "guest")
        with self.db() as db:
            self.assertEqual(db.maybe_draw_collection_two_guests(), [])
        with self.db() as db:
            db.submit_collection_receipt(2, 920001, "dealer-receipt")
            db.review_collection_receipt(2, 920001, True)
            self.assertEqual(db.maybe_draw_collection_two_guests(), [])
        with self.db() as db:
            db.submit_collection_receipt(2, 920002, "sponsor-proof")
            db.review_collection_receipt(2, 920002, True)
        with self.db() as db:
            winners = db.maybe_draw_collection_two_guests()
            self.assertEqual(len(winners), 1)
            self.assertIn(winners[0][0], (920003, 920004))
            self.assertEqual(db.get_collection_summary(2)["guests"], 1)
            self.assertEqual(db.maybe_draw_collection_two_guests(), [])
            self.assertEqual(db.get_setting("randomizer_triggered"), "legacy-first-value")
            self.assertEqual(db.get_collection_slot(1).status, "open")


    def test_two_open_slots_keep_second_receipts_and_first_settings_isolated(self):
        """Interleaved signups and receipt review must not touch slot one."""
        with self.db() as db:
            db.launch_collection_two_from_wizard(
                mode="manual", settings=dict(SETTINGS),
                announcement_message_id=701,
            )
            db.register_collection_two(930001, "donat", 1)
            db.register_collection_two(930002, "ruby", 1)
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_setting("party_time"), "14:00")
        with self.db() as db:
            db.submit_collection_receipt(2, 930001, "dealer-proof")
            db.review_collection_receipt(2, 930001, True)
            self.assertEqual(
                db.get_collection_entry(2, 930001).receipt_status, "approved"
            )
            self.assertEqual(
                db.get_collection_entry(2, 930002).receipt_status,
                "not_submitted",
            )
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(
                json.loads(db.get_collection_slot(1).settings_json),
                {"seed": "first"},
            )
            self.assertEqual(db.get_setting("collection_open"), "1")
            self.assertEqual(db.get_setting("price_per_ticket"), "999")


    def test_backup_failure_rolls_back_second_collection_opening(self):
        """A backup write error must not leave an open collection."""
        with self.db() as db:
            with patch.object(Database, "create_collection_two_backup",
                              side_effect=RuntimeError("snapshot unavailable")):
                with self.assertRaisesRegex(RuntimeError, "snapshot unavailable"):
                    db.launch_collection_two_from_wizard(
                        mode="manual", settings=dict(SETTINGS),
                        announcement_message_id=899,
                    )
        with self.db() as db:
            slot = db.get_collection_slot(2)
            self.assertEqual(slot.status, "draft")
            self.assertEqual(json.loads(slot.settings_json), {"seed": "second"})
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_wizard_launch_creates_restorable_start_snapshot(self):
        """All wizard modes save the opened round and its isolated settings."""
        from models import Backup
        for mode in ("auto", "manual", "test"):
            with self.subTest(mode=mode):
                with self.db() as db:
                    db.configure_collection_slot(2, status="draft")
                    before = db.db.query(Backup).count()
                    db.launch_collection_two_from_wizard(
                        mode=mode, settings=dict(SETTINGS),
                        announcement_message_id=800,
                    )
                    self.assertEqual(db.db.query(Backup).count(), before + 1)
                    latest = db.db.query(Backup).order_by(Backup.id.desc()).first()
                    snapshot = json.loads(latest.data_json)
                    self.assertEqual(snapshot["slot_number"], 2)
                    self.assertEqual(snapshot["slot"]["status"], "open")
                    self.assertEqual(snapshot["slot"]["mode"], mode)
                    self.assertEqual(
                        json.loads(snapshot["slot"]["settings_json"])["start_time"],
                        SETTINGS["start_time"],
                    )


if __name__ == "__main__":
    unittest.main()
