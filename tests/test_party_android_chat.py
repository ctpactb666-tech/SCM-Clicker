import time
import unittest
import tempfile
from sqlalchemy import create_engine, select
from party_android_chat import Chat, ChatError, ROOM, MSG, REACT

class ChatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine = create_engine('sqlite:///'+tmp.name+'/chat.db'); self.addCleanup(self.engine.dispose)
        ROOM.metadata.create_all(self.engine)
        self.roles = {1:'superadmin',2:'admin',3:'user',4:'user'}
        self.now = 1000
        def actor(conn, token):
            if token not in self.roles: raise ChatError('unauthorized',401)
            return token,self.roles[token],f'User {token}'
        self.chat = Chat(self.engine,actor,lambda:self.now)
    def call(self, actor_id, action, **data): return self.chat.call(actor_id,action,data)
    def deny(self, status, actor_id, action, **data):
        with self.assertRaises(ChatError) as c: self.call(actor_id,action,**data)
        self.assertEqual(c.exception.status,status)
    def send(self, uid, room='scm', **data): return self.call(uid,'send',room=room,body='Hello',**data)['id']
    def test_voice_quota_evicts_oldest_globally_and_clear_releases_audio(self):
        import base64
        from unittest.mock import patch
        from party_android_chat import VOICE, VOICE_STORAGE_LIMIT
        self.assertEqual(VOICE_STORAGE_LIMIT, 300 * 1024 * 1024)
        audio = b'\x00\x00\x00\x10ftyp' + b'12345678'
        encoded = base64.b64encode(audio).decode('ascii')
        rid = self.call(3,'support')['room']
        def voice(room, key):
            return self.call(3,'voice_send',room=room,audio=encoded,
                             duration_ms=1000,client_key=f'{key:032x}')
        # Mock only container validation; exercise real quota and database writes.
        with patch('party_android_voice.validate_voice',return_value=1000), \
             patch('party_android_chat.VOICE_STORAGE_LIMIT',2*len(audio)):
            first=voice('scm',1)['id']
            plain=self.send(3)
            second=voice(rid,2)['id']
            self.call(1,'pin',room='scm',id=first)
            third=voice(rid,3)['id']
            with self.engine.connect() as conn:
                self.assertEqual(set(conn.scalars(select(VOICE.c.message))),{second,third})
                self.assertTrue(conn.scalar(select(MSG.c.deleted).where(MSG.c.id==first)))
                self.assertFalse(conn.scalar(select(MSG.c.deleted).where(MSG.c.id==plain)))
                self.assertIsNone(conn.scalar(select(ROOM.c.pinned).where(ROOM.c.id=='scm')))
            self.assertEqual(self.call(3,'voice_status',room='scm',ids=[first,plain,second])['deleted'],sorted([first,plain,second]))
            self.assertEqual(self.call(3,'voice_status',room=rid,ids=[second,third,first])['deleted'],[first])
            self.assertEqual(self.call(3,'voice_status',room=rid,ids=[])['deleted'],[])
            self.deny(400,3,'voice_status',room='scm',ids=list(range(1,202)))
            self.deny(404,3,'voice_get',room='scm',id=first)
            self.assertTrue(voice('scm',1)['cleared'])
            self.call(1,'clear',room=rid,confirm=True)
            self.assertEqual(self.call(3,'voice_status',room=rid,ids=[second,third])['deleted'],[second,third])
            with self.engine.connect() as conn:
                self.assertEqual(list(conn.scalars(select(VOICE.c.message))),[])
                self.assertFalse(conn.scalar(select(MSG.c.deleted).where(MSG.c.id==plain)))

    def test_empty_message_snapshot_is_read_only(self):
        from sqlalchemy import event
        statements=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            statements.append(statement.strip().upper())
        event.listen(self.engine,'before_cursor_execute',capture)
        try:
            self.assertEqual(self.call(3,'messages',room='scm')['messages'],[])
            self.assertIsNone(self.call(3,'release_latest')['release'])
            self.assertEqual(self.call(3,'profile')['uid'],3)
        finally:
            event.remove(self.engine,'before_cursor_execute',capture)
        self.assertNotIn('BEGIN IMMEDIATE',statements)
        self.assertFalse(any(s.startswith(('INSERT ','UPDATE ','DELETE ')) for s in statements))
        self.deny(400,3,'messages',room='scm',limit=0)
        self.deny(404,3,'messages',room='missing')
        self.assertGreater(self.send(3),0)

    def test_public_release_permissions_and_monotonicity(self):
        from models import Settings
        Settings.__table__.create(self.engine, checkfirst=True)
        for uid in (2,3):
            self.deny(403,uid,'update_publish',version_code=216)
        self.assertEqual(self.call(1,'update_publish',version_code=216)['published'],216)
        self.assertEqual(self.call(1,'update_publish',version_code=216)['published'],216)
        self.deny(400,1,'update_publish',version_code=215)
        self.assertEqual(self.call(3,'update_gate'),{'published':216,'tester':False})
        self.assertEqual(self.call(1,'update_gate'),{'published':216,'tester':True})

    def test_common_room(self):
        self.assertEqual(self.call(3,'rooms')['rooms'][0]['id'],'scm')
        mid = self.send(3)
        msg = self.call(4,'messages',room='scm')['messages'][0]
        self.assertEqual((msg['id'],msg['uid'],msg['role']),(mid,3,'user'))
    def test_sync_revision_and_read_only_access(self):
        self.call(3,'rooms')
        initial=self.call(4,'sync',room='scm',revision=0)
        self.assertFalse(initial['changed'])
        mid=self.send(3)
        updated=self.call(4,'sync',room='scm',revision=initial['revision'])
        self.assertTrue(updated['changed'])
        self.assertEqual(updated['unread'],1)
        self.assertFalse(self.call(4,'sync',room='scm',revision=updated['revision'])['changed'])
        self.call(4,'mark_read',room='scm',id=mid)
        self.assertEqual(self.call(4,'sync',room='scm',revision=updated['revision'])['unread'],0)
        rid=self.call(3,'support')['room']
        self.deny(404,4,'sync',room=rid,revision=0)
        self.deny(401,99,'sync',room='scm',revision=0)
    def test_mark_read_cursor_never_regresses_or_accepts_foreign_message(self):
        first=self.send(3)
        latest=self.send(3)
        self.assertEqual(self.call(4,'mark_read',room='scm',id=latest)['last_read'],latest)
        self.assertEqual(self.call(4,'mark_read',room='scm',id=first)['last_read'],latest)
        rid=self.call(3,'support')['room']
        foreign=self.send(3,rid)
        self.deny(404,4,'mark_read',room='scm',id=foreign)
        self.assertEqual(self.call(4,'sync',room='scm',revision=0)['unread'],0)

    def test_room_listing_combines_metadata_and_unread_counts_without_acl_leak(self):
        from sqlalchemy import event
        first=self.send(3)
        self.call(4,'mark_read',room='scm',id=first)
        self.send(3)
        self.send(4)
        rid=self.call(1,'create',title='Hidden',kind='private',members=[3])['room']
        self.send(3,rid)
        reads=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith("SELECT"): reads.append(statement.lower())
        event.listen(self.engine,'before_cursor_execute',capture)
        try:
            result=self.call(4,'rooms')['rooms']
        finally:
            event.remove(self.engine,'before_cursor_execute',capture)
        self.assertEqual([r['id'] for r in result],['scm'])
        self.assertEqual(result[0]['unread'],1)
        self.assertEqual(result[0]['description'],'')
        self.assertEqual(sum('party_chat_messages' in q for q in reads),1)
        self.assertEqual(sum('party_chat_room_details' in q for q in reads),1)
        self.assertIn(rid,[r['id'] for r in self.call(3,'rooms')['rooms']])

    def test_unauthorized(self): self.deny(401,99,'rooms')
    def test_support_is_private(self):
        rid=self.call(3,'support')['room']; self.send(3,rid)
        self.assertEqual(self.call(3,'support')['room'],rid)
        self.deny(404,4,'messages',room=rid)
        self.assertNotIn(rid,[r['id'] for r in self.call(4,'rooms')['rooms']])
        self.assertEqual(len(self.call(2,'messages',room=rid)['messages']),1)
    def test_only_root_creates(self):
        for uid in (2,3): self.deny(403,uid,'create',title='R',kind='public')
        self.assertTrue(self.call(1,'create',title='R',kind='public')['room'])
    def test_closed_acl_and_revocation(self):
        rid=self.call(1,'create',title='R',kind='private',members=[3])['room']
        self.send(3,rid)
        self.deny(404,4,'messages',room=rid)
        self.deny(404,2,'messages',room=rid)
        self.call(1,'members',room=rid,uid=3,add=False)
        self.deny(404,3,'messages',room=rid)
        self.call(1,'members',room=rid,uid=4,add=True)
        self.assertEqual(len(self.call(4,'messages',room=rid)['messages']),1)
    def test_delete_rights(self):
        mid=self.send(3); self.deny(403,4,'delete',room='scm',id=mid)
        self.call(3,'delete',room='scm',id=mid)
        mid=self.send(4); self.call(2,'delete',room='scm',id=mid)
        self.assertEqual(self.call(3,'messages',room='scm')['messages'],[])
        with self.engine.connect() as c: self.assertEqual(set(c.scalars(select(MSG.c.body))),{''})
    def test_edit_own(self):
        mid=self.send(3); self.deny(403,2,'edit',room='scm',id=mid,body='x')
        self.call(3,'edit',room='scm',id=mid,body='new')
        self.assertEqual(self.call(4,'messages',room='scm')['messages'][0]['body'],'new')
    def test_bulk_delete_atomic_permissions(self):
        a=self.send(3); b=self.send(4); c=self.send(3)
        self.deny(403,3,'delete_many',room='scm',ids=[a,b])
        self.assertEqual(len(self.call(3,'messages',room='scm')['messages']),3)
        self.assertEqual(self.call(3,'delete_many',room='scm',ids=[a,c])['deleted'],2)
        self.now+=2*86400+1
        self.deny(403,4,'delete_many',room='scm',ids=[b])
        self.assertEqual(self.call(2,'delete_many',room='scm',ids=[b])['deleted'],1)
        self.assertEqual(self.call(3,'messages',room='scm')['messages'],[])
    def test_staff_deletes_forty_messages_in_one_batch(self):
        ids=[]
        for i in range(40):
            ids.append(self.send((i%4)+1))
            self.now+=11
        self.now+=3*86400
        before=self.call(3,'sync',room='scm',revision=0)
        self.assertEqual(self.call(2,'delete_many',room='scm',ids=ids)['deleted'],40)
        self.assertEqual(self.call(1,'delete_many',room='scm',ids=ids)['deleted'],0)
        self.assertEqual(self.call(3,'messages',room='scm')['messages'],[])
        after=self.call(3,'sync',room='scm',revision=before['revision'])
        self.assertTrue(after['changed'])
        self.assertEqual(after['revision'],before['revision']+40)

    def test_edit_window_original_creation_time(self):
        a=self.send(3)
        self.now+=299
        self.call(3,'edit',room='scm',id=a,body='within window')
        self.now+=2
        self.deny(403,3,'edit',room='scm',id=a,body='too late')
        self.deny(403,1,'edit',room='scm',id=a,body='not author')
        self.assertEqual(self.call(4,'messages',room='scm')['messages'][0]['body'],'within window')
    def test_cross_room_reference_denied(self):
        rid=self.call(3,'support')['room']; mid=self.send(3,rid)
        self.deny(404,3,'send',room='scm',body='test',reply_to=mid)
        self.deny(404,2,'delete',room='scm',id=mid)
    def test_clear_scope_and_confirmation(self):
        rid=self.call(3,'support')['room']; self.send(3,rid); mid=self.send(3)
        self.call(2,'pin',room='scm',id=mid)
        self.deny(403,3,'clear',room='scm',confirm=True)
        self.deny(400,2,'clear',room='scm')
        self.assertEqual(self.call(2,'clear',room='scm',confirm=True)['deleted'],1)
        self.assertIsNone(self.call(3,'messages',room='scm')['pinned'])
        self.assertEqual(len(self.call(3,'messages',room=rid)['messages']),1)
        self.assertEqual(self.call(2,'audit',room='scm')['audit'][0]['action'],'clear')
    def test_automatic_clear_and_monotonic_ids(self):
        from unittest.mock import patch
        rid=self.call(3,'support')['room']
        support=self.send(3,rid)
        with patch('party_android_chat.SCM_CHAT_LIMIT',3):
            a=self.send(3); b=self.send(4)
            self.call(2,'pin',room='scm',id=b)
            self.call(4,'reaction',room='scm',id=a,emoji='👍',add=True)
            c=self.send(3)
            self.assertGreater(c,b)
            result=self.call(4,'messages',room='scm')
            self.assertEqual([x['id'] for x in result['messages']],[c])
            self.assertEqual(result['epoch'],1)
            self.assertIsNone(result['pinned'])
            self.assertEqual(self.call(3,'messages',room=rid)['messages'][0]['id'],support)
            self.assertEqual(self.call(2,'audit',room='scm')['audit'][0]['action'],'auto_clear')
            with self.engine.connect() as conn:
                self.assertEqual(set(conn.scalars(select(MSG.c.id))),{support,c})
                self.assertEqual(list(conn.scalars(select(REACT.c.message))),[])
        self.call(2,'clear',room='scm',confirm=True)
        self.assertGreater(self.send(3),c)
    def test_send_combines_counter_reads_and_recovers_legacy_missing_counters(self):
        from sqlalchemy import event, delete, update
        from party_android_chat import CHAT_COUNTER
        first=self.send(3)
        with self.engine.begin() as conn:
            conn.execute(delete(CHAT_COUNTER).where(CHAT_COUNTER.c.key.in_(('message_id','scm_count'))))
        reads=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith("SELECT"): reads.append(statement.lower())
        event.listen(self.engine,'before_cursor_execute',capture)
        try:
            second=self.send(4)
        finally:
            event.remove(self.engine,'before_cursor_execute',capture)
        self.assertGreater(second,first)
        counter_reads=[q for q in reads if 'party_chat_counters' in q]
        self.assertEqual(len(counter_reads),1)
        self.assertIn('max(',counter_reads[0])
        with self.engine.begin() as conn:
            self.assertEqual(conn.scalar(select(CHAT_COUNTER.c.value).where(CHAT_COUNTER.c.key=='scm_count')),2)
            conn.execute(update(CHAT_COUNTER).where(CHAT_COUNTER.c.key=='message_id').values(value=second+10))
        self.assertEqual(self.send(3),second+11)

    def test_delete_window_and_retry(self):
        key='a'*32
        a=self.call(3,'send',room='scm',body='Hello',client_key=key)['id']
        self.assertEqual(self.call(3,'send',room='scm',body='Hello',client_key=key)['id'],a)
        self.deny(409,3,'send',room='scm',body='Different',client_key=key)
        self.now+=2*86400+1
        self.deny(403,3,'delete',room='scm',id=a)
        self.call(2,'delete',room='scm',id=a)
        self.assertTrue(self.call(3,'send',room='scm',body='Hello',client_key=key)['cleared'])
    def test_delta_edits_deletes_and_clear(self):
        a=self.send(3)
        snapshot=self.call(4,'messages',room='scm')
        b=self.send(4)
        self.call(3,'edit',room='scm',id=a,body='edited')
        change=self.call(4,'chat_delta',room='scm',revision=snapshot['revision'],epoch=0)
        self.assertEqual([(m['id'],m['body']) for m in change['messages']],[(a,'edited'),(b,'Hello')])
        self.call(2,'delete',room='scm',id=a)
        deleted=self.call(4,'chat_delta',room='scm',revision=change['revision'],epoch=0)
        self.assertEqual(deleted['deleted'],[a])
        self.call(2,'clear',room='scm',confirm=True)
        self.assertTrue(self.call(4,'chat_delta',room='scm',revision=deleted['revision'],epoch=0)['reset'])
        self.deny(401,99,'chat_delta',room='scm',revision=0)
    def test_quiet_delta_reads_epoch_and_revision_in_one_query(self):
        from sqlalchemy import event
        self.send(3)
        snapshot=self.call(4,'messages',room='scm')
        reads=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith("SELECT"): reads.append(statement.lower())
        event.listen(self.engine,'before_cursor_execute',capture)
        try:
            result=self.call(4,'chat_delta',room='scm',revision=snapshot['revision'],epoch=snapshot['epoch'])
        finally:
            event.remove(self.engine,'before_cursor_execute',capture)
        self.assertEqual(result['messages'],[])
        self.assertEqual(result['deleted'],[])
        self.assertFalse(result['more'])
        self.assertEqual(len([q for q in reads if 'party_chat_counters' in q or 'party_chat_room_details' in q]),1)
        self.assertFalse(any('party_chat_messages' in q for q in reads))
        self.call(2,'clear',room='scm',confirm=True)
        self.assertTrue(self.call(4,'chat_delta',room='scm',revision=snapshot['revision'],epoch=snapshot['epoch'])['reset'])

    def test_after_cursor(self):
        a,b,c=[self.send(3) for _ in range(3)]
        page=self.call(4,'messages',room='scm',after=a,limit=1)
        self.assertEqual([m['id'] for m in page['messages']],[b])
        self.assertTrue(page['more_after'])
        self.assertEqual([m['id'] for m in self.call(4,'messages',room='scm',after=b)['messages']],[c])
    def test_mute_and_expiry(self):
        self.call(2,'mute',room='scm',uid=3,seconds=60)
        self.deny(403,3,'send',room='scm',body='test')
        self.now+=61; self.send(3)
    def test_reaction_idempotent(self):
        mid=self.send(3)
        for _ in range(2): self.call(4,'reaction',room='scm',id=mid,emoji='👍',add=True)
        self.assertEqual(self.call(3,'messages',room='scm')['messages'][0]['reactions'],{'👍':1})
        self.call(4,'reaction',room='scm',id=mid,emoji='👍',add=False)
        self.assertEqual(self.call(3,'messages',room='scm')['messages'][0]['reactions'],{})
    def test_page_and_search(self):
        a=self.send(3); b=self.call(3,'send',room='scm',body='unique')['id']
        page=self.call(3,'messages',room='scm',limit=1)
        self.assertEqual(page['messages'][0]['id'],b)
        self.assertEqual(self.call(3,'messages',room='scm',before=page['next_before'])['messages'][0]['id'],a)
        self.assertEqual(self.call(3,'messages',room='scm',search='unique')['messages'][0]['id'],b)
    def test_spam_limit(self):
        for _ in range(8): self.send(3)
        self.deny(429,3,'send',room='scm',body='test')
    def test_archive(self):
        rid=self.call(1,'create',title='R',kind='public')['room']
        self.deny(403,2,'archive',room=rid)
        self.call(1,'archive',room=rid)
        self.deny(404,3,'messages',room=rid)
        self.deny(403,1,'archive',room='scm')
    def test_delete_room_and_archive_cleanup(self):
        rid=self.call(1,'create',title='Test',kind='public')['room']
        mid=self.send(3,rid)
        self.call(4,'reaction',room=rid,id=mid,emoji='👍',add=True)
        self.deny(403,3,'delete_room',room=rid,confirm=True)
        self.deny(400,2,'delete_room',room=rid)
        self.deny(403,2,'delete_room',room='scm',confirm=True)
        self.call(2,'delete_room',room=rid,confirm=True)
        self.assertNotIn(rid,[r['id'] for r in self.call(3,'rooms')['rooms']])
        with self.engine.connect() as conn:
            self.assertIsNone(conn.scalar(select(MSG.c.id).where(MSG.c.room==rid)))
            self.assertIsNone(conn.scalar(select(REACT.c.message).where(REACT.c.message==mid)))
        archived=self.call(1,'create',title='Hidden',kind='public')['room']
        self.call(1,'archive',room=archived)
        self.assertIn(archived,[r['id'] for r in self.call(1,'archived_rooms')['rooms']])
        self.deny(403,2,'archived_rooms')
        self.call(1,'delete_room',room=archived,confirm=True)
        self.assertEqual(self.call(1,'archived_rooms')['rooms'],[])

    def test_live_roles(self):
        self.roles[2]='user'; self.deny(403,2,'clear',room='scm',confirm=True)
    def test_no_media(self):
        self.deny(400,3,'send',room='scm',body={'file':'x'})

