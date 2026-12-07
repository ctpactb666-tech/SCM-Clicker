"""Paid guest E redemption in both collections against one authoritative ledger."""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from datetime import datetime, timedelta

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, CollectionEntry, ParticipantRole, PlusPoint


class PaidGuestBothCollectionsTests(unittest.TestCase):
    CHAT=-100987654
    COST=8000

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="scm-e-guests-")
        self.addCleanup(self.tmp.cleanup)
        self.engine=create_engine("sqlite:///"+os.path.join(self.tmp.name,"scm.sqlite3"),
                                  connect_args={"timeout":30,"check_same_thread":False})
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions=sessionmaker(bind=self.engine)
        self.patch=patch("database.SessionLocal",self.sessions)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        Database._settings_cache.clear()
        with Database() as db:
            db.set_setting("collection_open","1")
            db.set_setting("max_guest","2")
            db.set_setting("plus_redeem_cost","8000")
            db.set_setting("guest_admission_mode","e")
            db.set_setting("guest_e_cost",str(self.COST))
            db.set_setting("plus_guest_ratio_percent","50")
            db.set_setting("plus_guest_extra_slots","0")
            db.set_setting("plus_points_chat_id",str(self.CHAT))
            db.configure_collection_slot(2,status="open",settings_json=json.dumps({
                "max_guest":2,"max_donat":3,"max_ruby":1,
                "guest_admission_mode":"e","guest_e_cost":self.COST,
                "ticket_price":100,"ruby_price":100
            }))

    def test_sponsor_only_paid_guests_in_both_rounds_and_none_mode(self):
        self.participant(1234567)
        self.fund(1234567, 24000)
        self.participant(1234568)
        self.fund(1234568, 24000)
        with Database() as db:
            db.set_setting("max_donat", "0")
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings.update(max_donat=0, allow_donat=False)
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
            self.assertEqual(db._primary_capacity_limits()["guest"], 2)
            self.assertEqual(db.get_collection_two_limits()["guest"], 2)
            self.assertEqual(db.get_collection_two_thresholds()["max_guest"], 2)
            db.redeem_primary_guest_slot(1234567, 1234567, self.CHAT, 8000, 2)
            db.redeem_collection_two_e_guest(1234568, 8000)
            self.assertEqual(db.get_participant(1234567).role, ParticipantRole.GUEST)
            self.assertEqual(db.get_collection_entry(2, 1234568).receipt_status, "redeemed_e")
            self.assertEqual(db.get_user_plus_total(self.CHAT, 1234567), 16000)
            db.set_setting("guest_admission_mode", "none")
            settings["guest_admission_mode"] = "none"
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
            self.assertEqual(db._primary_capacity_limits()["guest"], 0)
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"], 0)

    def _pass(self, uid):
        from roulette import RouletteBase
        from roulette_features import RouletteInventory
        RouletteBase.metadata.create_all(self.engine)
        with Database() as db:
            item = RouletteInventory(user_id=uid, request_key=str(uid),
                                     prize_id="guest", title="Бесплатный пропуск гостя",
                                     kind="pass", status="active")
            db.db.add(item)
            db.db.commit()
            return item.id

    def test_roulette_pass_works_for_sponsor_only_e_guests_in_both_rounds(self):
        from roulette_features import apply_guest_pass, RouletteInventory
        with Database() as db:
            db.set_setting("max_donat", "0")
            settings = json.loads(db.get_collection_slot(2).settings_json)
            settings.update(max_donat=0, allow_donat=False)
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
        for slot in (1, 2):
            uid = 1234500 + slot
            self.participant(uid)
            pass_id = self._pass(uid)
            result = apply_guest_pass(uid, pass_id, slot, expected_profile_id=uid)
            self.assertEqual(result["charged_e"], 0)
            with self.assertRaises(ValueError):
                apply_guest_pass(uid, pass_id, slot, expected_profile_id=uid)
            with Database() as db:
                self.assertEqual(db.get_user_plus_total(self.CHAT, uid), 0)
                self.assertEqual(db.db.get(RouletteInventory, pass_id).status, "used")
                if slot == 1:
                    self.assertEqual(db.get_participant(uid).role, ParticipantRole.GUEST)
                    self.assertIsNone(db.get_collection_entry(2, uid))
                else:
                    self.assertEqual(db.get_collection_entry(2, uid).role, "guest")
                    self.assertEqual(db.get_participant(uid).role, ParticipantRole.PENDING)

    def test_frozen_account_cannot_consume_guest_pass_in_either_collection(self):
        from roulette_features import apply_guest_pass, RouletteInventory
        from party_android_recovery_barrier import freeze_writes,WriteBarrierError
        for slot in (1,2):
            uid=1234700+slot
            self.participant(uid)
            pass_id=self._pass(uid)
            with self.engine.begin() as conn:
                freeze_writes(conn,str(slot)*32,uid,uid+1000)
            with self.assertRaisesRegex(WriteBarrierError,'account_frozen'):
                apply_guest_pass(uid,pass_id,slot,expected_profile_id=uid)
            with Database() as db:
                self.assertEqual(db.db.get(RouletteInventory,pass_id).status,'active')

    def test_frozen_account_cannot_spend_e_in_either_collection(self):
        from party_android_recovery_barrier import freeze_writes,WriteBarrierError
        for slot in (1,2):
            uid=1234800+slot
            self.participant(uid)
            self.fund(uid,24000)
            with self.engine.begin() as conn:
                freeze_writes(conn,str(slot+2)*32,uid,uid+1000)
            with Database() as db:
                with self.assertRaisesRegex(WriteBarrierError,'account_frozen'):
                    if slot==1:
                        db.redeem_primary_guest_slot(uid,uid,self.CHAT,self.COST,2)
                    else:
                        db.redeem_collection_two_e_guest(uid,self.COST)
                self.assertEqual(db.get_user_plus_total(self.CHAT,uid),24000)

    def test_frozen_account_cannot_receive_guest_pass_refund(self):
        from roulette_features import apply_guest_pass, RouletteInventory
        from party_android_recovery_barrier import freeze_writes,WriteBarrierError
        uid=1234990
        self.participant(uid)
        pass_id=self._pass(uid)
        apply_guest_pass(uid,pass_id,1,expected_profile_id=uid)
        with self.engine.begin() as conn:
            freeze_writes(conn,'a'*32,uid,uid+1000)
        with Database() as db:
            with self.assertRaisesRegex(WriteBarrierError,'account_frozen'):
                db._refund_removed_guest_payment(1,uid)
            db.db.rollback()
            self.assertEqual(db.db.get(RouletteInventory,pass_id).status,'used')

    def test_roulette_pass_is_preserved_when_guests_disabled_or_round_full(self):
        from roulette_features import apply_guest_pass, RouletteInventory
        for slot in (1, 2):
            uid = 1234600 + slot
            self.participant(uid)
            pass_id = self._pass(uid)
            for mode, cap in (("none", 2), ("e", 0)):
                with Database() as db:
                    if slot == 1:
                        db.set_setting("guest_admission_mode", mode)
                        db.set_setting("max_guest", str(cap))
                    else:
                        settings = json.loads(db.get_collection_slot(2).settings_json)
                        settings.update(guest_admission_mode=mode, max_guest=cap)
                        db.configure_collection_slot(2, settings_json=json.dumps(settings))
                with self.assertRaises(ValueError):
                    apply_guest_pass(uid, pass_id, slot)
                with Database() as db:
                    self.assertEqual(db.db.get(RouletteInventory, pass_id).status, "active")
                    self.assertEqual(db.get_user_plus_total(self.CHAT, uid), 0)

    def fund(self,uid,balance):
        with Database() as db:
            db.db.add(PlusPoint(chat_id=self.CHAT,giver_id=999,receiver_id=uid,
                                amount=balance,reason="admin_grant"))
            db.db.commit()

    def participant(self,uid):
        with Database() as db:
            db.add_participant({
                "user_id":uid,"name":str(uid),
                "game_nickname":f"N{uid}","game_tag":f"T{uid}",
                "role":ParticipantRole.PENDING,
            })

    def balance(self,uid):
        with Database() as db:
            return db.get_user_plus_total(self.CHAT,uid)

    def receipts(self,uid,reason):
        with Database() as db:
            return db.db.query(PlusPoint).filter_by(
                chat_id=self.CHAT,receiver_id=uid,reason=reason).count()

    def test_admin_can_remove_paid_guest_in_either_round_with_exact_refund(self):
        from models import CollectionEntryArchive
        for slot in (1, 2):
            uid = 1234700 + slot
            self.participant(uid)
            self.fund(uid, 24000)
            with Database() as db:
                db.redeem_primary_guest_slot(uid, uid, self.CHAT, self.COST, 2)
                # Simulate dual paid entries created by the old two-use policy.
                with patch.object(Database, "_check_paid_guest_weekly_limit"):
                    db.redeem_collection_two_e_guest(uid, self.COST)
                expected_status = (db.get_participant(uid).receipt_status or "none"
                                   if slot == 1 else "redeemed_e")
                with self.assertRaises(ValueError):
                    if slot == 1:
                        db.cancel_primary_unconfirmed_application(uid)
                    else:
                        db.cancel_collection_two_application(uid, allow_confirmed=True)
                self.assertEqual(db.admin_remove_collection_participant(
                    slot, uid, admin_id=999, expected_role="guest",
                    expected_amount=1, expected_status=expected_status,
                    return_refund=True), {"e": self.COST, "pass": False})
                primary = db.get_participant(uid)
                secondary = db.get_collection_entry(2, uid)
                if slot == 1:
                    self.assertEqual(primary.role, ParticipantRole.PENDING)
                    self.assertFalse(primary.guest_via_plus)
                    self.assertEqual(secondary.receipt_status, "redeemed_e")
                else:
                    self.assertIsNone(secondary)
                    self.assertEqual(primary.role, ParticipantRole.GUEST)
                    self.assertTrue(primary.guest_via_plus)
                self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                    user_id=uid, outcome="admin_removed").count(), 1)
                self.assertFalse(db.is_user_blocked(uid))
                with self.assertRaises(ValueError):
                    db.admin_remove_collection_participant(
                        slot, uid, admin_id=999, expected_role="guest",
                        expected_amount=1, expected_status=expected_status)
            self.assertEqual(self.balance(uid), 16000)
            with Database() as db:
                self.assertEqual(db.db.query(PlusPoint).filter(
                    PlusPoint.receiver_id == uid,
                    PlusPoint.reason.like("e_refund:%")).count(), 1)

    def test_admin_removal_refunds_original_price_and_close_does_not_repeat(self):
        uid = 1234750
        self.participant(uid)
        self.fund(uid, 30000)
        with Database() as db:
            db.redeem_primary_guest_slot(uid, uid, self.CHAT, 8000, 2)
            # Simulate dual paid entries created by the old two-use policy.
            with patch.object(Database, "_check_paid_guest_weekly_limit"):
                db.redeem_collection_two_e_guest(uid, 8000)
            db.set_setting("guest_e_cost", "12000")
            db.set_setting("plus_points_chat_id", "-100777")
            status = db.get_participant(uid).receipt_status or "none"
            self.assertEqual(db.admin_remove_collection_participant(
                1, uid, admin_id=999, expected_role="guest",
                expected_amount=1, expected_status=status, return_refund=True),
                {"e": 8000, "pass": False})
            db.close_primary_round(refund_cancelled=True)
            db.change_collection_status(2, "closed")
        self.assertEqual(self.balance(uid), 30000)

    def test_admin_restores_exact_pass_without_credit(self):
        from roulette_features import apply_guest_pass, RouletteInventory
        for slot in (1, 2):
            uid = 1234760 + slot
            self.participant(uid)
            pass_id = self._pass(uid)
            apply_guest_pass(uid, pass_id, slot, expected_profile_id=uid)
            with Database() as db:
                status = (db.get_participant(uid).receipt_status or "none"
                          if slot == 1 else "redeemed_e")
                self.assertEqual(db.admin_remove_collection_participant(
                    slot, uid, admin_id=999, expected_role="guest",
                    expected_amount=1, expected_status=status, return_refund=True),
                    {"e": 0, "pass": True})
                self.assertEqual(db.db.get(RouletteInventory, pass_id).status, "active")
                with self.assertRaises(ValueError):
                    db.admin_remove_collection_participant(
                        slot, uid, admin_id=999, expected_role="guest",
                        expected_amount=1, expected_status=status)
            self.assertEqual(self.balance(uid), 0)
            apply_guest_pass(uid, pass_id, slot, expected_profile_id=uid)

    def test_one_payment_auto_confirms_slot_two_guest_and_is_idempotent(self):
        self.fund(101,20000)
        with Database() as db:
            self.assertEqual(db.get_collection_two_e_guest_availability(),
                             {"available":2,"cost":8000})
            result=db.redeem_collection_two_e_guest(
                101,8000,display_name="Test",username="tester")
        self.assertEqual(result,{"charged":8000,"balance":12000})
        with Database() as db:
            e=db.get_collection_entry(2,101)
            self.assertEqual(e.role,"guest")
            self.assertTrue(e.is_guest)
            self.assertIsNotNone(e.approved_at)
            self.assertEqual(e.receipt_status,"redeemed_e")
            self.assertEqual(db.get_collection_summary(2)["final_guests"],1)
            with self.assertRaisesRegex(ValueError,"уже подали"):
                db.redeem_collection_two_e_guest(101,8000)
        self.assertEqual(self.balance(101),12000)
        self.assertEqual(self.receipts(101,"redeem_guest2"),1)

    def test_guest_slots_paid_only_no_free_queue_or_auto_grant(self):
        self.fund(102,8000)
        self.fund(103,8000)
        with Database() as db:
            self.assertEqual(db.get_collection_summary(2)["final_guests"],0)
            with self.assertRaisesRegex(ValueError,"недоступны"):
                db.register_collection_two(104,"guest")
            db.redeem_collection_two_e_guest(102,8000)
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"],1)
            db.redeem_collection_two_e_guest(103,8000)
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"],0)
            self.assertEqual(db.get_collection_summary(2)["final_guests"],2)
        self.assertEqual(self.balance(103),0)
        self.assertEqual(self.receipts(103,"redeem_guest2"),1)

    def test_insufficient_and_changed_price_never_debit_or_assign(self):
        self.fund(105,7999)
        self.fund(106,10000)
        with Database() as db:
            with self.assertRaisesRegex(ValueError,"Недостаточно"):
                db.redeem_collection_two_e_guest(105,8000)
            slot=db.get_collection_slot(2)
            settings=json.loads(slot.settings_json)
            settings["guest_e_cost"]=9000
            db.configure_collection_slot(2,settings_json=json.dumps(settings))
            with self.assertRaisesRegex(ValueError,"Стоимость участия изменилась"):
                db.redeem_collection_two_e_guest(106,8000)
            self.assertIsNone(db.get_collection_entry(2,106))
        self.assertEqual(self.balance(105),7999)
        self.assertEqual(self.balance(106),10000)

    def test_first_and_second_guest_uses_one_balance_no_double_spend(self):
        self.participant(107)
        self.fund(107,16000)
        gate=threading.Barrier(2)
        def first():
            gate.wait(timeout=10)
            with Database() as db:
                try:
                    db.redeem_primary_guest_slot(107,107,self.CHAT,8000,1)
                    return True
                except ValueError:
                    return False
        def second():
            gate.wait(timeout=10)
            with Database() as db:
                try:
                    db.redeem_collection_two_e_guest(107,8000)
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(lambda fn:fn(),(first,second)))
        self.assertEqual(sum(results),1,results)
        self.assertEqual(self.balance(107),8000)
        self.assertEqual(self.receipts(107,"redeem_guest")+self.receipts(107,"redeem_guest2"),1)

    def test_parallel_rounds_cannot_consume_second_weekly_attempt(self):
        uid=1500505
        self.participant(uid)
        self.fund(uid,32000)
        with Database() as db:
            db.db.add(PlusPoint(chat_id=self.CHAT,giver_id=uid,receiver_id=uid,
                amount=-8000,reason='redeem_guest',created_at=datetime.now()-timedelta(days=3)))
            db.db.commit()
        gate=threading.Barrier(2)
        def pay(slot):
            gate.wait(timeout=10)
            with Database() as db:
                try:
                    if slot==1:
                        db.redeem_primary_guest_slot(uid,uid,self.CHAT,8000,2)
                    else:
                        db.redeem_collection_two_e_guest(uid,8000)
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(pay,(1,2)))
        self.assertEqual(sum(results),0)
        self.assertEqual(self.balance(uid),24000)
        self.assertEqual(self.receipts(uid,'redeem_guest')+self.receipts(uid,'redeem_guest2'),1)

    def test_two_people_competing_for_last_paid_guest_place(self):
        with Database() as db:
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings["max_guest"] = 1
            db.configure_collection_slot(2,settings_json=json.dumps(settings))
        self.fund(108,8000)
        self.fund(109,8000)
        gate=threading.Barrier(2)
        def redeem(uid):
            gate.wait(timeout=10)
            with Database() as db:
                try:
                    db.redeem_collection_two_e_guest(uid,8000)
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(max_workers=2) as executor:
            results=list(executor.map(redeem,(108,109)))
        self.assertEqual(sum(results),1)
        self.assertEqual(sum(self.receipts(uid,"redeem_guest2") for uid in (108,109)),1)
        self.assertEqual(self.balance(108)+self.balance(109),8000)

    def test_closed_slot_never_takes_money(self):
        self.fund(110,8000)
        with Database() as db:
            db.configure_collection_slot(2,status="finished")
            with self.assertRaisesRegex(ValueError,"закрыт"):
                db.redeem_collection_two_e_guest(110,8000)
        self.assertEqual(self.balance(110),8000)

    def test_paid_guest_uses_same_ledger_chat_as_clicker(self):
        self.fund(111,10000)
        with Database() as db:
            db.set_setting("welcome_chat_id","-100555")
            self.assertEqual(db.get_guest_wallet_chat_id(),self.CHAT)
            db.redeem_collection_two_e_guest(111,8000)
        self.assertEqual(self.balance(111),2000)
        self.assertEqual(self.receipts(111,"redeem_guest2"),1)


    def test_one_payment_blocks_other_collection_and_second_profile(self):
        uid=1500501
        self.participant(uid)
        self.participant(-uid)
        self.fund(uid,40000)
        with Database() as db:
            db.redeem_primary_guest_slot(uid,uid,self.CHAT,8000,2)
            for profile in (uid,-uid):
                with self.assertRaisesRegex(ValueError,"1 из 1.*Осталось.*дилером или спонсором"):
                    db.redeem_collection_two_e_guest(profile,8000)
                self.assertIsNone(db.get_collection_entry(2,profile))
        self.assertEqual(self.balance(uid),32000)
        self.assertEqual(self.receipts(uid,'redeem_guest2'),0)

    def test_one_used_admission_persists_after_restart_and_new_round(self):
        self.participant(502)
        self.fund(502,24000)
        with Database() as db:
            db.redeem_collection_two_e_guest(502,8000)
        with Database() as db:
            with self.assertRaisesRegex(ValueError,"1 из 1"):
                db.redeem_primary_guest_slot(502,502,self.CHAT,8000,2)
            self.assertEqual(db.get_participant(502).role,ParticipantRole.PENDING)
        self.assertEqual(self.balance(502),16000)

    def test_exact_336_hour_boundary_uses_most_recent_payment(self):
        self.participant(503)
        self.fund(503,24000)
        now=datetime.now()
        with Database() as db:
            older=PlusPoint(chat_id=-999,giver_id=503,receiver_id=503,
                amount=-8000,reason='redeem_guest2',created_at=now-timedelta(days=15))
            recent=PlusPoint(chat_id=-998,giver_id=503,receiver_id=503,
                amount=-8000,reason='redeem_guest',created_at=now-timedelta(days=14)+timedelta(seconds=1))
            db.db.add_all([older,recent]);db.db.commit()
            self.assertIn('1 из 1',db.paid_guest_wait_message(503,now=now))
            self.assertEqual(db.paid_guest_wait_message(503,now=now+timedelta(seconds=1)),"")
            recent.created_at=now-timedelta(days=14,seconds=1)
            db.db.commit()
            db.redeem_primary_guest_slot(503,503,self.CHAT,8000,2)
            with self.assertRaisesRegex(ValueError,'1 из 1'):
                db.redeem_collection_two_e_guest(503,8000)
        self.assertEqual(self.balance(503),16000)

    def test_refunded_guest_can_rebook(self):
        self.participant(1500503)
        self.fund(1500503,16000)
        with Database() as db:
            db.redeem_primary_guest_slot(1500503,1500503,self.CHAT,8000,2)
            db.close_primary_round(refund_cancelled=True)
            self.assertEqual(db.paid_guest_wait_message(1500503),"")
            db.redeem_collection_two_e_guest(1500503,8000)
        self.assertEqual(self.balance(1500503),8000)

    def test_paid_guest_and_pass_share_the_same_weekly_limit(self):
        from roulette_features import apply_guest_pass, RouletteInventory
        for uid, first in ((1500601, "e"), (1500602, "pass")):
            self.participant(uid)
            self.fund(uid, 16000)
            pass_id = self._pass(uid)
            if first == "e":
                with Database() as db:
                    db.redeem_primary_guest_slot(uid,uid,self.CHAT,8000,2)
                with self.assertRaisesRegex(ValueError,"1 из 1"):
                    apply_guest_pass(uid,pass_id,2,expected_profile_id=uid)
                with Database() as db:
                    self.assertEqual(db.db.get(RouletteInventory,pass_id).status,"active")
                self.assertEqual(self.balance(uid),8000)
            else:
                apply_guest_pass(uid,pass_id,2,expected_profile_id=uid)
                with Database() as db:
                    with self.assertRaisesRegex(ValueError,"1 из 1"):
                        db.redeem_primary_guest_slot(uid,uid,self.CHAT,8000,2)
                self.assertEqual(self.balance(uid),16000)

    def test_manual_block_reason_persisted_and_duplicate_not_rewritten(self):
        from models import BotUserBlock, Settings
        uid=1500603
        with Database() as db:
            self.assertTrue(db.set_user_blocked(uid,999,True,reason="Нарушение правил"))
            self.assertFalse(db.set_user_blocked(uid,998,True,reason="Другая причина"))
        with Database() as db:
            self.assertEqual(db.db.query(BotUserBlock).filter_by(user_id=uid).one().admin_id,999)
            record=db.db.query(Settings).filter_by(key=f"manual_bot_block_reason:{uid}").one()
            self.assertEqual(json.loads(record.value)["reason"],"Нарушение правил")
            self.assertTrue(db.set_user_blocked(uid,999,False))
        with Database() as db:
            self.assertFalse(db.is_user_blocked(uid))
            self.assertIsNone(db.db.query(Settings).filter_by(key=f"manual_bot_block_reason:{uid}").first())

    def test_guest_audit_preserves_paid_and_pass_refund_history(self):
        from guest_usage import collect_usage
        from roulette_features import apply_guest_pass, RouletteInventory
        uid, other = 1500604, 1500605
        self.participant(uid)
        self.participant(other)
        self.fund(uid, 16000)
        pass_id = self._pass(other)
        with Database() as db:
            db.redeem_primary_guest_slot(uid,uid,self.CHAT,8000,2)
        apply_guest_pass(other,pass_id,2,expected_profile_id=other)
        with Database() as db:
            rows = {v["uid"]:v for v in collect_usage(db)["rows"]}
            self.assertEqual((rows[uid]["e"],rows[uid]["days"]), (1,1))
            self.assertEqual((rows[other]["pass"],rows[other]["history"][0]["slot"]), (1,2))
            db.change_collection_status(2,"closed")
            self.assertEqual(db.db.get(RouletteInventory,pass_id).status,"active")
            rows = {v["uid"]:v for v in collect_usage(db)["rows"]}
            self.assertEqual((rows[other]["pass"],rows[other]["returned"]), (0,1))
            self.assertEqual(db.paid_guest_wait_message(other),"")
            db.close_primary_round(refund_cancelled=True)
            rows = {v["uid"]:v for v in collect_usage(db)["rows"]}
            self.assertEqual((rows[uid]["e"],rows[uid]["returned"]), (0,1))

    def test_failed_payment_and_admin_grants_do_not_start_wait(self):
        self.participant(504)
        with Database() as db:
            with self.assertRaises(ValueError):
                db.redeem_primary_guest_slot(504,504,self.CHAT,8000,2)
            self.assertEqual(db.paid_guest_wait_message(504),"")
        self.fund(504,8000)
        with Database() as db:
            self.assertEqual(db.paid_guest_wait_message(504),"")
            db.redeem_primary_guest_slot(504,504,self.CHAT,8000,2)

    def test_real_e_not_charged_in_test_modes(self):
        self.fund(112,8000)
        self.participant(112)
        with Database() as db:
            db.set_setting("collection_test_mode","1")
            with self.assertRaisesRegex(ValueError,"тестовом"):
                db.redeem_primary_guest_slot(112,112,self.CHAT,8000,1)
            db.configure_collection_slot(2,mode="test")
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"],0)
            with self.assertRaisesRegex(ValueError,"тестовом"):
                db.redeem_collection_two_e_guest(112,8000)
        self.assertEqual(self.balance(112),8000)
        self.assertEqual(self.receipts(112,"redeem_guest"),0)
        self.assertEqual(self.receipts(112,"redeem_guest2"),0)


    def test_random_mode_never_charges_e(self):
        self.fund(113,10000)
        self.participant(113)
        with Database() as db:
            db.set_setting("guest_admission_mode","random")
            slot=db.get_collection_slot(2)
            settings=json.loads(slot.settings_json)
            settings["guest_admission_mode"]="random"
            db.configure_collection_slot(2,settings_json=json.dumps(settings))
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"],0)
            with self.assertRaisesRegex(ValueError,"отключены"):
                db.redeem_primary_guest_slot(113,113,self.CHAT,8000,2)
            with self.assertRaisesRegex(ValueError,"закончились"):
                db.redeem_collection_two_e_guest(113,8000)
        self.assertEqual(self.balance(113),10000)

    def test_no_guest_mode_cannot_add_guest_or_take_money(self):
        self.fund(114,10000)
        self.participant(114)
        with Database() as db:
            db.set_setting("guest_admission_mode","none")
            with self.assertRaisesRegex(ValueError,"недоступны"):
                db.assign_primary_guest(114)
            with self.assertRaisesRegex(ValueError,"отключены"):
                db.redeem_primary_guest_slot(114,114,self.CHAT,8000,2)
            slot=db.get_collection_slot(2)
            settings=json.loads(slot.settings_json)
            settings.update(guest_admission_mode="none",max_guest=0)
            db.configure_collection_slot(2,settings_json=json.dumps(settings))
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"],0)
            with self.assertRaisesRegex(ValueError,"отключены"):
                db.register_collection_two(114,"guest")
        self.assertEqual(self.balance(114),10000)

    def test_independent_paid_guest_prices_and_common_wallet(self):
        self.participant(115)
        self.fund(115,30000)
        with Database() as db:
            db.set_setting("guest_e_cost","9000")
            slot=db.get_collection_slot(2)
            settings=json.loads(slot.settings_json)
            settings["guest_e_cost"]=7000
            db.configure_collection_slot(2,settings_json=json.dumps(settings))
            self.assertEqual(db.get_collection_two_e_guest_availability()["cost"],7000)
            with self.assertRaisesRegex(ValueError,"изменилась"):
                db.redeem_primary_guest_slot(115,115,self.CHAT,8000,2)
            db.redeem_primary_guest_slot(115,115,self.CHAT,9000,2)
            with self.assertRaisesRegex(ValueError,"1 из 1"):
                db.redeem_collection_two_e_guest(115,7000)
        self.assertEqual(self.balance(115),21000)
        self.fund(116,30000)
        with Database() as db:
            db.redeem_collection_two_e_guest(116,7000)
        self.assertEqual(self.balance(116),23000)


    def test_cancel_refunds_exact_original_payments_in_both_rounds_once(self):
        self.participant(701)
        self.fund(701, 30000)
        with Database() as db:
            db.redeem_primary_guest_slot(701, 701, self.CHAT, 8000, 2)
            # Existing dual admissions from the previous two-use policy.
            with patch.object(Database, "_check_paid_guest_weekly_limit"):
                db.redeem_collection_two_e_guest(701, 8000)
            db.set_setting("guest_e_cost", "12000")
            db.set_setting("plus_points_chat_id", "-100777")
            db.close_primary_round(refund_cancelled=True)
        self.assertEqual(self.balance(701), 22000)
        with Database() as db:
            db.close_primary_round(refund_cancelled=True)
            db.change_collection_status(2, "closed")
        self.assertEqual(self.balance(701), 30000)
        with Database() as db:
            with self.assertRaises(ValueError):
                db.change_collection_status(2, "closed")
            self.assertEqual(db.paid_guest_wait_message(701), "")
            self.assertEqual(db.db.query(PlusPoint).filter(
                PlusPoint.reason.like("e_refund:%")).count(), 2)

    def test_completed_rounds_never_refund_even_after_cancel_retry(self):
        self.participant(702)
        self.fund(702, 24000)
        with Database() as db:
            db.redeem_primary_guest_slot(702, 702, self.CHAT, 8000, 2)
            # Existing dual admissions from the previous two-use policy.
            with patch.object(Database, "_check_paid_guest_weekly_limit"):
                db.redeem_collection_two_e_guest(702, 8000)
            db.credit_completed_primary_round()
            db.close_primary_round()
            db.close_primary_round(refund_cancelled=True)
            db.change_collection_status(2, "finished")
            db.change_collection_status(2, "draft")
            db.change_collection_status(2, "closed")
        self.assertEqual(self.balance(702), 8000)

    def test_cancel_refund_rolls_back_with_failed_close(self):
        self.participant(703)
        self.fund(703, 8000)
        with Database() as db:
            db.redeem_primary_guest_slot(703, 703, self.CHAT, 8000, 2)
        with Database() as db:
            with patch.object(db, "_stage_primary_round_close", side_effect=RuntimeError("failure")):
                with self.assertRaises(RuntimeError):
                    db.close_primary_round(refund_cancelled=True)
        self.assertEqual(self.balance(703), 0)
        with Database() as db:
            self.assertTrue(db.get_participant(703).guest_via_plus)
            db.close_primary_round(refund_cancelled=True)
        self.assertEqual(self.balance(703), 8000)

    def test_legacy_live_payment_refunds_without_payment_link(self):
        self.participant(704)
        self.fund(704, 8000)
        with Database() as db:
            db.redeem_primary_guest_slot(704, 704, self.CHAT, 8000, 2)
            db._clear_guest_payment_links(1)
            db.db.commit()
            db.close_primary_round(refund_cancelled=True)
        self.assertEqual(self.balance(704), 8000)

    def test_free_pass_cancel_does_not_credit_old_payment(self):
        from roulette_features import apply_guest_pass
        uid = 705
        self.participant(uid)
        self.fund(uid, 16000)
        with Database() as db:
            db.redeem_primary_guest_slot(uid, uid, self.CHAT, 8000, 2)
            db.credit_completed_primary_round()
            db.close_primary_round()
            db.open_primary_round()
            # The old completed payment must predate the weekly cooldown.
            payment = db.db.query(PlusPoint).filter_by(receiver_id=uid,reason="redeem_guest").one()
            payment.created_at = datetime.now()-timedelta(days=15)
            db.db.commit()
        pass_id = self._pass(uid)
        apply_guest_pass(uid, pass_id, 1, expected_profile_id=uid)
        with Database() as db:
            db.close_primary_round(refund_cancelled=True)
        self.assertEqual(self.balance(uid), 8000)
        pass_id = self._pass(uid + 1)
        self.participant(uid + 1)
        apply_guest_pass(uid + 1, pass_id, 2, expected_profile_id=uid + 1)
        with Database() as db:
            db.change_collection_status(2, "closed")
        self.assertEqual(self.balance(uid + 1), 0)

    def test_cancel_refund_reverses_bank_income_and_secondary_rollback(self):
        from models import BankTotals
        self.fund(707, 8000)
        with Database() as db:
            before = db.db.execute(BankTotals.select()).first().cents
            db.db.rollback()
            db.redeem_collection_two_e_guest(707, 8000)
        with Database() as db:
            with patch.object(db, "_archive_clear_collection_two", side_effect=RuntimeError("failure")):
                with self.assertRaises(RuntimeError):
                    db.change_collection_status(2, "closed")
        self.assertEqual(self.balance(707), 0)
        with Database() as db:
            db.change_collection_status(2, "closed")
            after = db.db.execute(BankTotals.select()).first().cents
            self.assertEqual(after, before)
        self.assertEqual(self.balance(707), 8000)

    def test_concurrent_primary_cancel_refunds_only_once(self):
        self.participant(706)
        self.fund(706, 8000)
        with Database() as db:
            db.redeem_primary_guest_slot(706, 706, self.CHAT, 8000, 2)
        def close(_):
            with Database() as db:
                db.close_primary_round(refund_cancelled=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(close, range(2)))
        self.assertEqual(self.balance(706), 8000)


if __name__=="__main__":
    unittest.main()

