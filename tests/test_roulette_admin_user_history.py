"""Admin winner grouping, identity search and per-user prize isolation."""
import unittest
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, Participant
from roulette import RouletteBase, RouletteSpin
from roulette_features import admin_history_data


class AdminUserHistoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        RouletteBase.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.db.add_all([
            Participant(user_id=806156388, name="Мария", game_nickname="Gold"),
            Participant(user_id=778982217, name="Иван"),
        ])
        for uid, key, title, kind in [
            (806156388, "a", "Бесплатный пропуск гостя", "pass"),
            (806156388, "b", "50 Е", "e"),
            (778982217, "c", "Бесплатный пропуск гостя", "pass"),
            (999999999, "d", "Секретный подарок", "gift"),
        ]:
            self.db.add(RouletteSpin(user_id=uid, request_key=key, prize_id=key,
                                    prize_title=title, prize_kind=kind, amount=1, price_e=100))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_grouped_users_include_name_id_and_count_once(self):
        rows = admin_history_data(self.db, view="users")["users"]
        self.assertEqual(len(rows), 3)
        maria = next(x for x in rows if x["user_id"] == 806156388)
        self.assertEqual((maria["name"], maria["wins"]), ("Мария", 2))
        self.assertEqual(rows[0]["name"], "Пользователь")

    def test_search_id_russian_name_and_game_nick(self):
        for query in ("806156388", "мария", "МАРИЯ", "gold"):
            rows = admin_history_data(self.db, view="users", search=query)["users"]
            self.assertEqual([x["user_id"] for x in rows], [806156388])
        self.assertEqual(admin_history_data(self.db, view="users", search="%")["users"], [])

    def test_prize_filter_stays_with_selected_user(self):
        data = admin_history_data(self.db, user_id=806156388, prize="ПРОПУСК")
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["user_id"], 806156388)
        self.assertEqual(admin_history_data(self.db, user_id=806156388, prize="подарок")["items"], [])

    def test_pagination_has_no_duplicates_and_search_can_be_empty(self):
        for i in range(52):
            self.db.add(RouletteSpin(user_id=806156388, request_key=str(i), prize_id="e",
                                    prize_title=str(i), prize_kind="e", amount=i, price_e=0))
        self.db.commit()
        first = admin_history_data(self.db, user_id=806156388)
        last = admin_history_data(self.db, user_id=806156388, offset=50)
        self.assertTrue(first["has_more"])
        self.assertFalse(last["has_more"])
        self.assertEqual(len(first["items"])+len(last["items"]), 54)

    def test_admin_history_endpoint_rejects_nonroot_and_bad_user_id(self):
        import roulette_features as features
        response = lambda data, status=200: SimpleNamespace(data=data, status=status)
        with (patch.dict(sys.modules, {"clicker_api": SimpleNamespace(j=response)}),
              patch.object(features, "_principal", return_value=123),
              patch.object(features, "BotSession", return_value=self.db),
              patch.object(features, "is_super", return_value=False)):
            result = asyncio.run(features.admin_history(SimpleNamespace(query={"view": "users"})))
            self.assertEqual(result.status, 403)
        with (patch.dict(sys.modules, {"clicker_api": SimpleNamespace(j=response)}),
              patch.object(features, "_principal", return_value=123),
              patch.object(features, "BotSession", return_value=self.db),
              patch.object(features, "is_super", return_value=True)):
            result = asyncio.run(features.admin_history(SimpleNamespace(query={"user_id": "bad"})))
            self.assertEqual(result.status, 400)


if __name__ == "__main__":
    unittest.main()
