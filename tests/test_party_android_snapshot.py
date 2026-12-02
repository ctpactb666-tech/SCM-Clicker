"""SCM Party Android home projection: no network or database needed."""
import unittest
from party_android_snapshot import capacity_card, home_payload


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

    def test_bad_role_and_slot_rejected(self):
        with self.assertRaises(ValueError):
            home_payload("owner", None, {}, {})
        with self.assertRaises(ValueError):
            capacity_card(3, {})
