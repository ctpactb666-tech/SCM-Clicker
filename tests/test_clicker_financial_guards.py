"""Isolated SCM Clicker financial authorization and concurrent BOT E spend tests.

Tests use a temporary SQLite database, never production connections.
"""
import asyncio
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

import clicker_api as api
from models import PlusPoint, ClickerPurchaseReceipt, BankTotals, BankLedger, BankPurchaseDetail, BotUserBlock, Settings
from party_android_recovery_barrier import BARRIERS, freeze_writes, release_writes, WriteBarrierError


class ClickerFinancialGuardsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-clicker-finance-")
        self.addCleanup(self.temp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(self.temp.name, "ledger.sqlite3"),
            connect_args={"timeout": 20, "check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        # PlusPoint now atomically mirrors to the SCM Bank ledger.
        BankTotals.create(self.engine)
        BankLedger.create(self.engine)
        PlusPoint.__table__.create(self.engine)
        ClickerPurchaseReceipt.__table__.create(self.engine)
        BankPurchaseDetail.__table__.create(self.engine)
        BotUserBlock.__table__.create(self.engine)
        Settings.__table__.create(self.engine)
        BARRIERS.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as session:
            session.add(PlusPoint(chat_id=100, giver_id=444, receiver_id=444,
                                  amount=10, reason="opening_test_balance"))
            session.commit()

    def test_freeze_blocks_balance_debit_and_adjustment_without_losing_e(self):
        mid = 'a' * 32
        with self.engine.begin() as conn:
            freeze_writes(conn, mid, 444, 555)
        with patch.object(api, '_bot_db', side_effect=self.sessions), patch.object(api, 'core_chat_id', return_value=100):
            for operation in (lambda: api.debit_core_balance_atomic(444, 3, 'test'),
                              lambda: api.set_core_balance_atomic(444, 3, 10),
                              lambda: api.core_delta(None, 444, 3)):
                with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                    operation()
            with self.sessions() as session:
                self.assertEqual(session.query(func.sum(PlusPoint.amount)).filter_by(receiver_id=444).scalar(), 10)
            with self.engine.begin() as conn:
                release_writes(conn, mid, 444, 555)
            self.assertTrue(api.debit_core_balance_atomic(444, 3, 'test'))
            with self.sessions() as session:
                self.assertEqual(session.query(func.sum(PlusPoint.amount)).filter_by(receiver_id=444).scalar(), 7)

    def local_clicker_sessions(self):
        clicker_engine = create_engine(
            "sqlite:///" + os.path.join(self.temp.name, "clicker.sqlite3"),
            connect_args={"timeout":20,"check_same_thread":False},
        )
        self.addCleanup(clicker_engine.dispose)
        for table in (
            api.ClickerAccount.__table__, api.ClickerUpgrade.__table__,
            api.ClickerSetting.__table__, api.ClickerUpgradeCatalog.__table__,
            api.ClickerUpgradeLevel.__table__,
            api.ClickerPurchaseApplied.__table__, api.ClickerTourParticipant.__table__,
            api.ClickerSecurityLog.__table__,
        ):
            table.create(clicker_engine)
        sessions = sessionmaker(bind=clicker_engine)
        with sessions() as db:
            db.add(api.ClickerAccount(user_id=444,click_power=1,level=1,
                                       e_balance=10,max_energy=1000,energy=1000,
                                       auto_per_sec=0))
            db.add(api.ClickerAccount(user_id=555,click_power=1,level=1,
                                       e_balance=10,max_energy=1000,energy=1000,
                                       auto_per_sec=0))
            db.commit()
        return sessions

    def test_fractional_click_upgrade_receipt_and_replay_give_exact_half_e(self):
        local=self.local_clicker_sessions()
        with local() as db:
            db.add(api.ClickerSetting(key='tap_reward',value='0.5'))
            db.add(api.ClickerUpgradeCatalog(
                kind='click',title='Сила клика',base_price=8,
                value=1,value_decimal='0.5',active=True))
            db.commit()
        api._clicker_settings_cache['fetched_at']=0.0
        api._clicker_settings_cache['data']={}
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                price,effect=api.resolve_upgrade_level(
                    db,db.query(api.ClickerUpgradeCatalog).filter_by(kind='click').one(),0)
                self.assertEqual((price,effect),(8,0.5))
                receipt=api._reserve_bot_purchase(
                    db,444,'fractional_click_purchase_01',
                    'upgrade','click',price,-50,1)
                self.assertEqual(receipt.value,-50)
                self.assertTrue(api._apply_bot_purchase(db,444,receipt))
                self.assertFalse(api._apply_bot_purchase(db,444,receipt))
                player=db.query(api.ClickerAccount).filter_by(user_id=444).one()
                self.assertEqual(player.click_power,1.5)
                self.assertEqual(api.effective_tap_reward(db,player),1.0)
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),1)
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                                 .filter_by(chat_id=100,receiver_id=444).scalar(),2)

    def test_bot_debit_survives_local_failure_and_replays_once(self):
        """BOT debits E and records the entitlement together, even if Clicker crashes."""
        local=self.local_clicker_sessions()
        key='clicker_upgrade_test_001'
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                purchased=api._reserve_bot_purchase(
                    db,444,key,'upgrade','click',8,2,1)
            self.assertEqual(purchased.price_e,8)
            with self.sessions() as bot:
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                                 .filter_by(chat_id=100,receiver_id=444).scalar(),2)
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),1)
            # Simulate a Clicker error AFTER the BOT database committed.
            with local() as db:
                with patch.object(api,'log_action',side_effect=RuntimeError('simulated disk failure')):
                    with self.assertRaisesRegex(RuntimeError,'simulated'):
                        api._apply_bot_purchase(db,444,purchased)
            with local() as db:
                self.assertEqual(db.query(api.ClickerPurchaseApplied).count(),0)
                self.assertEqual(db.query(api.ClickerUpgrade).count(),0)
                self.assertEqual(db.query(api.ClickerAccount).filter_by(
                    user_id=444).first().click_power,1)
            # Next login replays the BOT receipt. Two retries are harmless.
            with local() as db:
                self.assertEqual(api.reconcile_bot_purchases(db,444),1)
                self.assertEqual(api.reconcile_bot_purchases(db,444),0)
            with local() as db:
                self.assertEqual(db.query(api.ClickerPurchaseApplied).count(),1)
                self.assertEqual(db.query(api.ClickerUpgrade)
                                 .filter_by(user_id=444,kind='click').first().level,1)
                self.assertEqual(db.query(api.ClickerAccount)
                                 .filter_by(user_id=444).first().click_power,3)
                self.assertFalse(api._apply_bot_purchase(db,444,purchased))
            with self.sessions() as bot:
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                                 .filter_by(chat_id=100,receiver_id=444).scalar(),2)

    def test_same_purchase_key_cannot_double_charge_even_when_retried(self):
        local=self.local_clicker_sessions()
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                first=api._reserve_bot_purchase(
                    db,444,'same_upgrade_key_123','upgrade','click',8,2,1)
                repeated=api._reserve_bot_purchase(
                    db,444,'same_upgrade_key_123','upgrade','click',80,999,2)
                self.assertEqual(first.id,repeated.id)
                self.assertTrue(api._apply_bot_purchase(db,444,first))
                self.assertFalse(api._apply_bot_purchase(db,444,repeated))
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),1)
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                                 .filter_by(receiver_id=444,chat_id=100).scalar(),2)

    def test_distinct_keys_cannot_buy_the_same_level_twice(self):
        local=self.local_clicker_sessions()
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                first=api._reserve_bot_purchase(
                    db,444,'first_upgrade_request_001','upgrade','auto',7,1,1)
                # A second worker computed the same target before the first
                # local projection finished. It must not debit another 7 E.
                other=api._reserve_bot_purchase(
                    db,444,'second_upgrade_request_01','upgrade','auto',7,1,1)
                self.assertEqual(other,'stale_level')
                self.assertTrue(api._apply_bot_purchase(db,444,first))
                with self.assertRaisesRegex(ValueError, 'только один раз'):
                    api._reserve_bot_purchase(
                        db,444,'third_upgrade_request_001','upgrade','auto',2,1,2)
                self.assertEqual(db.query(api.ClickerUpgrade).filter_by(
                    user_id=444,kind='auto').first().level,1)
                self.assertEqual(api.auto_tap_rate(db, db.query(
                    api.ClickerAccount).filter_by(user_id=444).one()),1)
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),1)
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                    .filter_by(receiver_id=444,chat_id=100).scalar(),3)

    def test_local_reward_claims_are_serialized_under_double_submit(self):
        """At most one task reward can be accepted for a user/period."""
        from concurrent.futures import ThreadPoolExecutor
        from sqlalchemy.exc import IntegrityError
        local=self.local_clicker_sessions()
        # The fresh schema includes the uniqueness rule for claim records.
        api.ClickerTaskClaim.__table__.create(local.kw['bind'])
        barrier=threading.Barrier(2)

        def claim(_):
            with local() as db:
                barrier.wait(timeout=10)
                api.lock_clicker_reward_claim(db,444)
                existing=db.query(api.ClickerTaskClaim).filter_by(
                    task_id=23,user_id=444,period_key='2026-10-26').first()
                if existing:
                    db.rollback()
                    return False
                db.add(api.ClickerTaskClaim(
                    task_id=23,user_id=444,period_key='2026-10-26'))
                try:
                    db.commit()
                    return True
                except IntegrityError:
                    db.rollback()
                    return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(claim,range(2)))
        self.assertEqual(results.count(True),1)
        self.assertEqual(results.count(False),1)
        with local() as db:
            self.assertEqual(db.query(api.ClickerTaskClaim).count(),1)

    def test_admin_reset_allows_rebuy_without_reusing_old_receipts(self):
        local=self.local_clicker_sessions()
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                first=api._reserve_bot_purchase(
                    db,444,'before_reset_upgrade_001','upgrade','click',8,2,1)
                self.assertTrue(api._apply_bot_purchase(db,444,first))
                self.assertEqual(db.query(api.ClickerUpgrade)
                                 .filter_by(user_id=444,kind='click').first().level,1)
                # A duplicate level before reset cannot debit.
                self.assertEqual(api._reserve_bot_purchase(
                    db,444,'duplicate_before_reset_001','upgrade','click',1,2,1),
                    'stale_level')
                # Admin reset removes acquired levels while keeping the
                # ledger and purchase receipts as a permanent audit trail.
                db.query(api.ClickerUpgrade).filter_by(user_id=444).delete()
                account=db.query(api.ClickerAccount).filter_by(user_id=444).first()
                account.click_power=1
                db.commit()
                again=api._reserve_bot_purchase(
                    db,444,'after_reset_upgrade_0001','upgrade','click',2,2,1)
                self.assertIsInstance(again,ClickerPurchaseReceipt)
                self.assertNotEqual(first.request_key,again.request_key)
                self.assertTrue(api._apply_bot_purchase(db,444,again))
                self.assertEqual(db.query(api.ClickerUpgrade)
                                 .filter_by(user_id=444,kind='click').first().level,1)
                self.assertEqual(db.query(api.ClickerAccount)
                                 .filter_by(user_id=444).first().click_power,3)
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),2)
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                                 .filter_by(receiver_id=444,chat_id=100).scalar(),0)

    def test_manual_sanction_revokes_unapplied_receipt_and_allows_new_purchase(self):
        from datetime import timezone
        local=self.local_clicker_sessions()
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                old=api._reserve_bot_purchase(
                    db,444,'unapplied_before_ban_001','upgrade','click',8,2,1)
                with self.sessions() as bot:
                    stamp=old.created_at.replace(tzinfo=timezone.utc).timestamp()+0.000001
                    bot.add(Settings(key='manual_sanction_at:444',value=str(stamp)))
                    bot.commit()
                self.assertEqual(api.reconcile_bot_purchases(db,444),0)
                self.assertFalse(api._apply_bot_purchase(db,444,old))
                self.assertEqual(db.query(api.ClickerUpgrade).count(),0)
                with self.assertRaises(ValueError):
                    api._reserve_bot_purchase(
                        db,444,old.request_key,'upgrade','click',1,2,1)
                with self.sessions() as bot:
                    bot.add(Settings(key='manual_sanction_pending:444',value='1'))
                    bot.commit()
                with self.assertRaises(ValueError):
                    api._reserve_bot_purchase(
                        db,444,'blocked_purchase_0001','upgrade','click',1,2,1)
                with self.sessions() as bot:
                    bot.query(Settings).filter_by(key='manual_sanction_pending:444').delete()
                    bot.commit()
                fresh=api._reserve_bot_purchase(
                    db,444,'new_purchase_after_ban','upgrade','click',1,2,1)
                self.assertIsInstance(fresh,ClickerPurchaseReceipt)
                self.assertTrue(api._apply_bot_purchase(db,444,fresh))
                self.assertEqual(db.query(api.ClickerUpgrade).one().level,1)
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),2)

    def test_same_request_key_of_different_user_has_independent_receipt(self):
        local=self.local_clicker_sessions()
        with self.sessions() as bot:
            bot.add(PlusPoint(chat_id=100,giver_id=555,receiver_id=555,
                              amount=10,reason='opening_test_balance'))
            bot.commit()
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                for uid in (444,555):
                    row=api._reserve_bot_purchase(
                        db,uid,'identical_request_key_01','upgrade','energy',7,100,1)
                    self.assertTrue(api._apply_bot_purchase(db,uid,row))
                self.assertEqual(db.query(api.ClickerPurchaseApplied).count(),2)
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),2)

    def test_tour_capacity_includes_paid_but_not_yet_applied_reservations(self):
        local=self.local_clicker_sessions()
        with self.sessions() as bot:
            bot.add(PlusPoint(chat_id=100,giver_id=555,receiver_id=555,
                              amount=10,reason='opening_test_balance'))
            bot.commit()
        with (patch.object(api,'_bot_db',side_effect=self.sessions),
              patch.object(api,'core_chat_id',return_value=100)):
            with local() as db:
                a=api._reserve_bot_purchase(
                    db,444,'tour_reservation_444','tour','29',8,1,tour_capacity=1)
                self.assertIsInstance(a,ClickerPurchaseReceipt)
                b=api._reserve_bot_purchase(
                    db,555,'tour_reservation_555','tour','29',8,1,tour_capacity=1)
                self.assertEqual(b,'full')
                self.assertEqual(api.reconcile_bot_purchases(db,444),1)
                self.assertEqual(db.query(api.ClickerTourParticipant).count(),1)
            with self.sessions() as bot:
                self.assertEqual(bot.query(ClickerPurchaseReceipt).count(),1)
                self.assertEqual(bot.query(func.sum(PlusPoint.amount))
                                 .filter_by(receiver_id=555,chat_id=100).scalar(),10)

    def test_saved_role_cannot_reenable_a_revoked_administrator(self):
        with (patch.object(api, "ROOT_ADMINS", set()),
              patch.object(api, "_bot_admin_ids", return_value={222}),
              patch.object(api, "_admin_roles", return_value={
                  "111": {"role": "admin"},
                  "222": {"role": "moderator", "perms": ["users"]},
              })):
            self.assertEqual(api.get_role_info(None, 111), (None, set()))
            self.assertFalse(api.has_perm(None, 111, "users"))
            self.assertEqual(api.get_role_info(None, 222),
                             ("moderator", {"users"}))
            self.assertFalse(api.has_perm(None, 222, "payments"))

    def test_user_moderator_cannot_adjust_anyones_e_balance(self):
        request = SimpleNamespace(json=AsyncMock(return_value={
            "field": "e_balance", "user_id": 444, "value": 5000,
        }))
        fake_session = MagicMock()
        with (patch.object(api, "admin_guard", return_value=(222, {})),
              patch.object(api, "has_perm",
                           side_effect=lambda db, uid, perm: perm == "users"),
              patch.object(api, "SessionLocal", return_value=fake_session),
              patch.object(api, "set_core_balance_atomic") as adjust):
            result = asyncio.run(api.admin_user_adjust(request))
            self.assertEqual(result.status, 403)
            adjust.assert_not_called()

    def test_two_parallel_spends_cannot_overdraft_or_double_debit(self):
        barrier = threading.Barrier(2)
        with (patch.object(api, "_bot_db", side_effect=self.sessions),
              patch.object(api, "core_chat_id", return_value=100)):
            def spend(_):
                barrier.wait(timeout=10)
                return api.debit_core_balance_atomic(444, 8, "gift_purchase")
            with ThreadPoolExecutor(max_workers=2) as pool:
                result = list(pool.map(spend, range(2)))
        self.assertEqual(result.count(True), 1)
        self.assertEqual(result.count(False), 1)
        with self.sessions() as session:
            total = session.query(func.sum(PlusPoint.amount)).filter_by(
                receiver_id=444, chat_id=100).scalar()
            self.assertEqual(total, 2)
            self.assertEqual(session.query(PlusPoint).filter_by(
                reason="gift_purchase").count(), 1)

    def test_admin_set_is_serialized_with_other_e_spends(self):
        with (patch.object(api, "_bot_db", side_effect=self.sessions),
              patch.object(api, "core_chat_id", return_value=100)):
            self.assertTrue(api.debit_core_balance_atomic(444, 6, "clicker_upgrade"))
            self.assertEqual(api.set_core_balance_atomic(444, 12, 777), 8)
            self.assertFalse(api.debit_core_balance_atomic(444, 13, "tour_join"))
        with self.sessions() as session:
            self.assertEqual(session.query(func.sum(PlusPoint.amount)).filter_by(
                receiver_id=444, chat_id=100).scalar(), 12)

    def test_invalid_prices_do_not_open_or_mutate_balance_ledger(self):
        with patch.object(api, "_bot_db") as get_db:
            for price in (0, -1, True, 1.5, (1 << 31)):
                with self.subTest(price=price), self.assertRaises(ValueError):
                    api.debit_core_balance_atomic(444, price, "gift_purchase")
            get_db.assert_not_called()

    def test_invalid_manual_adjustment_rejected_before_db(self):
        with patch.object(api, "_bot_db") as get_db:
            for amount in (True, -1, (1 << 31), "100"):
                with self.subTest(amount=amount), self.assertRaises(ValueError):
                    api.set_core_balance_atomic(444, amount, 777)
            get_db.assert_not_called()


if __name__ == "__main__":
    unittest.main()
