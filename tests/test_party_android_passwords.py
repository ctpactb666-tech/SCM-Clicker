import tempfile
import unittest
from sqlalchemy import create_engine, select
from unittest.mock import patch
from party_android_store import AuthStore, PENDING, PASSWORDS, SESSION_TTL
from party_android_passwords import PasswordService, PasswordError


class PasswordTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/auth.db')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.generation='initial'
        self.reason=''
        self.store=AuthStore(self.engine,clock=lambda:self.now)
        self.service=PasswordService(self.store,lambda conn,uid:(self.reason,self.generation))
        self.fast=patch('party_android_passwords.ITERATIONS',1000)
        self.fast.start()
        self.addCleanup(self.fast.stop)
        self.token=self.telegram_session()

    def telegram_session(self):
        c,p,_=self.store.begin()
        self.store.claim(c,42,self.generation)
        self.store.approve(c,42,self.generation)
        return self.store.exchange(c,p)[1]

    def error(self, code, call):
        with self.assertRaises(PasswordError) as e:
            call()
        self.assertEqual(e.exception.code,code)

    def test_password_setup_login_rotation_and_expiry(self):
        self.assertFalse(self.service.status(self.token)['configured'])
        initial=self.service.configure(self.token,'correct horse battery')
        login=initial['login']
        with self.engine.connect() as conn:
            row=conn.execute(select(PASSWORDS)).mappings().one()
            self.assertNotIn('correct horse battery',row['password_hash'])
        other=self.service.login(login,'correct horse battery')['access_token']
        self.assertEqual(self.store.identity(other),(42,'initial',self.now+SESSION_TTL))
        self.error('current_password_required',lambda:self.service.configure(self.token,'another long password'))
        self.assertEqual(self.service.configure(self.token,'another long password','correct horse battery')['login'],login)
        self.assertIsNone(self.store.identity(other))
        self.error('invalid_credentials',lambda:self.service.login(login,'correct horse battery'))
        self.assertEqual(self.service.login(login,'another long password')['expires_in'],SESSION_TTL)
        self.now+=SESSION_TTL
        self.assertIsNone(self.store.identity(self.token))
        self.assertEqual(self.service.login(login,'another long password')['status'],'approved')

    def test_lockout_and_generation_change(self):
        login=self.service.configure(self.token,'correct horse battery')['login']
        for _ in range(5):
            self.error('invalid_credentials',lambda:self.service.login(login,'wrong'))
        self.error('try_later',lambda:self.service.login(login,'correct horse battery'))
        self.now+=301
        self.reason='blocked'
        self.error('access_denied',lambda:self.service.login(login,'correct horse battery'))
        self.reason=''
        self.generation='changed'
        self.error('access_denied',lambda:self.service.login(login,'correct horse battery'))
        self.error('access_denied',lambda:self.service.status(self.token))
        new=self.telegram_session()
        self.assertFalse(self.service.status(new)['configured'])
        self.assertEqual(self.service.configure(new,'replacement password')['login'],login)

    def test_invalid_token_and_short_password(self):
        self.error('unauthorized',lambda:self.service.configure('fake','long enough password'))
        self.error('invalid_password',lambda:self.service.configure(self.token,'123456'))

    def test_personal_login_migration_and_uniqueness(self):
        old=self.service.configure(self.token,'correct horse battery')['login']
        c,p,_=self.store.begin()
        self.store.claim(c,43,self.generation)
        self.store.approve(c,43,self.generation)
        second=self.store.exchange(c,p)[1]
        self.error('current_password_required',lambda:self.service.configure(self.token,'another long password',requested_login='Amen'))
        changed=self.service.configure(self.token,'another long password','correct horse battery',requested_login='Amen')
        self.assertEqual(changed['login'],'amen')
        self.error('invalid_credentials',lambda:self.service.login(old,'another long password'))
        self.assertEqual(self.store.identity(self.service.login('AMEN','another long password')['access_token'])[0],42)
        self.error('login_taken',lambda:self.service.configure(second,'second long password',requested_login='AMEN'))
        self.error('invalid_login',lambda:self.service.configure(second,'second long password',requested_login='a b'))
        self.assertFalse(self.service.status(second)['configured'])
        self.assertEqual(self.service.configure(second,'second long password',requested_login='amen_43')['login'],'amen_43')
