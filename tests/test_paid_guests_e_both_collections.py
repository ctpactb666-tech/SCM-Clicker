"""Paid guest E redemption in both collections against one authoritative ledger."""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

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
            db.set_setting("plus_guest_ratio_percent","50")
            db.set_setting("plus_guest_extra_slots","0")
            db.set_setting("plus_points_chat_id",str(self.CHAT))
            db.configure_collection_slot(2,status="open",settings_json=json.dumps({
                "max_guest":2,"max_donat":3,"max_ruby":1,
                "ticket_price":100,"ruby_price":100
            }))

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

    def test_one_payment_auto_confirms_slot_two_guest_and_is_idempotent(self):
        self.fund(101,20000)
        with Database() as db:
            self.assertEqual(db.get_collection_two_e_guest_availability(),
                             {"available":1,"cost":8000})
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

    def test_guest_capacity_and_ordinary_queue_remain_independent(self):
        self.fund(102,8000)
        self.fund(103,8000)
        with Database() as db:
            db.register_collection_two(104,"guest")
            self.assertIsNone(db.get_collection_entry(2,104).approved_at)
            db.redeem_collection_two_e_guest(102,8000)
            self.assertEqual(db.get_collection_two_e_guest_availability()["available"],0)
            with self.assertRaisesRegex(ValueError,"закончились"):
                db.redeem_collection_two_e_guest(103,8000)
            approved=db.review_collection_guest(104,True)
            self.assertIsNotNone(approved.approved_at)
            self.assertEqual(db.get_collection_summary(2)["final_guests"],2)
        self.assertEqual(self.balance(103),8000)
        self.assertEqual(self.receipts(103,"redeem_guest2"),0)

    def test_insufficient_and_changed_price_never_debit_or_assign(self):
        self.fund(105,7999)
        self.fund(106,10000)
        with Database() as db:
            with self.assertRaisesRegex(ValueError,"Недостаточно"):
                db.redeem_collection_two_e_guest(105,8000)
            db.set_setting("plus_redeem_cost","9000")
            with self.assertRaisesRegex(ValueError,"Стоимость участия изменилась"):
                db.redeem_collection_two_e_guest(106,8000)
            self.assertIsNone(db.get_collection_entry(2,106))
        self.assertEqual(self.balance(105),7999)
        self.assertEqual(self.balance(106),10000)

    def test_first_and_second_guest_uses_one_balance_no_double_spend(self):
        self.participant(107)
        self.fund(107,8000)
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
        self.assertEqual(self.balance(107),0)
        self.assertEqual(self.receipts(107,"redeem_guest")+self.receipts(107,"redeem_guest2"),1)

    def test_two_people_competing_for_last_paid_guest_place(self):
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



if __name__=="__main__":
    unittest.main()
