"""Registration/ban boundaries using real disposable SQLite sessions."""
import asyncio
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from aiohttp import web
from aiogram.types import Message, CallbackQuery, User, Chat
import database
import utils
import handlers
import security_cases as security
import game_profile_access as games
from account_access import (access_reason, identity_present, REGISTRATION_REQUIRED,
                            complete_identity, SCM_ADMIN_URL, registration_keyboard)
from models import (Base, Participant, NicknameRegistry, BotUserBlock, SecurityCase,
                    CollectionSlot, CollectionEntry)

UID = 789123456
ROOT = 806156388


class AccountAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine('sqlite:///' + self.tmp.name + '/access.sqlite',
                                    connect_args={'timeout': 20})
        Base.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        self.sessions = sessionmaker(bind=self.engine)
        for module, attr in ((database, 'SessionLocal'), (games, 'BotSessionLocal')):
            p = patch.object(module, attr, self.sessions)
            p.start()
            self.addCleanup(p.stop)
        self.roots = patch.object(utils.config if hasattr(utils,'config') else __import__('config').config,
                                  'ADMIN_IDS', [ROOT])
        self.roots.start()
        self.addCleanup(self.roots.stop)
        self.admins = patch.object(utils, '_get_dynamic_admin_ids_cached', return_value=set())
        self.admins.start()
        self.addCleanup(self.admins.stop)

    def register(self, uid=UID, nick='Игрок', tag='SCM42', registry=False):
        with self.sessions() as db:
            cls = NicknameRegistry if registry else Participant
            db.add(cls(user_id=uid, name='Test', game_nickname=nick, game_tag=tag))
            db.commit()

    def test_android_identity_avoids_duplicate_primary_check_without_weakening_alternate(self):
        from account_access import require_collection_identity
        from models import Settings
        self.register()
        with database.Database() as db:
            with patch("account_access.require_collection_identity", wraps=require_collection_identity) as check:
                db._android_guest_identity(UID,UID)
                self.assertEqual(check.call_count,1)
        self.register(uid=-UID,nick="Second",tag="SCM43")
        with self.sessions() as session:
            session.add(Settings(key=f"active_profile_{UID}",value="2"))
            session.commit()
        with database.Database() as db:
            with patch("account_access.require_collection_identity", wraps=require_collection_identity) as check:
                db._android_guest_identity(UID,-UID)
                self.assertEqual(check.call_count,2)
            with self.assertRaises(ValueError):
                db._android_guest_identity(UID,UID)
        with self.sessions() as session:
            session.query(Participant).filter_by(user_id=-UID).delete()
            session.commit()
        with database.Database() as db:
            with self.assertRaises(ValueError):
                db._android_guest_identity(UID,-UID)

    def test_native_session_checks_live_permissions_in_one_read(self):
        from sqlalchemy import event
        from models import Settings
        from party_android_store import AuthStore, SESSION_TTL
        from account_access import BLOCKED
        import party_android_auth as auth
        self.register()
        with self.sessions() as db:
            db.add(Settings(key=f"party_android_generation:{UID}",value="initial"))
            db.commit()
        store=AuthStore(self.engine)
        c,p,_=store.begin()
        store.claim(c,UID,"initial")
        store.approve(c,UID,"initial")
        _,token,_=store.exchange(c,p)
        reads=[]
        def count(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                reads.append(statement)
        with patch.object(auth,"store",store):
            event.listen(self.engine,"before_cursor_execute",count)
            try:
                uid,reason,remaining=auth.validate(token)
                self.assertEqual((uid,reason),(UID,""))
                self.assertGreater(remaining,SESSION_TTL-10)
            finally:
                event.remove(self.engine,"before_cursor_execute",count)
            self.assertEqual(len(reads),1)
            with self.sessions() as db:
                db.add(Settings(key=f"manual_sanction_pending:{UID}",value="1"))
                db.commit()
            self.assertEqual(auth.validate(token),(None,BLOCKED,0))
            self.assertIsNone(store.identity(token))

    def test_frozen_native_session_is_denied_without_modifying_checkpoint_data(self):
        from account_access import MIGRATION_FROZEN, native_account_state
        from party_android_store import AuthStore
        from party_android_recovery_barrier import freeze_writes, release_writes
        import party_android_auth as auth
        self.register()
        store = AuthStore(self.engine)
        c,p,_ = store.begin()
        store.claim(c,UID)
        store.approve(c,UID)
        _,token,_ = store.exchange(c,p)
        with self.engine.begin() as conn:
            freeze_writes(conn,'a'*32,UID,UID+1)
        with patch.object(auth,'store',store):
            self.assertEqual(auth.validate(token),(None,MIGRATION_FROZEN,0))
            self.assertIsNotNone(store.identity(token))
            with self.sessions() as session:
                self.assertEqual(native_account_state(session,UID)[0],MIGRATION_FROZEN)
                self.assertEqual(access_reason(session,UID),MIGRATION_FROZEN)
                self.assertEqual(access_reason(session,UID,staff=True),MIGRATION_FROZEN)
                from account_access import require_collection_identity
                with self.assertRaisesRegex(ValueError,'Перенос аккаунта'):
                    require_collection_identity(session,-UID)
            with self.engine.begin() as conn:
                release_writes(conn,'a'*32,UID,UID+1)
            self.assertEqual(auth.validate(token)[0],UID)

    def test_native_account_state_is_one_live_query_and_checks_external_profiles(self):
        from sqlalchemy import event
        from account_access import native_account_state, BLOCKED
        from models import Settings
        self.register()
        with self.sessions() as db:
            db.add(Settings(key=f"party_android_generation:{UID}",value="initial"))
            db.commit()
            reads=[]
            def count(conn,cursor,statement,parameters,context,executemany):
                if statement.lstrip().upper().startswith("SELECT"):
                    reads.append(statement)
            event.listen(self.engine,"before_cursor_execute",count)
            try:
                self.assertEqual(native_account_state(db,UID),("", "initial"))
            finally:
                event.remove(self.engine,"before_cursor_execute",count)
            self.assertEqual(len(reads),1)
            db.query(Participant).filter_by(user_id=UID).update({"external_member":True})
            db.commit()
            self.assertEqual(native_account_state(db,UID),(REGISTRATION_REQUIRED,"initial"))
        self.register(registry=True)
        with self.sessions() as db:
            self.assertEqual(native_account_state(db,UID),("", "initial"))
            db.add(Settings(key=f"manual_sanction_pending:{UID}",value="1"))
            db.query(Settings).filter_by(key=f"party_android_generation:{UID}").update({"value":"revoked"})
            db.commit()
            self.assertEqual(native_account_state(db,UID),(BLOCKED,"revoked"))

    def test_empty_and_partial_profiles_are_not_registration(self):
        for nick, tag in ((None,None),('','42'),('Игрок',' '),('не указан','42')):
            with self.subTest(nick=nick,tag=tag):
                self.assertFalse(complete_identity(nick,tag))
        self.register(nick='Игрок',tag='')
        self.register(nick='',tag='42',registry=True)
        with self.sessions() as db:
            self.assertFalse(identity_present(db,UID))
            self.assertEqual(access_reason(db,UID), REGISTRATION_REQUIRED)

    def test_either_complete_saved_source_is_valid(self):
        self.register(registry=True)
        with self.sessions() as db:
            self.assertTrue(identity_present(db,UID))
            self.assertEqual(access_reason(db,UID),'')
        # No synthetic Participant is created to grant access.
        with self.sessions() as db:
            self.assertEqual(db.query(Participant).count(),0)

    def test_no_membership_api_or_stale_cache_for_registered_users(self):
        self.register()
        bot = SimpleNamespace(get_chat_member=AsyncMock(side_effect=TimeoutError()))
        utils._subscription_cache[('-100123', UID)] = (False,'old subscription denial',0)
        from config import config
        for enabled in (True, False):
            with patch.object(config,'CHECK_SUBSCRIPTION',enabled):
                self.assertEqual(asyncio.run(utils.check_subscription(bot,UID,chat_id=-100123)),(True,''))
        bot.get_chat_member.assert_not_awaited()

    def test_disabling_old_subscription_switch_cannot_allow_unknown_user(self):
        from config import config
        with patch.object(config,'CHECK_SUBSCRIPTION',False):
            allowed,reason = asyncio.run(utils.check_subscription(None,UID))
        self.assertFalse(allowed)
        self.assertEqual(reason,REGISTRATION_REQUIRED)

    def test_only_contact_link_is_shown(self):
        markup=registration_keyboard()
        self.assertEqual(len(markup.inline_keyboard),1)
        self.assertEqual(markup.inline_keyboard[0][0].url,SCM_ADMIN_URL)
        self.assertNotIn('Подписаться',markup.model_dump_json())
        self.assertLessEqual(len(REGISTRATION_REQUIRED),200)

    def test_deleted_profile_and_new_block_affect_open_games_immediately(self):
        self.register()
        games.require_primary_game_profile(UID)
        with self.sessions() as db:
            db.query(Participant).delete(); db.commit()
        with self.assertRaises(web.HTTPForbidden):
            games.require_primary_game_profile(UID)
        self.register()
        games.require_primary_game_profile(UID)
        security.review_case(UID,ROOT,True)
        with self.assertRaises(web.HTTPForbidden) as caught:
            games.require_primary_game_profile(UID)
        self.assertIn('заблокирован',caught.exception.text)

    def test_owner_block_without_profile_and_release_survives_restart(self):
        security.seed_owner_block()
        security.seed_owner_block()
        with self.sessions() as db:
            self.assertIsNone(db.query(Participant).filter_by(user_id=1640409336).first())
            self.assertEqual(db.query(BotUserBlock).count(),1)
        security.review_case(1640409336,ROOT,False)
        security.seed_owner_block()
        with self.sessions() as db:
            self.assertEqual(db.query(BotUserBlock).count(),0)
            self.assertEqual(db.get(SecurityCase,1640409336).status,'released')

    def test_repeated_verified_admin_probes_are_quarantined(self):
        for _ in range(4):
            self.assertFalse(security.record_admin_probe(UID))
        self.assertTrue(security.record_admin_probe(UID))
        with self.sessions() as db:
            self.assertEqual(db.get(SecurityCase,UID).attempts,5)
            self.assertEqual(db.get(SecurityCase,UID).status,'quarantined')
            self.assertEqual(db.query(BotUserBlock).count(),1)
        with database.Database() as db:
            with self.assertRaisesRegex(ValueError,'суперадминистратор'):
                db.set_user_blocked(UID,777,False)
        security.review_case(UID,ROOT,False)
        self.assertFalse(security.record_admin_probe(UID))
        with self.sessions() as db:
            self.assertEqual(db.get(SecurityCase,UID).attempts,1)

    def test_manual_ban_archives_both_collections_and_zeros_wallet(self):
        from models import PlusPoint, ParticipantRole, CollectionEntryArchive, Settings, UserRatingStats
        self.register()
        self.register(uid=-UID, nick='Second', tag='SCM43')
        other=UID+1
        self.register(uid=other)
        with self.sessions() as db:
            for uid in (UID,-UID):
                p=db.query(Participant).filter_by(user_id=uid).one()
                p.role=ParticipantRole.GUEST
                p.is_guest=True
                p.guest_via_plus=True
            slot=CollectionSlot(slot_number=2,status='open')
            db.add(slot);db.flush()
            for uid in (UID,-UID,other):
                db.add(CollectionEntry(collection_id=slot.id,user_id=uid,role='guest',
                                       is_guest=True,receipt_status='redeemed_e'))
            for uid, amount in ((UID,8000),(other,300)):
                db.add(PlusPoint(chat_id=-100,giver_id=ROOT,receiver_id=uid,amount=amount,reason='admin_grant'))
            db.add(UserRatingStats(user_id=UID,times_guest=3))
            db.commit()
        with database.Database() as db:
            self.assertTrue(db.set_user_blocked(UID,ROOT,True,reason='audit test'))
            self.assertEqual(db.get_user_plus_total(-100,UID),0)
            self.assertEqual(db.get_user_plus_total(-100,other),300)
            self.assertEqual(db.db.query(CollectionEntry).filter_by(user_id=other).count(),1)
            self.assertEqual(db.db.query(CollectionEntry).filter(CollectionEntry.user_id.in_((UID,-UID))).count(),0)
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(outcome='admin_blocked').count(),4)
            self.assertEqual(db.get_participant(UID).role,ParticipantRole.PENDING)
            self.assertEqual(db.get_participant(-UID).role,ParticipantRole.PENDING)
            self.assertEqual(db.db.query(UserRatingStats).filter_by(user_id=UID).count(),0)
            self.assertTrue(db.db.query(Settings).filter_by(key=f'manual_sanction_pending:{UID}').first())

    def test_pending_sanction_blocks_manual_wallet_credits(self):
        from models import Settings, PlusPoint
        with database.Database() as db:
            db.db.add(Settings(key=f"manual_sanction_pending:{UID}", value="1"))
            db.db.commit()
            with self.assertRaises(ValueError):
                db.admin_grant_points(-100, ROOT, UID, 100)
            with self.assertRaises(ValueError):
                db.add_plus_point(-100, ROOT, UID)
            with self.assertRaises(ValueError):
                db.admin_direct_send_points(-100, ROOT, UID, 50)
            self.assertEqual(db.db.query(PlusPoint).count(), 0)

    def test_only_ban_author_can_release_in_both_panels(self):
        other = ROOT + 1
        with patch.object(security, 'is_super_admin', side_effect=lambda uid: uid in (ROOT, other)):
            security.review_case(UID, ROOT, True, reason="Нарушение правил")
            self.assertFalse(security.review_case(UID, other, True, reason="Другая причина"))
            with self.assertRaisesRegex(ValueError, "который его заблокировал"):
                security.review_case(UID, other, False)
            with database.Database() as db:
                with self.assertRaisesRegex(ValueError, "который его заблокировал"):
                    db.set_user_blocked(UID, other, False)
            with self.sessions() as db:
                self.assertEqual(db.query(BotUserBlock).filter_by(user_id=UID).one().admin_id, ROOT)
                self.assertEqual(db.get(SecurityCase, UID).status, 'blocked')
            security.review_case(UID, ROOT, False)
        with self.sessions() as db:
            self.assertIsNone(db.query(BotUserBlock).filter_by(user_id=UID).first())

    def test_release_marker_retains_unfinished_reset(self):
        from account_sanction import mark_release
        from models import Settings
        key=f"manual_sanction_pending:{UID}"
        with self.sessions() as db:
            db.add(Settings(key=key,value="123"))
            db.commit()
            mark_release(db,UID)
            db.commit()
            marker=db.query(Settings).filter_by(key=key).one()
            self.assertTrue(marker.value.startswith("reset:"))
            db.delete(marker)
            db.commit()
            mark_release(db,UID)
            db.commit()
            self.assertTrue(db.query(Settings).filter_by(key=key).one().value.startswith("release:"))

    def test_parallel_incidents_do_not_lose_counts_or_duplicate_bans(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(security.record_admin_probe,[UID]*6))
        with self.sessions() as db:
            self.assertEqual(db.query(SecurityCase).count(),1)
            self.assertEqual(db.query(BotUserBlock).count(),1)
            self.assertEqual(db.get(SecurityCase,UID).attempts,5)

    def test_normal_onboarding_never_creates_security_case(self):
        for _ in range(7):
            asyncio.run(utils.check_subscription(None,UID))
        with self.sessions() as db:
            self.assertEqual(db.query(SecurityCase).count(),0)
            self.assertEqual(db.query(BotUserBlock).count(),0)

    def test_only_owner_can_manage_security_panel(self):
        with self.assertRaisesRegex(ValueError,'суперадминистратору'):
            security.review_case(UID,777,True)
        with self.assertRaises(ValueError):
            security.review_case(ROOT,ROOT,True)
        for raw in ('-1','0','1 OR 1=1','9223372036854775808','١٢٣'):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                security.valid_id(raw)

    def test_strict_second_signup_and_receipt_reject_unknown_profile(self):
        with database.Database() as db:
            for operation in (
                lambda:db.register_collection_two(UID,'ruby',400,require_identity=True),
                lambda:db.submit_collection_receipt(2,UID,'file',require_identity=True),
                lambda:db.review_collection_receipt(2,UID,True,require_identity=True),
            ):
                with self.assertRaisesRegex(ValueError,'игровой ник и тег'):
                    operation()
            self.assertEqual(db.db.query(CollectionEntry).count(),0)

    def test_strict_registration_stays_in_second_collection(self):
        self.register()
        with self.sessions() as db:
            db.add_all([CollectionSlot(slot_number=1,status='closed',settings_json='{}'),
                        CollectionSlot(slot_number=2,status='open',settings_json=json.dumps({
                            'ticket_price':100,'ruby_price':1,'max_donat':10,'max_ruby':10,'max_guest':10}))])
            db.commit()
        with database.Database() as db:
            db.register_collection_two(UID,'ruby',400,require_identity=True)
            db.submit_collection_receipt(2,UID,'actual-file',require_identity=True)
            db.review_collection_receipt(2,UID,True,require_identity=True)
            self.assertIsNone(db.get_collection_entry(1,UID))
            self.assertEqual(db.get_collection_entry(2,UID).receipt_status,'approved')

    def test_old_empty_profile_receipt_cannot_be_approved(self):
        with self.sessions() as db:
            slot=CollectionSlot(slot_number=2,status='open',settings_json='{}')
            db.add(slot); db.flush()
            db.add(CollectionEntry(collection_id=slot.id,user_id=UID,role='ruby',
                                   ruby_amount=400,receipt_status='pending',receipt_file_id='legacy'))
            db.commit()
        with database.Database() as db:
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2,UID,True,require_identity=True)
            self.assertEqual(db.get_collection_entry(2,UID).receipt_status,'pending')

    def test_middleware_uses_telegram_sender_never_id_in_callback(self):
        event=CallbackQuery(id='cb',from_user=User(id=UID,is_bot=False,first_name='Test'),
                            chat_instance='private',data=f'admin_user_view_{ROOT}')
        middleware=handlers.BlockedUserMiddleware()
        handler=AsyncMock()
        with patch.object(CallbackQuery,'answer',new=AsyncMock()):
            for _ in range(5):
                asyncio.run(middleware(handler,event,{}))
        handler.assert_not_awaited()
        with self.sessions() as db:
            self.assertIsNotNone(db.get(SecurityCase,UID))
            self.assertIsNone(db.get(SecurityCase,ROOT))

    def test_unregistered_message_gets_direct_support_button(self):
        message=Message(message_id=1,date=datetime.now(),chat=Chat(id=UID,type='private'),
                        from_user=User(id=UID,is_bot=False,first_name='Test'),text='/start')
        with patch.object(Message,'answer',new=AsyncMock()) as answer:
            handler=AsyncMock()
            asyncio.run(handlers.BlockedUserMiddleware()(handler,message,{}))
        handler.assert_not_awaited()
        self.assertEqual(answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0].url,SCM_ADMIN_URL)

    def test_strict_registration_never_mixes_nickname_and_tag_sources(self):
        self.register(nick='Original', tag='TagA')
        self.register(nick='Partial', tag='', registry=True)
        with self.sessions() as db:
            db.add(CollectionSlot(slot_number=2,status='open',settings_json=json.dumps({
                'ticket_price':100,'ruby_price':1,'max_donat':10,'max_ruby':10,'max_guest':10})))
            db.commit()
        with database.Database() as db:
            entry=db.register_collection_two(UID,'ruby',400,require_identity=True)
            self.assertEqual((entry.game_nickname,entry.game_tag),('Original','TagA'))

    def test_registration_does_not_legitimize_legacy_empty_receipt_card(self):
        self.register()
        with self.sessions() as db:
            slot=CollectionSlot(slot_number=2,status='open',settings_json='{}')
            db.add(slot);db.flush()
            db.add(CollectionEntry(collection_id=slot.id,user_id=UID,role='ruby',ruby_amount=400,
                                   receipt_status='pending',receipt_file_id='legacy'))
            db.commit()
        with database.Database() as db:
            with self.assertRaisesRegex(ValueError,'В заявке отсутствуют'):
                db.review_collection_receipt(2,UID,True,require_identity=True)
            self.assertEqual(db.get_collection_entry(2,UID).receipt_status,'pending')
