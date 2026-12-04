"""SCM Party Android home projection: no network or database needed."""
import unittest
from party_android_snapshot import capacity_card, home_payload, public_giveaway
from giveaway_naming import event_title, event_button, MEGA_PARTY_BUTTON, GIVEAWAY_BUTTON
from types import SimpleNamespace
from unittest.mock import Mock, patch


class PartyAndroidSnapshotTests(unittest.TestCase):
    def test_closed_round_never_shows_old_capacity(self):
        card = capacity_card(2, {"open": False, "dealer_limit": 8, "dealer_free": 7, "guest_cost": 200})
        self.assertFalse(card["open"])
        self.assertEqual(card["available_roles"], [])
        self.assertEqual(card["capacity"]["dealer"], {"limit": 0, "free": 0, "occupied": 0})
        self.assertEqual(card["guest_cost_e"], 0)

    def test_pending_receipt_reservation_is_preserved(self):
        card = capacity_card(1, {"open": True, "dealer_limit": 10, "dealer_free": 6,
                                  "ticket_limit": 20, "ticket_free": 4})
        self.assertEqual(card["capacity"]["dealer"]["occupied"], 4)
        self.assertEqual(card["capacity"]["ticket"]["occupied"], 16)
        self.assertEqual(card["available_roles"], ["dealer"])

    def test_confirmed_and_pending_are_separate_and_overbooking_is_not_hidden(self):
        state={"open":True,"dealer_limit":2,"dealer_free":0,"dealer_confirmed":2,"dealer_pending":1,
               "sponsor_limit":3,"sponsor_free":2,"sponsor_confirmed":1,"sponsor_pending":0}
        card=capacity_card(2,state)
        self.assertEqual(card["capacity"]["dealer"],{"limit":2,"free":0,"occupied":3,"confirmed":2,"pending":1})
        self.assertEqual(card["capacity"]["sponsor"],{"limit":3,"free":2,"occupied":1,"confirmed":1,"pending":0})

    def test_ticket_quota_blocks_dealer_but_not_sponsor(self):
        card = capacity_card(1, {"open": True, "dealer_limit": 3, "dealer_free": 3,
                                 "sponsor_limit": 2, "sponsor_free": 2,
                                 "ticket_limit": 3, "ticket_free": 0})
        self.assertEqual(card["available_roles"], ["sponsor"])

    def test_diamond_only_uses_configured_limits_not_free_slots(self):
        state={"open":True,"sponsor_limit":8,"sponsor_free":3,"dealer_limit":0,"guest_limit":0,"guest_mode":"none","min_diamonds":350}
        row=capacity_card(2,state)
        self.assertTrue(row["diamonds_only"])
        self.assertEqual(row["min_diamonds"],350)
        self.assertTrue(capacity_card(2,dict(state,sponsor_free=0))["diamonds_only"])
        self.assertFalse(capacity_card(2,dict(state,dealer_limit=4,dealer_free=0))["diamonds_only"])
        self.assertFalse(capacity_card(2,dict(state,guest_limit=2,guest_mode="e"))["diamonds_only"])
    def test_guest_modes_and_price(self):
        state = {"open": True, "guest_limit": 3, "guest_free": 2, "guest_cost": 500}
        self.assertEqual(capacity_card(1, dict(state, guest_mode="e"))["guest_cost_e"], 500)
        self.assertEqual(capacity_card(1, dict(state, guest_mode="random"))["guest_cost_e"], 0)
        self.assertEqual(capacity_card(1, dict(state, guest_mode="none"))["available_roles"], [])

    def test_two_rounds_and_role_are_separate(self):
        data = home_payload("admin", ("SCM", "#123"), {"open": True, "guest_limit": 4, "guest_free": 1},
                            {"open": True, "guest_limit": 5, "guest_free": 5})
        self.assertEqual(data["profile"]["role"], "admin")
        self.assertEqual(data["refresh_seconds"], 30)
        self.assertEqual([x["slot"] for x in data["collections"]], [1, 2])
        self.assertEqual([x["capacity"]["guest"]["free"] for x in data["collections"]], [1, 5])
        self.assertNotIn("bank", data)
        self.assertNotIn("games", data)

    def test_event_name_comes_from_first_announcement_line(self):
        for heading in ("Мегапати", "Мегапарти", "Mega Party", "🎉 Мега-пати SCM"):
            self.assertEqual(event_title("\n"+heading+"\nОписание"), heading)
            self.assertEqual(event_button(heading+"\nРозыгрыш приза"), MEGA_PARTY_BUTTON)
        self.assertEqual(event_button("Розыгрыш\nMega Party"), GIVEAWAY_BUTTON)
        self.assertEqual(event_title(""), "Мероприятие")

    def test_published_giveaway_projection_aggregates_confirmed_tickets(self):
        db = Mock()
        db.get_active_giveaway.return_value = SimpleNamespace(
            id=5, is_active=True, description="Event", event_day=2, event_month=12,
            event_year=2026, event_time="20:00", total_tickets=100, min_tickets=2,
            raffle_threshold=5, payment_phone="secret")
        db.get_giveaway_participants.return_value = [
            SimpleNamespace(user_id=1, tickets=3), SimpleNamespace(user_id=1, tickets=2),
            SimpleNamespace(user_id=2, tickets=1)]
        with patch.dict("os.environ", {"BOT_USERNAME": "SCMPartyBot"}):
            result = public_giveaway(db)
        db.get_giveaway_participants.assert_called_once_with(5, status="paid")
        self.assertEqual((result["participants"], result["confirmed_tickets"], result["eligible"]), (2, 6, 1))
        self.assertEqual(result["title"], "Event")
        self.assertNotIn("payment_phone", result)
        self.assertNotIn("user_id", result)
        db.get_active_giveaway.return_value = None
        self.assertIsNone(public_giveaway(db))

    def test_home_includes_only_authenticated_actor_and_still_checks_access(self):
        from party_android_snapshot import read_home
        db = Mock()
        db._primary_live_setting.return_value = ""
        db.android_guest_profile.return_value = -42
        db.get_active_giveaway.return_value = None
        with patch("account_access.native_access_reason", return_value="") as allowed, \
             patch("party_android_game_profiles.profile_list", return_value={"active":2,"profiles":[{"slot":2,"nickname":"Alt","tag":"TAG"}]}), \
             patch("collection_announcements._day_capacity", return_value={"open": False}), \
             patch("collection_announcements._evening_capacity", return_value={"open": False}):
            home = read_home(db, 42)
            self.assertEqual(home["profile"]["uid"], 42)
            self.assertEqual(home["profile"]["nickname"], "Alt")
            allowed.assert_called_once_with(db.db, 42)
            allowed.return_value = "blocked"
            with self.assertRaises(PermissionError):
                read_home(db, 42)

    def test_game_profiles_use_one_live_query_and_preserve_registry_priority(self):
        import tempfile
        from sqlalchemy import create_engine, event
        from sqlalchemy.orm import Session
        from models import Base, Participant, NicknameRegistry, Settings
        from party_android_game_profiles import profile_list
        with tempfile.TemporaryDirectory() as tmp:
            engine=create_engine("sqlite:///"+tmp+"/profiles.db")
            try:
                Base.metadata.create_all(engine)
                with Session(engine) as session:
                    uid=1234567
                    session.add_all([
                        Participant(user_id=uid,name="User",game_nickname="Primary",game_tag="MAIN"),
                        Participant(user_id=-uid,name="User",game_nickname="Alternate",game_tag="ALT"),
                        NicknameRegistry(user_id=uid,name="User",game_nickname="Registry",game_tag="REG"),
                        Settings(key=f"active_profile_{uid}",value="2"),
                    ])
                    session.commit()
                    reads=[]
                    def capture(conn,cursor,statement,parameters,context,executemany):
                        if statement.lstrip().upper().startswith("SELECT"): reads.append(statement)
                    event.listen(engine,"before_cursor_execute",capture)
                    try:
                        result=profile_list(SimpleNamespace(db=session),uid)
                    finally:
                        event.remove(engine,"before_cursor_execute",capture)
                    self.assertEqual(len(reads),1)
                    self.assertEqual(result,{"active":2,"profiles":[
                        {"slot":1,"nickname":"Registry","tag":"REG"},
                        {"slot":2,"nickname":"Alternate","tag":"ALT"}]})
                    session.query(NicknameRegistry).filter_by(user_id=uid).update({"game_tag":""})
                    session.query(Participant).filter_by(user_id=-uid).delete()
                    session.commit()
                    self.assertEqual(profile_list(SimpleNamespace(db=session),uid),
                        {"active":1,"profiles":[{"slot":1,"nickname":"Primary","tag":"MAIN"}]})
            finally:
                engine.dispose()

    def test_bad_role_and_slot_rejected(self):
        with self.assertRaises(ValueError):
            home_payload("owner", None, {}, {})
        with self.assertRaises(ValueError):
            capacity_card(3, {})
