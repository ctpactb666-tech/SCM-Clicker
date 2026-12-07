"""Roulette requires a game nickname and tag registered to the signed Telegram ID.

Uses in-memory SQLite only; never connects to Bothost or production data.
"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import roulette
import roulette_features
from models import Participant, NicknameRegistry, Settings, BotUserBlock
from roulette import RouletteBase, RouletteSpin, RouletteAllowance, registered_for_roulette
from party_android_recovery_barrier import BARRIERS, freeze_writes


ROOT = Path(__file__).resolve().parent.parent


class RouletteRegisteredPlayerTests(TestCase):
    UID = 972001231

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        for table in (
            Participant.__table__, NicknameRegistry.__table__, Settings.__table__, BotUserBlock.__table__
        ):
            table.create(self.engine)
        RouletteBase.metadata.create_all(self.engine)
        BARRIERS.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as db:
            db.add(Settings(key="scm_roulette_public_enabled", value="1"))
            db.commit()

    def tearDown(self):
        self.engine.dispose()

    def test_registration_requires_both_game_fields(self):
        with self.sessions() as db:
            self.assertFalse(registered_for_roulette(db,self.UID))
            db.add(Participant(user_id=self.UID,name="Guest",game_nickname="",game_tag=""))
            db.commit()
            self.assertFalse(registered_for_roulette(db,self.UID))
            row=db.query(Participant).filter_by(user_id=self.UID).one()
            row.game_nickname="NoTag"
            db.commit()
            self.assertFalse(registered_for_roulette(db,self.UID))
            row.game_tag="Tag123"
            db.commit()
            self.assertTrue(registered_for_roulette(db,self.UID))

    def test_topic_registry_is_source_even_when_legacy_participant_absent(self):
        with self.sessions() as db:
            db.add(NicknameRegistry(user_id=self.UID,name="Test",
                                    game_nickname="Игрок",game_tag="T123"))
            db.commit()
            self.assertTrue(registered_for_roulette(db,self.UID))

    def test_spin_rejects_unregistered_before_debit(self):
        request=SimpleNamespace(json=self.request_data)
        with patch.object(roulette,"BotSession",self.sessions), \
             patch.object(roulette,"_principal",return_value=self.UID), \
             patch("clicker_api.locked_transfer_balance",return_value=1000) as lock, \
             patch("clicker_api.core_delta") as delta:
            resp=asyncio.run(roulette.spin(request))
        self.assertEqual(resp.status,403)
        data=json.loads(resp.text)
        self.assertTrue(data["registration_required"])
        self.assertIn("Ники и теги",data["error"])
        self.assertIn("+ник ВашНик тег ВашТег",data["error"])
        self.assertTrue(lock.called)
        delta.assert_not_called()
        with self.sessions() as db:
            self.assertEqual(db.query(RouletteSpin).count(),0)

    def test_spin_rechecks_sanction_after_wallet_lock(self):
        with self.sessions() as db:
            db.add(Participant(user_id=self.UID,name="Guest",game_nickname="Player",game_tag="Tag"))
            db.add(Settings(key=f"manual_sanction_pending:{self.UID}",value="1"))
            db.commit()
        request=SimpleNamespace(json=self.request_data)
        with patch.object(roulette,"BotSession",self.sessions), \
             patch.object(roulette,"_principal",return_value=self.UID), \
             patch("clicker_api.locked_transfer_balance",return_value=1000), \
             patch("clicker_api.core_delta") as delta:
            self.assertEqual(asyncio.run(roulette.spin(request)).status,403)
        delta.assert_not_called()
        with self.sessions() as db:
            self.assertEqual(db.query(RouletteSpin).count(),0)

    def test_frozen_registered_player_cannot_spin(self):
        with self.sessions() as db:
            db.add(Participant(user_id=self.UID,name='Player',game_nickname='Player',game_tag='Tag'))
            db.commit()
        with self.engine.begin() as conn:
            freeze_writes(conn,'a'*32,self.UID,self.UID+1)
        request=SimpleNamespace(json=self.request_data)
        with patch.object(roulette,'BotSession',self.sessions), \
             patch.object(roulette,'_principal',return_value=self.UID), \
             patch('clicker_api.core_delta') as delta:
            response=asyncio.run(roulette.spin(request))
        self.assertEqual(response.status,409)
        delta.assert_not_called()
        with self.sessions() as db:
            self.assertEqual(db.query(RouletteSpin).count(),0)

    async def request_data(self):
        return {"request_key":"registration_gate_test_key"}

    def test_claim_rejects_unregistered_without_granting_reward(self):
        request=SimpleNamespace(json=self.claim_data)
        with patch.object(roulette_features,"BotSession",self.sessions), \
             patch.object(roulette_features,"_principal",return_value=self.UID), \
             patch("clicker_api.core_delta") as delta:
            resp=asyncio.run(roulette_features.claim_task(request))
        self.assertEqual(resp.status,403)
        self.assertTrue(json.loads(resp.text)["registration_required"])
        delta.assert_not_called()
        with self.sessions() as db:
            self.assertEqual(db.query(RouletteAllowance).count(),0)

    async def claim_data(self):
        return {"task_id":"visit_bot"}

    def test_frontend_shows_registration_not_unexplained_http_403(self):
        html=(ROOT/"roulette.html").read_text(encoding="utf-8")
        js=(ROOT/"roulette.js").read_text(encoding="utf-8")
        css=(ROOT/"roulette.css").read_text(encoding="utf-8")
        self.assertIn('id="registrationOverlay"',html)
        self.assertIn("+ник ВашНик тег ВашТег",html)
        self.assertIn('id="registrationCheck"',html)
        self.assertIn('id="registrationBot"',html)
        self.assertIn('id="registrationLater"',html)
        self.assertIn("if(!state.registered){showRegistrationGuide();return}",js)
        self.assertIn("if(!state||!state.registered){showRegistrationGuide();return}",js)
        self.assertIn("pendingTaskClaims.has(id)",js)
        self.assertIn("if(e.status===409)await loadTasks()",js)
        self.assertIn("#registrationOverlay .registration-popup",css)

    def test_configured_daily_limit_remains_server_defined(self):
        html=(ROOT/"roulette.html").read_text(encoding="utf-8")
        js=(ROOT/"roulette.js").read_text(encoding="utf-8")
        server=(ROOT/"roulette.py").read_text(encoding="utf-8")
        self.assertIn("$('rulesDailyLimit').textContent=fmt(state.config.daily_spin_limit)",js)
        self.assertIn('today >= conf["daily_spin_limit"]',server)
        self.assertIn('Достигнут дневной лимит вращений',server)
        self.assertIn('id="rulesDailyLimit"',html)


if __name__=="__main__":
    import unittest
    unittest.main()
