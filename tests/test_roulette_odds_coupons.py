"""Regression: exact roulette odds, rarity, URL validation and coupon snapshots."""
import copy
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from roulette import (
    DEFAULT, RouletteBase, choose_prize, prize_ticket_weights,
    validate_config, wheel_summary,
)
from roulette_features import (
    RouletteInventory, RoulettePrizeDetails, record_spin_inventory,
    _inventory_dict,
)


class RouletteOddsCouponTests(unittest.TestCase):
    def test_fractional_chance_accepts_dot_comma_and_survives_roundtrip(self):
        import json
        for value in (0.1, "0.1", "0,1"):
            cfg = copy.deepcopy(DEFAULT)
            cfg["prizes"][0]["chance_percent"] = value
            valid = validate_config(json.loads(json.dumps(validate_config(cfg))))
            tickets = prize_ticket_weights(valid)
            self.assertEqual(tickets[0], 1000)
            self.assertEqual(sum(tickets), 1000000)
            self.assertEqual(wheel_summary(valid)[0]["chance"], 0.1)
            with patch("roulette.secrets.randbelow", return_value=999):
                self.assertEqual(choose_prize(valid)["id"], cfg["prizes"][0]["id"])
            with patch("roulette.secrets.randbelow", return_value=1000):
                self.assertNotEqual(choose_prize(valid)["id"], cfg["prizes"][0]["id"])

    def test_fractional_chance_all_prize_types_and_invalid_values(self):
        for kind in ("e", "free", "gift", "boost", "pass", "coupon"):
            cfg = copy.deepcopy(DEFAULT)
            cfg["prizes"][0].update(kind=kind, chance_percent=0.1,
                amount=cfg["min_e"] if kind=="e" else 0 if kind in ("gift", "coupon") else 1,
                coupon_code="CODE" if kind=="coupon" else "")
            self.assertEqual(prize_ticket_weights(validate_config(cfg))[0], 1000)
        for value in (0, -0.1, 0.01, 50.1, True, "NaN", "Infinity", "bad"):
            cfg = copy.deepcopy(DEFAULT)
            cfg["prizes"][0]["chance_percent"] = value
            with self.assertRaises(ValueError):
                validate_config(cfg)

    def test_wallet_read_uses_same_chat_scope_as_core_ledger(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from roulette import _wallet_read

        db = MagicMock()
        query = db.query.return_value
        query.filter.return_value = query
        query.scalar.return_value = 177
        with patch("clicker_api.core_chat_id", return_value=-1001234) as chat:
            self.assertEqual(_wallet_read(db, 1234), 177)
        chat.assert_called_once_with(db)
        self.assertEqual(query.filter.call_count, 2)

    def test_state_endpoint_reads_wallet_without_500(self):
        import asyncio
        import json
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from roulette import get_state

        db = MagicMock()
        db.__enter__.return_value = db
        db.get.return_value = None
        db.query.return_value.filter.return_value.count.return_value = 0
        # wallet lookup can use a distinct SQLAlchemy query from spin count
        query = db.query.return_value
        query.filter.return_value = query
        query.count.return_value = 0
        query.scalar.return_value = 250
        # No bank commission policy is configured in this isolated mocked DB.
        query.filter_by.return_value.scalar.return_value = None
        with (patch("roulette.BotSession", return_value=db),
              patch("roulette._principal", return_value=1234),
              patch("roulette.allowed", return_value=True),
              patch("roulette.public_enabled", return_value=False),
              patch("roulette.is_admin", return_value=True),
              patch("roulette.is_super", return_value=True),
              patch("roulette.current_config", return_value=copy.deepcopy(DEFAULT)),
              patch("roulette._history", return_value=[]),
              patch("clicker_api.core_chat_id", return_value=-1001234)):
            response = asyncio.run(get_state(SimpleNamespace()))
        self.assertEqual(response.status, 200)
        payload = json.loads(response.text)
        self.assertEqual(payload["balance_e"], 250)
        self.assertEqual(len(payload["config"]["prizes"]), len(DEFAULT["prizes"]))

    def test_fixed_percent_is_exact_and_old_weights_share_remainder(self):
        cfg = copy.deepcopy(DEFAULT)
        cfg["prizes"][0]["chance_percent"] = 2
        cfg["prizes"][0]["rarity"] = "legendary"
        valid = validate_config(cfg)
        tickets = prize_ticket_weights(valid)
        self.assertEqual(tickets[0], 20_000)
        self.assertEqual(sum(tickets), 1_000_000)
        self.assertEqual(wheel_summary(valid)[0]["chance"], 2)
        with patch("roulette.secrets.randbelow", return_value=19_999):
            self.assertEqual(choose_prize(valid)["id"], cfg["prizes"][0]["id"])
        with patch("roulette.secrets.randbelow", return_value=20_000):
            self.assertNotEqual(choose_prize(valid)["id"], cfg["prizes"][0]["id"])

    def test_one_percent_zero_weight_remains_drawable(self):
        cfg = copy.deepcopy(DEFAULT)
        rare = next(p for p in cfg["prizes"] if p["kind"] == "gift")
        rare.update(chance_percent=1, weight=0, rarity="rare")
        valid = validate_config(cfg)
        self.assertEqual(sum(prize_ticket_weights(valid)), 1_000_000)
        self.assertEqual(next(p for p in wheel_summary(valid) if p["id"] == rare["id"])["chance"], 1)

    def test_invalid_totals_and_percent_boundaries(self):
        cfg = copy.deepcopy(DEFAULT)
        cfg["prizes"][0]["chance_percent"] = 51
        with self.assertRaises(ValueError):
            validate_config(cfg)
        cfg["prizes"][0]["chance_percent"] = 50
        cfg["prizes"][1]["chance_percent"] = 50
        cfg["prizes"][2]["chance_percent"] = 1
        with self.assertRaises(ValueError):
            validate_config(cfg)
        cfg["prizes"][2]["chance_percent"] = None
        with self.assertRaises(ValueError):
            validate_config(cfg)

    def test_coupon_requires_code_or_https_url(self):
        cfg = copy.deepcopy(DEFAULT)
        coupon = cfg["prizes"][-1]
        coupon.update(kind="coupon", amount=0, active=True, rarity="legendary",
                      coupon_code="SCM-GOLD", url="https://example.org/redeem",
                      chance_percent=1, weight=0)
        valid = validate_config(cfg)
        self.assertEqual(valid["prizes"][-1]["coupon_code"], "SCM-GOLD")
        public = wheel_summary(valid)
        self.assertNotIn("coupon_code", public[-1])
        self.assertNotIn("url", public[-1])
        coupon["url"] = "javascript:alert(1)"
        with self.assertRaises(ValueError):
            validate_config(cfg)
        coupon["url"] = ""
        coupon["coupon_code"] = ""
        with self.assertRaises(ValueError):
            validate_config(cfg)

    def test_coupon_link_snapshot_is_immutable(self):
        engine = create_engine("sqlite:///:memory:")
        RouletteBase.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            prize = {"id": "welcome_coupon", "title": "VIP купон", "kind": "coupon",
                     "amount": 0, "url": "https://example.org/vip", "coupon_code": "VIP-ONE"}
            record_spin_inventory(db, 1234, prize, "request_coupons_123456789")
            db.commit()
            item = db.query(RouletteInventory).one()
            details = db.query(RoulettePrizeDetails).one()
            prize["url"] = "https://example.org/changed"
            stored = _inventory_dict(item, details)
            self.assertEqual(stored["url"], "https://example.org/vip")
            self.assertEqual(stored["coupon_code"], "VIP-ONE")
            self.assertEqual(stored["status"], "active")
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()

