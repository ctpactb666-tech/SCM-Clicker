import base64
import unittest
from sqlalchemy import create_engine,insert,select,update
from party_android_chat import Chat,ChatError,ROOM,MSG
from party_android_store import SESSION_DEVICES as D, SESSIONS as S,digest
from party_android_trusted_devices import DEVICES as T
from party_android_direct import TTL,expire

Q=ROOM.metadata.tables['party_direct_queue']
def encoded(value): return base64.b64encode(value).decode()

class DirectTests(unittest.TestCase):
    def setUp(self):
        self.db=create_engine('sqlite://')
        self.addCleanup(self.db.dispose)
        ROOM.metadata.create_all(self.db)
        self.now=100
        self.accounts={'a':1,'b':2,'c':2,'admin':3}
        with self.db.begin() as conn:
            for table in (D,S,T): table.create(conn)
            for token,uid in self.accounts.items():
                conn.execute(insert(S).values(token_hash=digest(token),user_id=uid,generation='g',expires=999999))
                conn.execute(insert(D).values(token_hash=digest(token),user_id=uid,fingerprint=digest(token)))
                conn.execute(insert(T).values(user_id=uid,fingerprint=digest(token),generation='g',
                    created_at=1,last_seen=1,label='test',public_key='test'))
        self.chat=Chat(self.db,lambda c,t:(self.accounts[t],'superadmin' if t=='admin' else 'user',t),lambda:self.now)
        self.k={t:self.call(t,'register',public_key=encoded(t.encode()*32))['kid'] for t in self.accounts}
        self.args=dict(peer=2,target=self.k['b'],nonce='a'*32)
        self.packet=dict(**self.args,payload=encoded(bytes(range(128))))
        self.ack=dict(peer=1,source=self.k['a'],nonce='a'*32,state='delivered')
    def call(self,t,action,**kw): return self.chat.call(t,'direct_'+action,kw)
    def test_device_isolation_ack_and_retry(self):
        self.assertEqual(len(self.call('a','keys',peer=2)['keys']),2)
        for _ in range(2): self.call('a','put',**self.packet)
        for t in ('a','admin','c'):
            self.assertFalse(self.call(t,'pull')['packets'])
            with self.assertRaises(ChatError): self.call(t,'ack',**self.ack)
        self.assertEqual(len(self.call('b','pull',peer=1,source=self.k['a'])['packets']),1)
        self.assertFalse(self.call('b','pull',peer=3,source=self.k['admin'])['packets'])
        self.assertEqual(self.call('a','status',peer=2,target=self.k['b'],nonces=['a'*32])['states'],{'a'*32:'pending'})
        self.call('b','ack',**self.ack)
        with self.db.connect() as conn:
            self.assertIsNone(conn.execute(select(Q.c.payload)).one()[0])
            self.assertFalse(conn.execute(select(MSG)).first())
        self.assertEqual(self.call('a','put',**self.packet)['state'],'delivered')
        self.assertFalse(self.call('b','pull')['packets'])
        self.call('b','ack',**dict(self.ack,state='read'))
        self.call('b','ack',**self.ack)
        self.assertEqual(self.call('a','status',**self.args)['state'],'read')
    def test_conflict_and_block(self):
        self.call('a','put',**self.packet)
        with self.assertRaises(ChatError): self.call('a','put',**dict(self.packet,payload=encoded(b'x'*128)))
        self.call('b','block',peer=1,blocked=True)
        self.assertEqual(self.call('c','blocks')['peers'],[1])
        self.assertFalse(self.call('b','pull')['packets'])
        with self.assertRaises(ChatError): self.call('a','put',**self.packet)
        with self.assertRaises(ChatError): self.call('b','keys',peer=1)
        self.call('c','block',peer=1,blocked=False)
        self.call('a','put',**self.packet)
    def test_expiry(self):
        self.call('a','put',**self.packet)
        self.now+=TTL
        self.assertFalse(self.call('b','pull')['packets'])
        with self.db.begin() as conn:
            expire(conn,ROOM.metadata,self.now)
            self.assertFalse(conn.execute(select(Q)).first())
    def test_revocation_and_unregister(self):
        self.call('a','put',**self.packet)
        self.call('b','unregister')
        with self.assertRaises(ChatError): self.call('b','pull')
        with self.db.begin() as conn:
            conn.execute(update(T).where(T.c.user_id==2).values(revoked_at=self.now))
        with self.assertRaises(ChatError): self.call('c','register',public_key=encoded(b'z'*32))
        self.assertFalse(self.call('a','keys',peer=2)['keys'])
    def test_invalid_packet(self):
        for fields in (dict(payload='!'),dict(payload=encoded(bytes(100000))),dict(body='hello'),
                       dict(peer=1),dict(peer=3),dict(nonce='x')):
            with self.assertRaises(ChatError): self.call('a','put',**dict(self.packet,**fields))
