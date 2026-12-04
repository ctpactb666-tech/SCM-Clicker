import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from party_android_chat import Chat, ChatError, ROOM
from party_android_notifications import DEFAULTS, reminder_events


class NotificationsTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/db'); self.addCleanup(self.engine.dispose)
        ROOM.metadata.create_all(self.engine)
        self.now=1000
        def actor(conn,token):
            if token not in (1,2,3,4): raise ChatError('unauthorized',401)
            return token,{1:'superadmin',2:'admin'}.get(token,'user'),f'Player {token}'
        self.chat=Chat(self.engine,actor,lambda:self.now)
    def call(self,actor_id,action,**data): return self.chat.call(actor_id,action,data)
    def feed(self,uid): return self.call(uid,'notifications')['notifications']
    def send(self,uid,room='scm'): return self.call(uid,'send',room=room,body='private body')['id']
    def test_defaults_and_persistence(self):
        self.assertEqual(self.call(3,'notification_settings')['settings'],DEFAULTS)
        self.call(3,'notification_settings_set',chat=False,sound=False)
        self.assertFalse(self.call(3,'notification_settings')['settings']['chat'])
        self.assertTrue(self.call(4,'notification_settings')['settings']['chat'])
    def test_notification_reads_do_not_take_writer_lock_or_create_room(self):
        from sqlalchemy import event, select
        statements = []
        def capture(conn, cursor, statement, params, context, executemany):
            statements.append(statement.strip().upper())
        event.listen(self.engine, "before_cursor_execute", capture)
        try:
            self.assertEqual(self.feed(3), [])
            self.call(3, 'notification_settings')
            self.call(3, 'realtime_state')
        finally:
            event.remove(self.engine, "before_cursor_execute", capture)
        self.assertNotIn("BEGIN IMMEDIATE", statements)
        self.assertTrue(all(not sql.startswith(("INSERT ", "UPDATE ", "DELETE ")) for sql in statements))
        with self.engine.connect() as conn:
            self.assertIsNone(conn.scalar(select(ROOM.c.id).where(ROOM.c.id=='scm')))
        self.call(3, 'notification_settings_set', chat=False)
        self.assertFalse(self.call(3, 'notification_settings')['settings']['chat'])

    def test_disabled_chat_and_support_skip_unread_and_seen_queries(self):
        from sqlalchemy import event
        self.send(3)
        self.call(4,'notification_settings_set',chat=False,support=False,updates=False)
        reads=[]
        def capture(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                reads.append(statement.lower())
        event.listen(self.engine,'before_cursor_execute',capture)
        try:
            self.assertEqual(self.feed(4),[])
        finally:
            event.remove(self.engine,'before_cursor_execute',capture)
        self.assertFalse(any('party_chat_messages' in q or 'party_android_notification_seen' in q for q in reads))
        self.call(4,'notification_settings_set',chat=True)
        self.assertEqual(self.feed(4)[0]['count'],1)

    def test_strict_settings(self):
        for data in ({'chat':1},{'uid':4},{'sound':'false'},{}):
            with self.assertRaises(ChatError): self.call(3,'notification_settings_set',**data)
    def test_grouped_chat_and_short_preview(self):
        self.send(3); self.send(3); self.send(4)
        e=self.feed(4)[0]
        self.assertEqual(e['count'],2); self.assertEqual(e['body'],'private body'); self.assertFalse(e['read'])
        self.call(3,'send',room='scm',body='Один два три четыре пять')
        self.assertEqual(self.feed(4)[0]['body'],'Один два три…')
        self.assertEqual(self.feed(3)[0]['count'],1)
    def test_ack_idempotent_and_new_message(self):
        self.send(3); e=self.feed(4)[0]
        self.call(4,'notification_ack',id=e['id']); self.call(4,'notification_ack',id=e['id'])
        self.assertTrue(self.feed(4)[0]['read'])
        self.assertEqual(self.call(4,'notifications')['unread'],0)
        self.send(3); self.assertFalse(self.feed(4)[0]['read'])
    def test_private_room_access_and_removal(self):
        rid=self.call(1,'create',title='Secret',kind='private',members=[3])['room']
        self.send(1,rid); e=self.feed(3)[0]; self.assertEqual(e['room'],rid); self.assertEqual(e['body'],'Новые сообщения')
        self.assertEqual(self.feed(4),[]); self.assertEqual(self.feed(2),[])
        with self.assertRaises(ChatError): self.call(4,'notification_ack',id=e['id'])
        self.call(1,'members',room=rid,uid=3,add=False); self.assertEqual(self.feed(3),[])
    def test_support_separate_toggle(self):
        rid=self.call(3,'support')['room']; self.send(3,rid)
        self.assertEqual(self.feed(4),[]); self.assertEqual(self.feed(2)[0]['kind'],'support')
        self.call(2,'notification_settings_set',support=False); self.assertEqual(self.feed(2),[])
        self.send(2,rid); self.assertEqual(self.feed(3)[0]['kind'],'support')
    def test_read_delete_and_clear(self):
        m=self.send(3); self.call(4,'mark_read',room='scm',id=m); self.assertEqual(self.feed(4),[])
        m=self.send(3); self.call(3,'delete',room='scm',id=m); self.assertEqual(self.feed(4),[])
        self.send(3); self.call(2,'clear',room='scm',confirm=True); self.assertEqual(self.feed(4),[])
    def test_disabled_and_expired(self):
        self.send(3); self.call(4,'notification_settings_set',chat=False); self.assertEqual(self.feed(4),[])
        self.call(4,'notification_settings_set',chat=True); self.assertTrue(self.feed(4))
        self.now+=31*86400; self.assertEqual(self.feed(4),[])
    def test_reminders_windows_and_stable_key(self):
        ts=lambda h,m: datetime(2026,11,30,h,m,tzinfo=timezone.utc).timestamp()
        rounds=[(1,'14:00','round1'),(2,'14:15','round2')]
        e=reminder_events(ts(13,30),'UTC',rounds,DEFAULTS); self.assertEqual([(x['slot'],x['minutes']) for x in e],[(1,30)])
        self.assertEqual(e[0]['id'],reminder_events(ts(13,31),'UTC',rounds,DEFAULTS)[0]['id'])
        self.assertEqual([(x['slot'],x['minutes']) for x in reminder_events(ts(13,50),'UTC',rounds,DEFAULTS)],[(1,10),(2,30)])
        self.assertEqual(reminder_events(ts(14,15),'UTC',rounds,DEFAULTS),[])
        self.assertEqual(reminder_events(ts(13,30),'UTC',rounds,{**DEFAULTS,'reminder_30':False}),[])
    def test_five_minute_escalation(self):
        ts=lambda h,m: datetime(2026,11,30,h,m,tzinfo=timezone.utc).timestamp()
        rounds=[(1,'14:00','round1')]
        self.assertEqual([e['minutes'] for e in reminder_events(ts(13,55),'UTC',rounds,DEFAULTS)],[5])
        self.assertEqual(reminder_events(ts(13,55),'UTC',rounds,{**DEFAULTS,'reminder_10':False}),[])

    def test_staff_receipt_tasks_disappear_for_every_admin(self):
        from models import Base, Settings, Participant, ParticipantRole, CollectionSlot, CollectionEntry
        from party_android_notifications import handle, live_events
        Base.metadata.create_all(self.engine)
        now=datetime(2026,11,30,13,45,tzinfo=timezone.utc).timestamp()
        with Session(self.engine) as db:
            db.add_all([Settings(key='collection_open',value='1'),Settings(key='collection_1_collector_round_token',value='r1'),
                        Participant(user_id=3,name='P',pending_role=ParticipantRole.DONAT,receipt_status='pending',receipt_file_id='file1'),
                        CollectionSlot(slot_number=2,status='open',mode='live',settings_json='{"collector_round_token":"r2"}')])
            db.commit()
            slot=db.query(CollectionSlot).filter_by(slot_number=2).one()
            db.add(CollectionEntry(collection_id=slot.id,user_id=4,role='ruby',receipt_status='pending',receipt_file_id='file2'));db.commit()
        def feed(uid, staff):
            with self.engine.begin() as c:
                return handle(c,uid,staff,now,'notifications',{},live=live_events)
        from party_android_notifications import _open_rounds
        with patch('party_android_notifications._open_rounds',wraps=_open_rounds) as snapshot:
            a=feed(1,True)
            self.assertEqual(snapshot.call_count,1)
        b=feed(2,True)
        self.assertEqual(len(a['active_staff_tasks']),2)
        self.assertEqual(a['active_staff_tasks'],b['active_staff_tasks'])
        self.assertEqual(feed(3,False)['active_staff_tasks'],[])
        key=next(e['id'] for e in a['notifications'] if e['kind']=='staff_receipt' and e['slot']==1)
        with self.engine.begin() as c:
            handle(c,1,True,now,'notification_ack',{'id':key},live=live_events)
        self.assertFalse(next(e for e in feed(1,True)['notifications'] if e['id']==key)['read'])
        with Session(self.engine) as db:
            db.query(Participant).filter_by(user_id=3).update({'receipt_status':'approved'});db.commit()
        self.assertNotIn(key,feed(1,True)['active_staff_tasks'])
        self.assertNotIn(key,feed(2,True)['active_staff_tasks'])

    def test_authoritative_database_and_block(self):
        from models import Base, NicknameRegistry, Settings, Participant, CollectionSlot, CollectionEntry, BotUserBlock
        from party_android_store import AuthStore
        from config import config
        Base.metadata.create_all(self.engine)
        now=datetime(2026,11,30,13,45,tzinfo=timezone.utc)
        with Session(self.engine) as s:
            s.add_all([NicknameRegistry(user_id=123,game_nickname='P',game_tag='tag'),
                Participant(user_id=123,name='P',receipt_status='rejected',updated_at=now.replace(tzinfo=None)),
                Settings(key='primary_receipt_token:123',value='proof'),Settings(key='party_time',value='14:00'),
                Settings(key='collection_open',value='1'),Settings(key='collection_1_collector_round_token',value='r1'),
                CollectionSlot(slot_number=2,status='open',mode='live',settings_json='{"start_time":"14:15","collector_round_token":"r2"}')]); s.commit()
            slot=s.query(CollectionSlot).filter_by(slot_number=2).one()
            s.add(CollectionEntry(collection_id=slot.id,user_id=777,receipt_status='approved',receipt_file_id='other',approved_at=now.replace(tzinfo=None))); s.commit()
        auth=AuthStore(self.engine); c,p,_=auth.begin(); auth.claim(c,123); auth.approve(c,123); _,token,_=auth.exchange(c,p)
        chat=Chat(self.engine,clock=lambda:now.timestamp())
        with patch.object(config,'BOT_TIMEZONE','UTC'):
            events=chat.call(token,'notifications')['notifications']; self.assertEqual({(e['kind'],e['slot']) for e in events},{('reminder',1),('reminder',2),('receipt',1)})
            self.assertEqual(next(e for e in events if e['kind']=='receipt')['status'],'rejected')
            with Session(self.engine) as s:
                s.add(Settings(key='collection_test_mode',value='1')); s.query(CollectionSlot).filter_by(slot_number=2).update({'status':'closed'}); s.commit()
            self.assertEqual([e['kind'] for e in chat.call(token,'notifications')['notifications']],['receipt'])
            with Session(self.engine) as s: s.add(BotUserBlock(user_id=123,admin_id=1)); s.commit()
            with self.assertRaises(ChatError): chat.call(token,'notifications')
