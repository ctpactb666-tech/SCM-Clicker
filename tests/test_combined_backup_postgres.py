"""PostgreSQL repeatable-read backup and isolated restore integration tests.

Runs only in CI when COMBINED_BACKUP_TEST_DATABASE_URL is configured.
Never connects to the user's production PostgreSQL instance.
"""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile

from sqlalchemy import BigInteger, Column, Integer, MetaData, String, Table, create_engine, event, insert, select, text
from sqlalchemy.engine import make_url

from combined_backup import create_combined_backup, restore_combined_backup_to_empty, validate_combined_backup


@unittest.skipUnless(os.getenv("COMBINED_BACKUP_TEST_DATABASE_URL"),
                     "Separate PostgreSQL test service is not configured")
class CombinedBackupPostgreSQLIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base_url = make_url(os.environ["COMBINED_BACKUP_TEST_DATABASE_URL"])
        cls.source_url = base_url.set(database="scm_bundle_source")
        cls.target_url = base_url.set(database="scm_bundle_target")
        cls.admin_engine = create_engine(base_url)
        with cls.admin_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("CREATE DATABASE scm_bundle_source"))
            conn.execute(text("CREATE DATABASE scm_bundle_target"))
        cls.source = create_engine(cls.source_url)
        cls.target = create_engine(cls.target_url)
        cls.metadata = MetaData()
        cls.slots = Table(
            "collection_slots", cls.metadata,
            Column("id", Integer, primary_key=True),
            Column("slot_number", Integer, nullable=False),
        )
        cls.settings = Table(
            "settings", cls.metadata,
            Column("id", Integer, primary_key=True),
            Column("key", String, nullable=False),
            Column("value", String, nullable=False),
        )
        cls.bank_contracts = Table("scm_bank_contracts",cls.metadata,
            Column("id",Integer, primary_key=True),
            Column("user_id",BigInteger),
            Column("kind",String),
            Column("status",String),
            Column("principal",BigInteger),
            Column("interest",BigInteger),
            Column("terms",String))
        cls.bank_access = Table("scm_bank_client_access",cls.metadata,
            Column("id",Integer, primary_key=True),
            Column("requester_id",BigInteger),
            Column("customer_id",BigInteger),
            Column("status",String),
            Column("scope",String))
        cls.bank_audit = Table("scm_bank_audit",cls.metadata,
            Column("id",Integer, primary_key=True),
            Column("actor_id",BigInteger),
            Column("target_id",BigInteger),
            Column("action",String),
            Column("details",String))
        cls.bank_ledger = Table("scm_bank_ledger",cls.metadata,
            Column("id",Integer, primary_key=True),
            Column("source",String),
            Column("user_id",BigInteger),
            Column("cents",BigInteger))
        cls.bank_totals = Table("scm_bank_totals",cls.metadata,
            Column("id",Integer, primary_key=True),
            Column("cents",BigInteger))
        cls.bank_receipts = Table("scm_bank_purchase_details",cls.metadata,
            Column("plus_point_id",Integer, primary_key=True),
            Column("user_id",BigInteger),
            Column("item",String))
        cls.bank_tax_receipts = Table("scm_bank_salary_taxes",cls.metadata,
            Column("id",Integer,primary_key=True),
            Column("chat_id",BigInteger),
            Column("user_id",BigInteger),
            Column("gross",BigInteger),
            Column("tax",BigInteger),
            Column("net",BigInteger),
            Column("tax_bps",Integer),
            Column("salary_plus_id",Integer))
        cls.bank_salaries = Table("salaried_admins",cls.metadata,
            Column("id",Integer, primary_key=True),
            Column("user_id",BigInteger),
            Column("monthly_salary",BigInteger))
        cls.bank_credit_reviews = Table("scm_bank_credit_reviews",cls.metadata,
            Column("user_id",BigInteger,primary_key=True),
            Column("score",Integer),
            Column("penalty_at_review",Integer),
            Column("actor_id",BigInteger),
            Column("reason",String))
        cls.bank_credit_penalties = Table("scm_bank_credit_delinquency",cls.metadata,
            Column("loan_id",Integer,primary_key=True),
            Column("user_id",BigInteger),
            Column("days_late",Integer),
            Column("penalty",Integer))
        cls.bank_recommendations = Table("scm_bank_loan_recommendations",cls.metadata,
            Column("loan_id",Integer,primary_key=True),
            Column("employee_id",BigInteger),
            Column("recommendation",String),
            Column("explanation",String))
        cls.metadata.create_all(cls.source)
        cls.metadata.create_all(cls.target)
        with cls.source.begin() as conn:
            conn.execute(insert(cls.slots), [
                {"slot_number": 1}, {"slot_number": 2}
            ])
            conn.execute(insert(cls.settings), [
                {"key":"party_time","value":"14:00"},
                {"key":"scm_bank_public_enabled","value":"0"},
                {"key":"scm_bank_manager_ids","value":"22"},
                {"key":"scm_bank_salary_tax_bps","value":"1300"},
                {"key":"scm_bank_terms_v1","value":json.dumps({"deposits_enabled":True,
                 "deposit_products":[{"id":"vip","name":"VIP-вклад","days":60,"bps":750,"minimum":100,"maximum":100000}],
                 "games":{"slots":{"jackpot":{"bps":100,"minimum":0}}}})}
            ])
            conn.execute(insert(cls.bank_contracts),[
                {"id":11,"user_id":3,"kind":"loan","status":"active","principal":30000,"interest":3000,"terms":'{"bps":1000}'},
                {"id":12,"user_id":3,"kind":"deposit","status":"active","principal":10000,"interest":750,"terms":'{"bps":750}'}
            ])
            conn.execute(insert(cls.bank_access),[{"id":7,"requester_id":22,"customer_id":3,"status":"approved","scope":"view"}])
            conn.execute(insert(cls.bank_audit),[{"id":15,"actor_id":1,"target_id":3,"action":"access_approve","details":'{"after":{"access_id":7}}'}])
            conn.execute(insert(cls.bank_ledger),[{"id":9,"source":"clicker_upgrade","user_id":3,"cents":1000000}])
            conn.execute(insert(cls.bank_totals),[{"id":1,"cents":65000000}])
            conn.execute(insert(cls.bank_receipts),[{"plus_point_id":101,"user_id":3,"item":"Кликер · Сила клика · уровень 2"}])
            conn.execute(insert(cls.bank_salaries),[{"id":1,"user_id":22,"monthly_salary":25000}])
            conn.execute(insert(cls.bank_tax_receipts),[{
                "id":3,"chat_id":-1001234,"user_id":22,
                "gross":25000,"tax":3250,"net":21750,"tax_bps":1300,
                "salary_plus_id":891
            }])
            conn.execute(insert(cls.bank_credit_reviews),[
                {"user_id":3,"score":100,"penalty_at_review":5,"actor_id":1,
                 "reason":"Суперадмин сохранил 100 процентов"}
            ])
            conn.execute(insert(cls.bank_credit_penalties),[
                {"loan_id":9,"user_id":3,"days_late":4,"penalty":5}
            ])
            conn.execute(insert(cls.bank_recommendations),[
                {"loan_id":11,"employee_id":22,"recommendation":"approve",
                 "explanation":"Игрок уже погашал кредиты вовремя"}
            ])

    @classmethod
    def tearDownClass(cls):
        for engine in (cls.source, cls.target, cls.admin_engine):
            engine.dispose()

    def test_repeatable_read_and_restore_into_separate_postgresql_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clicker_db = root / "clicker_source.sqlite3"
            with sqlite3.connect(clicker_db) as conn:
                conn.execute("CREATE TABLE balances (user_id INTEGER PRIMARY KEY, e INTEGER)")
                conn.execute("INSERT INTO balances VALUES (13, 100)")
            archive_path = root / "both.zip"
            triggered = []

            def concurrent_writer(conn, cursor, statement, parameters, context, many):
                if triggered or 'FROM settings' not in statement:
                    return
                triggered.append(True)
                # Another transaction writes while the source read-only,
                # REPEATABLE READ snapshot is already established.
                with create_engine(self.source_url).begin() as writer:
                    writer.execute(
                        text("UPDATE settings SET value=:new_value WHERE key=:key"),
                        {"new_value": "21:00", "key": "party_time"},
                    )

            event.listen(self.source, "before_cursor_execute", concurrent_writer)
            try:
                manifest = create_combined_backup(
                    self.source, f"sqlite:///{clicker_db}", archive_path
                )
            finally:
                event.remove(self.source, "before_cursor_execute", concurrent_writer)
            self.assertEqual("postgresql", manifest["bot"]["dialect"])
            self.assertTrue({"scm_bank_contracts","scm_bank_client_access","scm_bank_audit",
                "scm_bank_ledger","scm_bank_totals","scm_bank_purchase_details",
                "scm_bank_credit_delinquency","scm_bank_loan_recommendations",
                "scm_bank_credit_reviews","scm_bank_salary_taxes","salaried_admins"} <=
                {item["name"] for item in manifest["bot"]["tables"]})
            self.assertEqual(manifest, validate_combined_backup(archive_path))
            self.assertTrue(triggered, "The concurrent-writer hook never ran")
            with zipfile.ZipFile(archive_path) as z:
                settings_member = next(t["member"] for t in manifest["bot"]["tables"]
                                       if t["name"] == "settings")
                exported_settings = [json.loads(line) for line in z.read(settings_member).splitlines()]
                self.assertEqual("14:00", exported_settings[0]["value"])
            with self.source.connect() as conn:
                self.assertEqual("21:00", conn.execute(select(self.settings.c.value).where(self.settings.c.key=="party_time")).scalar())

            clicker_restored = root / "clicker_restored.sqlite3"
            restore_combined_backup_to_empty(self.target, archive_path, clicker_restored)
            with self.target.begin() as conn:
                self.assertEqual({1, 2}, {
                    row[0] for row in conn.execute(select(self.slots.c.slot_number))
                })
                self.assertEqual("14:00", conn.execute(
                    select(self.settings.c.value).where(self.settings.c.key=="party_time")).scalar())
                self.assertEqual("0", conn.execute(select(self.settings.c.value).where(
                    self.settings.c.key=="scm_bank_public_enabled")).scalar())
                configured=json.loads(conn.execute(select(self.settings.c.value).where(
                    self.settings.c.key=="scm_bank_terms_v1")).scalar())
                self.assertEqual(750, configured["deposit_products"][0]["bps"])
                self.assertEqual("22", conn.execute(select(self.settings.c.value).where(
                    self.settings.c.key=="scm_bank_manager_ids")).scalar())
                self.assertEqual({("loan",30000,3000),("deposit",10000,750)},{
                    (row["kind"],row["principal"],row["interest"]) for row in
                    conn.execute(select(self.bank_contracts)).mappings()})
                self.assertEqual("approved", conn.execute(select(self.bank_access.c.status)).scalar())
                self.assertEqual("access_approve", conn.execute(select(self.bank_audit.c.action)).scalar())
                self.assertEqual(65000000, conn.execute(select(self.bank_totals.c.cents)).scalar())
                self.assertEqual(1000000, conn.execute(select(self.bank_ledger.c.cents)).scalar())
                self.assertEqual(25000, conn.execute(select(self.bank_salaries.c.monthly_salary)).scalar())
                self.assertEqual("1300",conn.execute(select(self.settings.c.value).where(
                    self.settings.c.key=="scm_bank_salary_tax_bps")).scalar())
                self.assertEqual((25000,3250,21750,1300),conn.execute(select(
                    self.bank_tax_receipts.c.gross,self.bank_tax_receipts.c.tax,
                    self.bank_tax_receipts.c.net,self.bank_tax_receipts.c.tax_bps)).one())
                self.assertEqual(5, conn.execute(select(self.bank_credit_penalties.c.penalty)).scalar())
                self.assertEqual(100, conn.execute(select(self.bank_credit_reviews.c.score)).scalar())
                self.assertEqual(5, conn.execute(select(self.bank_credit_reviews.c.penalty_at_review)).scalar())
                self.assertEqual("approve",conn.execute(select(self.bank_recommendations.c.recommendation)).scalar())
                self.assertIn("уровень 2", conn.execute(select(self.bank_receipts.c.item)).scalar())
                # The source IDs were restored explicitly. Next insert must
                # use the following PostgreSQL sequence value, not collide.
                new_id = conn.execute(
                    insert(self.slots).values(slot_number=3).returning(self.slots.c.id)
                ).scalar_one()
                self.assertGreater(new_id, 2)
            with sqlite3.connect(clicker_restored) as conn:
                self.assertEqual(100, conn.execute("SELECT e FROM balances WHERE user_id=13").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
