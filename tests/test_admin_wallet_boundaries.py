"""Administrative authorization and financial regression tests."""
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, Settings, PlusPoint
import database
import utils

class AdminWalletTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine=create_engine("sqlite:///"+tmp.name+"/test.db")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions=sessionmaker(bind=engine)
        p=patch.object(database,"SessionLocal",self.sessions)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(utils.invalidate_dynamic_admin_cache)
        utils.invalidate_dynamic_admin_cache()

    def test_role_change_is_visible_despite_old_settings_cache(self):
        uid=33333333
        with database.Database() as db:
            db.set_setting("dynamic_admin_ids",str(uid))
            self.assertIn(uid,utils._get_dynamic_admin_ids_cached())
            db.set_setting("dynamic_admin_ids","")
            self.assertNotIn(uid,utils._get_dynamic_admin_ids_cached())

    def test_direct_send_never_overdraws_wallet(self):
        with database.Database() as db:
            db.db.add(PlusPoint(chat_id=-100,giver_id=1,receiver_id=11,amount=10))
            db.db.commit()
            with self.assertRaises(ValueError):
                db.admin_direct_send_points(-100,11,12,11)
            db.admin_direct_send_points(-100,11,12,10)
            self.assertEqual(db.get_user_plus_total(-100,11),0)
            self.assertEqual(db.get_user_plus_total(-100,12),10)

    def test_pending_sanction_blocks_salary(self):
        with database.Database() as db:
            db.db.add(Settings(key="manual_sanction_pending:11",value="1"))
            db.db.commit()
            with self.assertRaises(ValueError):
                db.pay_salary(-100,11,100)
            self.assertEqual(db.get_user_plus_total(-100,11),0)
