"""SCM Clicker: fractional E tap economics and admin-only upgrade resets."""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import clicker_api as api


class FractionalTapAndUpgradeResetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="clicker-fractional-")
        self.addCleanup(self.tmp.cleanup)
        self.engine=create_engine("sqlite:///"+os.path.join(self.tmp.name,"clicker.db"),
                                  connect_args={"check_same_thread":False})
        self.addCleanup(self.engine.dispose)
        api.Base.metadata.create_all(self.engine)
        self.sessions=sessionmaker(bind=self.engine)
        self.patch_session=patch.object(api,"SessionLocal",self.sessions)
        self.patch_session.start()
        self.addCleanup(self.patch_session.stop)
        api._clicker_settings_cache["fetched_at"]=0.0
        api._clicker_settings_cache["data"]={}
        with self.sessions() as db:
            db.add(api.ClickerAccount(user_id=4001,display_name="Tester",
                  energy=1000,max_energy=1000,click_power=1.0,e_balance=40,
                  xp=120,level=1,tap_fraction=0.0,
                  lifetime_clicker_earned=5,auto_per_sec=0))
            db.add(api.ClickerSetting(key="tap_reward",value="0.5"))
            db.add(api.ClickerSetting(key="daily_e_cap_tap",value="0"))
            db.add(api.ClickerSetting(key="max_energy",value="1000"))
            db.commit()

    def request(self,data):
        return SimpleNamespace(json=AsyncMock(return_value=data))

    def test_roulette_hour_boost_survives_400_taps_and_state_refresh(self):
        import roulette_features as rf
        from models import Settings, BotUserBlock
        bot_engine=create_engine('sqlite:///'+self.tmp.name+'/boost.db')
        self.addCleanup(bot_engine.dispose)
        rf.RouletteInventory.__table__.create(bot_engine)
        Settings.__table__.create(bot_engine)
        BotUserBlock.__table__.create(bot_engine)
        bot_sessions=sessionmaker(bind=bot_engine)
        start=datetime(2026,11,3,10,0,0)
        class Clock(datetime):
            current=start
            @classmethod
            def utcnow(cls):
                return cls.current
        rf.BOOST_CACHE.clear()
        self.addCleanup(rf.BOOST_CACHE.clear)
        with bot_sessions() as db:
            rf.record_spin_inventory(db,4001,{'id':'boost_60','title':'x2 1 hour',
                                     'kind':'boost','amount':60},'hour-boost-test')
            db.commit()
            rid=db.query(rf.RouletteInventory.id).scalar()
        def test_account(db,uid,user):
            return db.query(api.ClickerAccount).filter_by(user_id=uid).one()
        with (patch.object(rf,'BotSession',bot_sessions),
              patch.object(rf,'datetime',Clock),
              patch.object(rf,'_principal',return_value=4001),
              patch.object(rf,'allowed',return_value=True),
              patch.object(api,'locked_transfer_balance'),
              patch.object(api,'auth',return_value=(4001,{'id':4001})),
              patch.object(api,'account',side_effect=test_account),
              patch.object(api,'regen'),patch.object(api,'log_action'),
              patch.object(api,'profile',return_value=None),
              patch.object(api,'get_role_info',return_value=(None,set())),
              patch.object(api,'hidden_staff_ids',return_value=set()),
              patch.object(api,'_bot_db',bot_sessions),
              patch.object(api,'dispatch_pending_tap_credits',return_value={'remaining':0})):
            self.assertEqual(rf.active_clicker_bonus_multiplier(4001),1.0)
            response=asyncio.run(rf.use_prize(self.request({'id':rid})))
            self.assertEqual(response.status,200,response.text)
            self.assertEqual(json.loads(response.text)['expires_at'],(start+timedelta(hours=1)).isoformat())
            for minutes in (5,59):
                Clock.current=start+timedelta(minutes=minutes)
                rf.BOOST_CACHE.clear()
                for _ in range(10):
                    result=json.loads(asyncio.run(api.click(self.request({'count':20}))).text)
                    self.assertEqual(result['gain'],20)
                with self.sessions() as db:
                    state=api.payload(db,4001)
                    self.assertEqual(state['tap_reward'],1.0)
                    self.assertEqual(state['tap_available'],1.0)
            with self.sessions() as db:
                self.assertEqual(db.query(api.ClickerTap.tap_count).all(),[(20,)]*20)
            # Warm the cache immediately before expiry; it must not extend x2.
            Clock.current=start+timedelta(seconds=3599)
            rf.BOOST_CACHE.clear()
            with patch.object(rf.time,'monotonic',return_value=100):
                self.assertEqual(rf.active_clicker_bonus_multiplier(4001),2.0)
            Clock.current=start+timedelta(hours=1)
            with patch.object(rf.time,'monotonic',return_value=101):
                self.assertEqual(rf.active_clicker_bonus_multiplier(4001),1.0)
            with bot_sessions() as db:
                prize=db.get(rf.RouletteInventory,rid)
                self.assertEqual(rf._inventory_dict(prize)['status'],'expired')
            replay=asyncio.run(rf.use_prize(self.request({'id':rid})))
            self.assertEqual(replay.status,409)
            with bot_sessions() as db:
                self.assertEqual(db.get(rf.RouletteInventory,rid).expires_at,start+timedelta(hours=1))
            result=json.loads(asyncio.run(api.click(self.request({'count':1}))).text)
            self.assertEqual(result['gain'],0.5)
            with self.sessions() as db:
                self.assertEqual(api.payload(db,4001)['tap_reward'],0.5)

    def test_two_half_e_taps_post_exactly_one_e_and_leave_no_fraction(self):
        def test_account(db,uid,user):
            return db.query(api.ClickerAccount).filter_by(user_id=uid).one()
        with (patch.object(api,"auth",return_value=(4001,{"id":4001})),
              patch.object(api,"account",side_effect=test_account),
              patch.object(api,"regen"), patch.object(api,"log_action"),
              patch.object(api,"dispatch_pending_tap_credits",
                           return_value={"remaining":0,"delivered":0})):
            responses=[]
            for i in range(2):
                response=asyncio.run(api.click(self.request({"count":1})))
                self.assertEqual(response.status,200,response.text)
                responses.append(json.loads(response.text))
        self.assertEqual([r["gain"] for r in responses],[0.5,0.5])
        self.assertEqual([r["credited"] for r in responses],[0,1])
        self.assertEqual(responses[0]["state"]["tap_reward"],0.5)
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(a.e_balance,41)
            self.assertEqual(a.tap_fraction,0.0)
            self.assertEqual(db.query(api.ClickerTapOutbox).filter_by(user_id=4001).count(),1)
            self.assertEqual(db.query(api.ClickerTap).filter_by(user_id=4001).count(),2)
            self.assertEqual(sum(x.gain for x in db.query(api.ClickerTap).all()),1.0)

    def test_decimal_01_ten_taps_sum_exactly_one_e(self):
        with self.sessions() as db:
            db.query(api.ClickerSetting).filter_by(key="tap_reward").one().value="0.1"
            db.commit()
        def test_account(db,uid,user):
            return db.query(api.ClickerAccount).filter_by(user_id=uid).one()
        with (patch.object(api,"auth",return_value=(4001,{"id":4001})),
              patch.object(api,"account",side_effect=test_account),
              patch.object(api,"regen"),patch.object(api,"log_action"),
              patch.object(api,"dispatch_pending_tap_credits",
                           return_value={"remaining":0,"delivered":0})):
            result=asyncio.run(api.click(self.request({"count":10})))
        self.assertEqual(result.status,200,result.text)
        body=json.loads(result.text)
        self.assertEqual(body["gain"],1.0)
        self.assertEqual(body["credited"],1)

    def test_admin_setting_changes_reward_for_existing_player(self):
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(api.effective_tap_reward(db,a),0.5)
            setting=db.query(api.ClickerSetting).filter_by(key="tap_reward").one()
            setting.value="0.25"
            db.commit()
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(api.effective_tap_reward(db,a),0.25)

    def test_purchased_click_upgrades_add_to_global_fractional_rate(self):
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.click_power=3.0
            db.add(api.ClickerUpgrade(user_id=4001,kind="click",level=2))
            db.commit()
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            # With no configured catalog, the upgrade uses the current
            # base reward: 0.5 + (2 levels x 0.5) = 1.5 E.
            self.assertEqual(api.effective_tap_reward(db,a),1.5)
            self.assertEqual(api.effective_tap_reward(db,a,2),3.0)

    def test_half_base_plus_half_upgrade_is_exactly_one_e_per_tap(self):
        """Regression: no implicit +1 E from owning upgrade level 1."""
        with self.sessions() as db:
            db.add(api.ClickerUpgradeCatalog(
                kind='click',title='Сила клика',base_price=100,value=1,
                value_decimal='0.5',description='+0,5 Е за тап',active=True))
            db.add(api.ClickerUpgrade(user_id=4001,kind='click',level=1))
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.click_power=1.5
            db.commit()
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(api.effective_tap_reward(db,a),1.0)
            self.assertEqual(api.effective_tap_reward(db,a,2),2.0)
        def test_account(db,uid,user):
            return db.query(api.ClickerAccount).filter_by(user_id=uid).one()
        with (patch.object(api,'auth',return_value=(4001,{'id':4001})),
              patch.object(api,'account',side_effect=test_account),
              patch.object(api,'regen'),patch.object(api,'log_action'),
              patch.object(api,'dispatch_pending_tap_credits',
                           return_value={'remaining':0,'delivered':0})):
            response=asyncio.run(api.click(self.request({'count':1})))
        self.assertEqual(response.status,200,response.text)
        payload=json.loads(response.text)
        self.assertEqual(payload['gain'],1.0)
        self.assertEqual(payload['credited'],1)
        self.assertEqual(payload['state']['tap_reward'],1.0)

    def test_untouched_legacy_plus_one_inherits_the_saved_base_rate(self):
        """User regression: base 0.5 + untouched Clicker level = 1.0, not 1.5."""
        with self.sessions() as db:
            legacy=api.ClickerUpgradeCatalog(
                kind='click',title='Сила клика',base_price=2300,
                value=1,description='+1 E за тап',active=True)
            db.add(legacy)
            db.add(api.ClickerUpgrade(user_id=4001,kind='click',level=1))
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.click_power=2.0  # historical cache must not add its +1.
            db.commit()
            self.assertTrue(api.click_catalog_inherits_base(legacy))
            self.assertEqual(api.catalog_upgrade_effect(db,legacy),0.5)
            self.assertEqual(api.purchased_upgrade_effect(db,4001,'click'),0.5)
            self.assertEqual(api.effective_tap_reward(db,a),1.0)
            _,value=api.resolve_upgrade_level(db,legacy,1)
            self.assertEqual(value,0.5)
            row=db.query(api.ClickerSetting).filter_by(key='tap_reward').one()
            row.value='0.25'
            db.commit()
            self.assertEqual(api.effective_tap_reward(db,a),0.5)
            # Once configured explicitly, even +1 must remain +1.
            legacy.value_decimal='1.0'
            db.commit()
            self.assertFalse(api.click_catalog_inherits_base(legacy))
            self.assertEqual(api.effective_tap_reward(db,a),1.25)

    def test_purchase_preview_and_admin_panel_agree_on_inherited_half_bonus(self):
        with self.sessions() as db:
            db.add(api.ClickerUpgradeCatalog(
                kind='click',title='Сила клика',base_price=100,
                value=1,description='+1 E за тап',active=True))
            db.commit()
        with (patch.object(api,'auth',return_value=(4001,{'id':4001})),
              patch.object(api,'reconcile_bot_purchases',return_value=0),
              patch.object(api,'regen'),
              patch.object(api,'account',side_effect=lambda db,uid,u:
                           db.query(api.ClickerAccount).filter_by(user_id=uid).one())):
            result=asyncio.run(api.upgrades(self.request({})))
        self.assertEqual(result.status,200,result.text)
        click=[x for x in json.loads(result.text)['upgrades'] if x['key']=='click'][0]
        self.assertEqual(click['value'],0.5)
        self.assertEqual(click['next_tap_reward_base'],1.0)
        self.assertTrue(click['inherits_base'])
        with (patch.object(api,'admin_guard',return_value=(999,{})),
              patch.object(api,'has_perm',return_value=True)):
            result=asyncio.run(api.admin_upgrades(self.request({})))
        self.assertEqual(result.status,200,result.text)
        catalog=[x for x in json.loads(result.text)['upgrades'] if x['kind']=='click'][0]
        self.assertEqual(catalog['value'],0.5)
        self.assertTrue(catalog['inherits_base'])

    def test_legacy_default_does_not_override_explicit_level_effect(self):
        with self.sessions() as db:
            db.add(api.ClickerUpgradeCatalog(
                kind='click',title='Сила клика',base_price=2300,
                value=1,description='+1 E за тап',active=True))
            db.add(api.ClickerUpgradeLevel(
                kind='click',level=1,price=10,value=1,value_decimal='0.3'))
            db.add(api.ClickerUpgrade(user_id=4001,kind='click',level=1))
            db.commit()
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(api.effective_tap_reward(db,a),0.8)
            catalog=db.query(api.ClickerUpgradeCatalog).filter_by(kind='click').one()
            self.assertEqual(api.resolve_upgrade_level(db,catalog,0),(10,0.3))

    def test_each_level_uses_its_own_effect_and_live_admin_changes(self):
        with self.sessions() as db:
            db.add(api.ClickerUpgradeCatalog(
                kind='click',title='Клик',base_price=100,value=1,
                value_decimal='0.5',active=True))
            db.add(api.ClickerUpgradeLevel(
                kind='click',level=2,price=200,value=1,value_decimal='0.25'))
            db.add(api.ClickerUpgrade(user_id=4001,kind='click',level=2))
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            # Legacy integer upgrades must not contribute extra hidden power.
            a.click_power=3
            db.commit()
            self.assertEqual(api.purchased_upgrade_effect(db,4001,'click'),0.75)
            self.assertEqual(api.effective_tap_reward(db,a),1.25)
            catalog=db.query(api.ClickerUpgradeCatalog).filter_by(kind='click').one()
            catalog.value_decimal='0.2'
            db.commit()
            self.assertEqual(api.effective_tap_reward(db,a),0.95)

    def test_admin_saves_fractional_catalog_and_individual_level(self):
        with self.sessions() as db:
            db.add(api.ClickerUpgradeCatalog(kind='click',title='Клик',
                   base_price=100,value=1,active=True))
            db.commit()
            catalog_id=db.query(api.ClickerUpgradeCatalog).filter_by(kind='click').one().id
        with (patch.object(api,'admin_guard',return_value=(999,{})),
              patch.object(api,'has_perm',return_value=True)):
            catalog=asyncio.run(api.admin_upgrade_save(self.request({
                'id':catalog_id,'kind':'click','title':'Клик',
                'base_price':100,'value':'0,5','description':'+0,5 Е'})))
            level=asyncio.run(api.admin_upgrade_level_save(self.request({
                'kind':'click','level':2,'price':150,'value':0.25})))
            bad=asyncio.run(api.admin_upgrade_level_save(self.request({
                'kind':'auto','level':1,'price':150,'value':0.5})))
            self.assertEqual((catalog.status,level.status,bad.status),(200,200,400))
            with self.sessions() as db:
                c=db.query(api.ClickerUpgradeCatalog).filter_by(kind='click').one()
                row=db.query(api.ClickerUpgradeLevel).filter_by(kind='click',level=2).one()
                self.assertEqual((c.value,c.value_decimal),(1,'0.5'))
                self.assertEqual((row.value,row.value_decimal),(1,'0.25'))
                self.assertEqual(api.resolve_upgrade_level(db,c,0),(100,0.5))
                self.assertEqual(api.resolve_upgrade_level(db,c,1),(150,0.25))

    def test_existing_sqlite_catalog_and_levels_are_extended_without_data_loss(self):
        from sqlalchemy import text, inspect
        legacy=create_engine("sqlite:///"+os.path.join(self.tmp.name,"legacy.sqlite3"))
        self.addCleanup(legacy.dispose)
        with legacy.begin() as conn:
            conn.execute(text("""
                CREATE TABLE clicker_upgrade_catalog(
                    id INTEGER PRIMARY KEY,kind VARCHAR(30) UNIQUE NOT NULL,
                    title VARCHAR(120) NOT NULL,base_price INTEGER NOT NULL,
                    value INTEGER NOT NULL,description VARCHAR(255),active BOOLEAN)
            """))
            conn.execute(text("""
                CREATE TABLE clicker_upgrade_levels(
                    id INTEGER PRIMARY KEY,kind VARCHAR(30) NOT NULL,
                    level INTEGER NOT NULL,price INTEGER NOT NULL,value INTEGER NOT NULL)
            """))
            conn.execute(text("""
                INSERT INTO clicker_upgrade_catalog VALUES
                (1,'click','Old Click',100,1,'legacy',1)
            """))
            conn.execute(text("""
                INSERT INTO clicker_upgrade_levels VALUES(1,'click',1,200,1)
            """))
        with patch.object(api,'engine',legacy):
            api.ensure_columns()
        with legacy.connect() as conn:
            self.assertIn('value_decimal',
                {x['name'] for x in inspect(legacy).get_columns('clicker_upgrade_catalog')})
            self.assertIn('value_decimal',
                {x['name'] for x in inspect(legacy).get_columns('clicker_upgrade_levels')})
            self.assertEqual(conn.execute(text(
                "SELECT value FROM clicker_upgrade_catalog WHERE id=1")).scalar(),1)
            self.assertEqual(conn.execute(text(
                "SELECT value FROM clicker_upgrade_levels WHERE id=1")).scalar(),1)

    def test_offline_auto_award_survives_reload_without_duplicate_credit(self):
        import roulette_features as rf
        start=datetime(2026,11,3,10)
        class Clock(datetime):
            @classmethod
            def utcnow(cls):
                return start+timedelta(seconds=61)
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.energy=a.max_energy=2
            a.auto_per_sec=1
            a.last_energy_at=a.last_income_at=start
            db.commit()
        with patch.object(api,'datetime',Clock),patch.object(rf,'clicker_boost_periods',return_value=[]):
            for _ in range(2):
                with self.sessions() as db:
                    a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
                    api.regen(db,a)
                    db.commit()
                    self.assertEqual(a.auto_taps_total,61)
                    self.assertEqual(a.auto_taps_today,61)
                    self.assertEqual(a.energy,2)
                    self.assertEqual(a.e_balance,70)
                    self.assertEqual(a.tap_fraction,.5)
                    self.assertEqual(api.game_earned(a),35.5)
                    awards=db.query(api.ClickerTapOutbox).all()
                    self.assertEqual([(x.amount,x.reason) for x in awards],[(30,'clicker_auto_credit')])

    def test_auto_tap_crossing_level_threshold_is_persisted_once(self):
        import roulette_features as rf
        start=datetime(2026,11,3,10)
        class Clock(datetime):
            @classmethod
            def utcnow(cls): return start+timedelta(seconds=1)
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.xp=4999.5;a.level=1;a.auto_per_sec=1
            a.last_income_at=a.last_energy_at=start
            db.commit()
        with patch.object(api,'datetime',Clock),patch.object(rf,'clicker_boost_periods',return_value=[]):
            for _ in range(2):
                with self.sessions() as db:
                    a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
                    api.regen(db,a);db.commit()
                    self.assertEqual((a.level,a.xp,a.auto_taps_total),(2,0,1))

    def test_manual_fractional_tap_crosses_level_boundary(self):
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.xp=4999.5;a.level=1;db.commit()
        def test_account(db,uid,user):return db.query(api.ClickerAccount).filter_by(user_id=uid).one()
        with (patch.object(api,'auth',return_value=(4001,{'id':4001})),
              patch.object(api,'account',side_effect=test_account),patch.object(api,'regen'),
              patch.object(api,'log_action'),patch.object(api,'dispatch_pending_tap_credits',return_value={'remaining':0})):
            response=asyncio.run(api.click(self.request({'count':1})))
        self.assertEqual(response.status,200,response.text)
        state=json.loads(response.text)['state']
        self.assertEqual((state['level'],state['xp'],state['xp_next']),(2,0,10000))
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual((a.level,a.xp),(2,0))

    def test_profile_repairs_previously_unapplied_levels_without_extra_credit(self):
        from models import Settings
        bot_engine=create_engine('sqlite:///'+self.tmp.name+'/profile-bot.db')
        self.addCleanup(bot_engine.dispose)
        Settings.__table__.create(bot_engine)
        bot_sessions=sessionmaker(bind=bot_engine)
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.xp=15000.5;a.level=1;db.commit()
        def test_account(db,uid,user):return db.query(api.ClickerAccount).filter_by(user_id=uid).one()
        with (patch.object(api,'account',side_effect=test_account),patch.object(api,'regen'),
              patch.object(api,'profile',return_value=None),patch.object(api,'get_role_info',return_value=(None,set())),
              patch.object(api,'is_super_admin',return_value=False),patch.object(api,'_bot_db',bot_sessions),
              patch.object(api,'current_tap_reward',return_value=.5)):
            with self.sessions() as db:
                state=api.payload(db,4001)
                self.assertEqual((state['level'],state['xp'],state['xp_next']),(3,.5,15000))
                self.assertEqual(state['e'],40)
            with self.sessions() as db:
                state=api.payload(db,4001)
                self.assertEqual((state['level'],state['xp']),(3,.5))

    def test_auto_upgrade_uses_configured_tap_rate_not_level_count(self):
        with self.sessions() as db:
            db.add(api.ClickerUpgradeCatalog(kind='auto',title='Авто',
                   base_price=100,value=3,active=True))
            db.add(api.ClickerUpgrade(user_id=4001,kind='auto',level=1))
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.auto_per_sec=1
            a.last_income_at=datetime.utcnow()-timedelta(minutes=2)
            a.last_energy_at=a.last_income_at
            db.commit()
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            api.regen(db,a)
            self.assertEqual(a.auto_earned_today,60)
            self.assertEqual(a.auto_per_sec,1)
            self.assertEqual(a.energy,1000)
            events=db.query(api.ClickerTapOutbox).filter_by(
                user_id=4001,reason='clicker_auto_credit').all()
            self.assertEqual([e.amount for e in events],[60])

    def test_reset_one_or_all_upgrades_preserves_balance_and_earning_history(self):
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.click_power=3
            a.max_energy=1200
            a.energy=1100
            a.auto_per_sec=2
            a.multiplier=3
            a.multiplier_expires_at=datetime.utcnow()+timedelta(hours=1)
            for kind in api.CLICKER_RESETTABLE_UPGRADES:
                db.add(api.ClickerUpgrade(user_id=4001,kind=kind,level=2))
            db.commit()
        with self.sessions() as db:
            api.reset_clicker_upgrades_for_user(db,4001,'click')
            db.commit()
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(a.click_power,1)
            self.assertEqual(a.auto_per_sec,2)
            self.assertEqual(db.query(api.ClickerUpgrade).filter_by(user_id=4001).count(),3)
            api.reset_clicker_upgrades_for_user(db,4001,'all')
            db.commit()
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            self.assertEqual(db.query(api.ClickerUpgrade).filter_by(user_id=4001).count(),0)
            self.assertEqual(a.max_energy,1000)
            self.assertEqual(a.energy,1000)
            self.assertEqual(a.auto_per_sec,0)
            self.assertEqual(a.multiplier,1)
            self.assertIsNone(a.multiplier_expires_at)
            self.assertEqual((a.e_balance,a.xp,a.lifetime_clicker_earned),(40,120,5))

    def test_regular_user_cannot_reset_even_their_own_upgrades(self):
        with (patch.object(api,"admin_guard",return_value=(4001,{})),
              patch.object(api,"has_perm",return_value=False),
              patch.object(api,"log_action") as logs):
            response=asyncio.run(api.admin_user_reset_upgrades(
                self.request({"user_id":4001,"kind":"all"})))
        self.assertEqual(response.status,403)
        logs.assert_not_called()

    def test_admin_can_reset_own_upgrades_and_has_audit_trail(self):
        with self.sessions() as db:
            a=db.query(api.ClickerAccount).filter_by(user_id=4001).one()
            a.click_power=2
            db.add(api.ClickerUpgrade(user_id=4001,kind="click",level=1))
            db.commit()
        with (patch.object(api,"admin_guard",return_value=(4001,{})),
              patch.object(api,"has_perm",return_value=True),
              patch.object(api,"log_action") as audit):
            result=asyncio.run(api.admin_user_reset_upgrades(
                self.request({"user_id":4001,"kind":"all"})))
        self.assertEqual(result.status,200,result.text)
        audit.assert_called_once()
        with self.sessions() as db:
            self.assertEqual(db.query(api.ClickerUpgrade).filter_by(user_id=4001).count(),0)

    def test_fractional_admin_setting_accepts_comma_and_rejects_invalid(self):
        with (patch.object(api,"admin_guard",return_value=(77,{})),
              patch.object(api,"has_perm",return_value=True)):
            accepted=asyncio.run(api.admin_settings_save(
                self.request({"settings":{"tap_reward":"0,5"}})))
            self.assertEqual(accepted.status,200,accepted.text)
            with self.sessions() as db:
                self.assertEqual(db.query(api.ClickerSetting).filter_by(key="tap_reward").one().value,"0.5")
            for bad in ("nan","inf","0","-1","0.123","a", "10000"):
                res=asyncio.run(api.admin_settings_save(self.request({"settings":{"tap_reward":bad}})))
                self.assertEqual(res.status,400,(bad,res.text))
            with self.sessions() as db:
                self.assertEqual(db.query(api.ClickerSetting).filter_by(key="tap_reward").one().value,"0.5")

    def test_reset_invalid_kind_does_not_change_account(self):
        with self.sessions() as db:
            with self.assertRaises(ValueError):
                api.reset_clicker_upgrades_for_user(db,4001,'balance')
            self.assertEqual(db.query(api.ClickerAccount).filter_by(user_id=4001).one().e_balance,40)


if __name__ == "__main__":
    unittest.main()
