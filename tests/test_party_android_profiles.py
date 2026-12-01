import base64
import io
import tempfile
import unittest
from PIL import Image
from sqlalchemy import create_engine
from party_android_chat import Chat, ChatError, ROOM


def avatar(size=(512, 320), fmt='PNG'):
    b=io.BytesIO(); Image.new('RGB',size,'green').save(b,format=fmt)
    return base64.b64encode(b.getvalue()).decode()


class ProfileTests(unittest.TestCase):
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
    def deny(self,status,actor_id,action,**data):
        with self.assertRaises(ChatError) as err: self.call(actor_id,action,**data)
        self.assertEqual(err.exception.status,status)
    def send(self,uid,room='scm'): return self.call(uid,'send',room=room,body='hello')['id']
    def unread(self,uid,room='scm'):
        return next(r['unread'] for r in self.call(uid,'rooms')['rooms'] if r['id']==room)
    def test_avatar_roundtrip_normalized_and_replace(self):
        first=self.call(3,'avatar_set',avatar=avatar())['avatar_version']
        result=self.call(3,'avatar_get')
        with Image.open(io.BytesIO(base64.b64decode(result['avatar']))) as im:
            self.assertEqual((im.format,im.size),('JPEG',(256,256)))
            self.assertFalse(im.getexif())
        self.assertEqual(result['avatar_version'],first)
        self.now+=6
        self.assertNotEqual(first,self.call(3,'avatar_set',avatar=avatar())['avatar_version'])
        self.now+=6
        self.call(3,'avatar_set',avatar=None)
        self.assertIsNone(self.call(3,'avatar_get')['avatar'])
    def test_avatar_persists_across_service_restart(self):
        version=self.call(3,'avatar_set',avatar=avatar())['avatar_version']
        restarted=Chat(self.engine,self.chat.actor,lambda:self.now+10)
        self.assertEqual(restarted.call(3,'profile')['avatar_version'],version)
        self.assertEqual(restarted.call(3,'avatar_get')['avatar_version'],version)
        self.assertTrue(restarted.call(3,'avatar_get')['avatar'])
        self.assertIsNone(restarted.call(4,'avatar_get')['avatar'])

    def test_avatar_rejects_invalid_and_large(self):
        for value in ('not b64!', 'YQ==', 'a'*350000, avatar((2049,1)),avatar(fmt='GIF')):
            self.deny(400,3,'avatar_set',avatar=value)
        self.deny(400,3,'avatar_set')
        self.call(3,'avatar_set',avatar=avatar())
        self.deny(429,3,'avatar_set',avatar=avatar())
    def test_private_avatar_acl_and_moderation(self):
        rid=self.call(1,'create',title='private',kind='private',members=[2,3])['room']
        self.call(3,'avatar_set',avatar=avatar()); self.send(3,rid)
        self.deny(404,4,'avatar_get',room=rid,uid=3)
        self.deny(404,4,'avatar_get',room='scm',uid=3)
        self.assertTrue(self.call(2,'avatar_get',room=rid,uid=3)['avatar'])
        self.deny(403,3,'avatar_remove',room=rid,uid=3)
        self.call(2,'avatar_remove',room=rid,uid=3)
        self.assertIsNone(self.call(3,'avatar_get')['avatar'])
        self.assertEqual(self.call(2,'audit',room=rid)['audit'][0]['action'],'avatar_remove')
    def test_presence_expiry_and_message_metadata(self):
        self.call(3,'heartbeat'); self.send(3)
        version=self.call(3,'avatar_set',avatar=avatar())['avatar_version']
        row=self.call(4,'messages',room='scm')['messages'][0]
        self.assertTrue(row['online']); self.assertEqual(row['avatar_version'],version)
        self.now+=91
        self.assertFalse(self.call(4,'messages',room='scm')['messages'][0]['online'])
    def test_room_metadata_permissions(self):
        rid=self.call(1,'create',title='room',kind='closed',members=[3])['room']
        self.deny(403,3,'room_details',room=rid,description='X')
        self.deny(403,1,'room_details',room='scm',description='X')
        self.call(1,'room_details',room=rid,description='Discussion')
        self.call(1,'room_avatar_set',room=rid,avatar=avatar())
        row=next(r for r in self.call(3,'rooms')['rooms'] if r['id']==rid)
        self.assertEqual(row['description'],'Discussion'); self.assertTrue(row['avatar_version'])
        self.assertTrue(self.call(3,'room_avatar_get',room=rid)['avatar'])
        self.deny(404,4,'room_avatar_get',room=rid)
    def test_unread_own_read_and_clear(self):
        a=self.send(3); b=self.send(4); c=self.send(4)
        self.assertEqual(self.unread(3),2); self.assertEqual(self.unread(4),1)
        self.call(3,'mark_read',room='scm',id=b)
        self.assertEqual(self.unread(3),1)
        self.assertEqual(self.call(3,'mark_read',room='scm',id=a)['last_read'],b)
        self.call(4,'delete',room='scm',id=c)
        self.assertEqual(self.unread(3),0)
        self.call(2,'clear',room='scm',confirm=True)
        self.assertEqual(self.unread(4),0)
    def test_read_is_room_scoped_and_cannot_skip_future(self):
        rid=self.call(3,'support')['room']; mid=self.send(3,rid)
        self.deny(404,3,'mark_read',room='scm',id=mid)
        self.deny(404,3,'mark_read',room='scm',id=999999)
        self.deny(404,4,'mark_read',room=rid,id=mid)
    def test_revisions_changes_and_unchanged(self):
        self.assertFalse(self.call(3,'sync',room='scm',revision=0)['changed'])
        mid=self.send(3)
        revision=self.call(4,'sync',room='scm',revision=0)['revision']
        self.assertEqual(revision,1)
        self.assertFalse(self.call(4,'sync',room='scm',revision=revision)['changed'])
        self.call(3,'edit',room='scm',id=mid,body='new')
        self.assertTrue(self.call(4,'sync',room='scm',revision=revision)['changed'])
        self.call(3,'delete',room='scm',id=mid)
        self.assertEqual(self.call(4,'messages',room='scm')['revision'],3)
    def test_existing_db_upgrade(self):
        # The three new tables are additive and do not alter the existing message schema.
        from party_android_chat import PROFILE, DETAILS, READ
        for table in (PROFILE,DETAILS,READ): table.drop(self.engine)
        ROOM.metadata.create_all(self.engine)
        self.call(3,'heartbeat'); self.send(3)
        self.assertEqual(self.unread(4),1)
    def test_profile_role_server_side(self):
        row=self.call(3,'profile',uid=1,role='superadmin')
        self.assertEqual((row['uid'],row['role'],row['nickname']),(3,'user','Player 3'))
        self.deny(401,999,'heartbeat')