class ChatIdentityTests(unittest.TestCase):
    def test_actor_snapshot_matches_live_access_checks_and_uses_two_queries(self):
        from sqlalchemy import event
        from sqlalchemy.orm import Session
        from models import Base, NicknameRegistry, Participant, Settings, BotUserBlock
        from party_android_store import AuthStore, digest
        from party_android_chat import actor_by_hash
        from account_access import native_access_reason
        with tempfile.TemporaryDirectory() as tmp:
            engine=create_engine('sqlite:///'+tmp+'/identity.db')
            try:
                Base.metadata.create_all(engine)
                with Session(engine) as s:
                    s.add(Participant(user_id=123,name='P',game_nickname='Player',game_tag='tag'))
                    s.commit()
                store=AuthStore(engine)
                c,p,_=store.begin();store.claim(c,123);store.approve(c,123)
                _,token,_=store.exchange(c,p)
                def check():
                    with Session(engine) as s:
                        denied=bool(native_access_reason(s,123))
                    with engine.connect() as conn:
                        if denied:
                            with self.assertRaises(ChatError):actor_by_hash(conn,digest(token))
                        else:
                            statements=[]
                            def capture(*args):statements.append(args[2])
                            event.listen(engine,'before_cursor_execute',capture)
                            try:self.assertEqual(actor_by_hash(conn,digest(token))[0],123)
                            finally:event.remove(engine,'before_cursor_execute',capture)
                            self.assertEqual(len(statements),2)
                check()
                # The existing token must stop working immediately while the
                # identity is frozen for account migration, without waiting
                # for a session expiry or permission-cache refresh.
                from party_android_recovery_barrier import freeze_writes, release_writes
                with engine.begin() as conn: freeze_writes(conn,'a'*32,123,456)
                check()
                with engine.begin() as conn: release_writes(conn,'a'*32,123,456)
                check()
                with Session(engine) as s:
                    s.query(Participant).filter_by(user_id=123).update({'external_member':True});s.commit()
                check()
                with Session(engine) as s:
                    s.add(NicknameRegistry(user_id=123,game_nickname='Registry',game_tag='valid'));s.commit()
                check()
                with Session(engine) as s:
                    s.add(Settings(key='manual_sanction_pending:123',value='1'));s.commit()
                check()
                with Session(engine) as s:
                    s.query(Settings).filter_by(key='manual_sanction_pending:123').delete()
                    s.add(BotUserBlock(user_id=123,admin_id=456));s.commit()
                check()
                with Session(engine) as s:
                    s.query(BotUserBlock).filter_by(user_id=123).delete()
                    s.query(NicknameRegistry).filter_by(user_id=123).delete()
                    s.query(Participant).filter_by(user_id=123).delete();s.commit()
                check()
            finally:engine.dispose()

    def test_real_registration_session_role_and_ban(self):
        from models import Base, NicknameRegistry, Settings, BotUserBlock
        from sqlalchemy.orm import Session
        from party_android_store import AuthStore, invalidate_generation
        from unittest.mock import patch
        from config import config
        with tempfile.TemporaryDirectory() as tmp:
            engine = create_engine('sqlite:///'+tmp+'/integration.db')
            try:
                Base.metadata.create_all(engine)
                with Session(engine) as s:
                    s.add(NicknameRegistry(user_id=123,game_nickname='Player',game_tag='tag'))
                    s.commit()
                store=AuthStore(engine)
                c,p,_=store.begin(); store.claim(c,123); store.approve(c,123)
                _,token,_=store.exchange(c,p)
                chat=Chat(engine)
                with patch.object(config,'ADMIN_IDS',[]):
                    self.assertFalse(chat.call(token,'rooms')['can_moderate'])
                    # Exercise the actual production metadata and authentication, not ROOM.metadata.
                    about=chat.call(token,'about_get')
                    self.assertTrue(about['automatic_ton'])
                    self.assertIn('@Scm_maria',[r['contact'] for r in about['team']])
                    self.assertFalse(about['can_edit'])
                    invoice=chat.call(token,'donation_invoice',{'amount':'1','consent':True})
                    self.assertEqual(chat.call(token,'about_get')['own'][0]['memo'],invoice['memo'])
                    self.assertFalse(chat.call(token,'about_get')['donations'])
                    from party_android_ton import pending_start
                    self.assertIsNotNone(pending_start(engine,time.time()))

                    chat.call(token,'send',{'room':'scm','body':'hello','uid':456,'role':'superadmin'})
                    m=chat.call(token,'messages',{'room':'scm'})['messages'][0]
                    self.assertEqual((m['uid'],m['role'],m['nickname']),(123,'user','Player'))
                    with Session(engine) as s:
                        s.add(Settings(key='dynamic_admin_ids',value='123')); s.commit()
                    self.assertTrue(chat.call(token,'rooms')['can_moderate'])
                    with Session(engine) as s:
                        s.query(Settings).filter_by(key='dynamic_admin_ids').delete(); s.commit()
                    self.assertFalse(chat.call(token,'rooms')['can_moderate'])
                    with Session(engine) as s:
                        s.add(BotUserBlock(user_id=123,admin_id=456)); invalidate_generation(s,123); s.commit()
                    with self.assertRaises(ChatError) as err: chat.call(token,'rooms')
                    self.assertEqual(err.exception.status,403)
                    with Session(engine) as s:
                        s.query(BotUserBlock).filter_by(user_id=123).delete(); s.commit()
                    with self.assertRaises(ChatError) as err: chat.call(token,'rooms')
                    self.assertEqual(err.exception.status,403)
            finally:
                engine.dispose()

if __name__=='__main__': unittest.main()
