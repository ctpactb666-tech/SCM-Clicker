import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from sqlalchemy import create_engine, select
from party_android_store import AuthStore, PENDING, SESSIONS
from party_android_app_review import AppReviewStore, AppReviewError, REQUESTS, TTL


class AppReviewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/review.db');self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.states={42:('', 'g1'),99:('', 'admin')}
        self.auth=AuthStore(self.engine,clock=lambda:self.now)
        self.service=AppReviewStore(self.auth,is_superadmin=lambda uid:uid==99,
            account_state=lambda conn,uid:self.states.get(uid,('unavailable','')))
        self.key='ab'*32

    def open(self,**kwargs):
        data=dict(uid=42,generation='g1',fingerprint=self.key,label='Телефон',attestation_result='unsupported')
        data.update(kwargs)
        return self.service.open_verified(**data)

    def test_only_unsupported_attestation_may_enter_queue(self):
        for value in ('invalid_signature','modified','untrusted_root','verified',''):
            with self.subTest(value=value),self.assertRaisesRegex(AppReviewError,'fallback_not_allowed'):
                self.open(attestation_result=value)
        for value in ('bad','А'*64,'zz'*32):
            with self.subTest(value=value),self.assertRaisesRegex(AppReviewError,'invalid_device'):
                self.open(fingerprint=value)
        self.assertEqual(self.open()['status'],'waiting')

    def test_only_live_superadmin_can_review_and_decision_grants_no_session(self):
        request=self.open()
        with self.assertRaisesRegex(AppReviewError,'forbidden'):self.service.pending(42)
        self.assertEqual(len(self.service.pending(99)),1)
        with self.assertRaisesRegex(AppReviewError,'forbidden'):self.service.decide(42,request['request_id'],'approve','Проверено')
        self.states[99]=('blocked','admin')
        with self.assertRaisesRegex(AppReviewError,'forbidden'):self.service.decide(99,request['request_id'],'approve','Проверено')
        self.states[99]=('','admin')
        result=self.service.decide(99,request['request_id'],'approve','Проверено лично')
        self.assertEqual(result['status'],'approved');self.assertFalse(result['access_granted'])
        with self.engine.connect() as conn:
            row=conn.execute(select(REQUESTS)).mappings().one()
            self.assertEqual((row['reviewer_id'],row['review_reason']),(99,'Проверено лично'))
            self.assertEqual(conn.execute(select(SESSIONS)).all(),[])
        with self.assertRaisesRegex(AppReviewError,'request_inactive'):self.service.decide(99,request['request_id'],'reject','Поздно')

    def test_rechecks_account_generation_and_block_before_decision(self):
        request=self.open()
        for state in [('blocked','g1'),('', 'new-generation')]:
            self.states[42]=state
            with self.assertRaisesRegex(AppReviewError,'account_unavailable'):
                self.service.decide(99,request['request_id'],'approve','Проверено')
        self.states[42]=('', 'g1')
        self.assertEqual(self.service.decide(99,request['request_id'],'reject','Отказ')['status'],'rejected')

    def test_self_review_does_not_authorize_own_device(self):
        request=self.open(uid=99,generation='admin')
        with self.assertRaisesRegex(AppReviewError,'self_decision'):
            self.service.decide(99,request['request_id'],'approve','Проверено')
        # A future Telegram-only handler may use the independently verified
        # bot sender; even then the ledger must not issue an access session.
        result=self.service.decide_from_authenticated_telegram(99,request['request_id'],'approve','Проверено в боте')
        self.assertFalse(result['access_granted'])

    def test_repeated_and_concurrent_requests_are_deduplicated(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            ids=list(pool.map(lambda _:self.open()['request_id'],range(6)))
        self.assertEqual(len(set(ids)),1)
        self.assertEqual(len(self.service.pending(99)),1)
        self.now+=TTL
        self.assertEqual(self.service.pending(99),[])
        with self.assertRaisesRegex(AppReviewError,'request_inactive'):self.service.decide(99,ids[0],'approve','Поздно')
        self.assertNotEqual(self.open()['request_id'],ids[0])

    def test_live_registration_and_ban_are_rechecked_without_mocked_access(self):
        from models import Base, NicknameRegistry, BotUserBlock
        from config import config
        from sqlalchemy.orm import Session
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            db.add_all([NicknameRegistry(user_id=42,game_nickname='Player',game_tag='TAG'),
                        NicknameRegistry(user_id=99,game_nickname='Owner',game_tag='OWNER')])
            db.commit()
        with patch.object(config,'ADMIN_IDS',[99]):
            service=AppReviewStore(self.auth)
            request=service.open_verified(42,'',self.key,'Телефон',attestation_result='unsupported')
            self.assertEqual(len(service.pending(99)),1)
            with Session(self.engine) as db:
                db.add(BotUserBlock(user_id=42,admin_id=99));db.commit()
            with self.assertRaisesRegex(AppReviewError,'account_unavailable'):
                service.decide(99,request['request_id'],'approve','Проверено')
            with self.engine.connect() as conn:
                self.assertEqual(conn.execute(select(REQUESTS.c.status)).scalar_one(),'waiting')


if __name__=='__main__':unittest.main()
