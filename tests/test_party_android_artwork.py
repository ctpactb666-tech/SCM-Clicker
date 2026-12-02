import io
import unittest
from sqlalchemy import create_engine, select, func
from PIL import Image
from models import Base
from party_android_artwork import Artwork
from party_android_chat import ChatError

class ArtworkTests(unittest.TestCase):
    def test_reject_truncated_video(self):
        from party_android_artwork import validate_media
        with self.assertRaises(ChatError):
            validate_media(b'\x00\x00\x00\x10ftypisom0000')
        with self.assertRaises(ChatError):
            validate_media(b'not a media file')

    def test_event_artwork_is_bound_to_active_event(self):
        from models import Giveaway
        from sqlalchemy import insert, update
        engine=create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.tables['party_android_artwork'].create(engine)
        Giveaway.__table__.create(engine)
        service=Artwork(engine,lambda c,t:(1,'superadmin' if t=='root' else 'user','Test'))
        with engine.begin() as c:
            c.execute(insert(Giveaway.__table__).values(id=1,is_active=True))
        buf=io.BytesIO()
        Image.new('RGB',(16,16),'blue').save(buf,format='JPEG')
        rev=service.call('root','upload',0,raw=buf.getvalue(),event_id=1)['draft']['revision']
        service.call('root','activate',0,rev,confirm=True,event_id=1)
        self.assertEqual(service.call('user','status',0,event_id=1)['active']['revision'],rev)
        with self.assertRaises(ChatError):service.call('user','status',0,event_id=2)
        with engine.begin() as c:
            c.execute(update(Giveaway.__table__).values(is_active=False))
            c.execute(insert(Giveaway.__table__).values(id=2,is_active=True))
        self.assertIsNone(service.call('user','status',0,event_id=2)['active'])
        with self.assertRaises(ChatError):service.call('user','active_media',0,rev,event_id=1)
        service.call('root','upload',0,raw=buf.getvalue(),event_id=2)
        with engine.connect() as c:
            self.assertEqual(c.scalar(select(func.count()).select_from(Base.metadata.tables['party_android_artwork'])),1)

    def test_replace_and_permissions(self):
        engine=create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.tables['party_android_artwork'].create(engine)
        service=Artwork(engine,lambda c,t:(1,'superadmin' if t=='root' else 'user','Test'))
        def upload(slot,color):
            buf=io.BytesIO()
            Image.new('RGB',(16,16),color).save(buf,format='JPEG')
            return service.call('root','upload',slot,raw=buf.getvalue())['draft']['revision']
        first=upload(1,'red')
        service.call('root','activate',1,first,confirm=True)
        second=upload(2,'green')
        service.call('root','activate',2,second,confirm=True)
        stale=upload(1,'blue')
        new=upload(1,'yellow')
        with self.assertRaises(ChatError): service.call('root','draft_media',1,stale)
        with self.assertRaises(ChatError): service.call('user','draft_media',1,new)
        with self.assertRaises(ChatError): service.call('user','activate',1,new,confirm=True)
        self.assertEqual(service.call('user','status',1)['active']['revision'],first)
        self.assertIsNone(service.call('user','status',1)['draft'])
        service.call('root','activate',1,new,confirm=True)
        with self.assertRaises(ChatError): service.call('root','active_media',1,first)
        self.assertEqual(service.call('user','status',2)['active']['revision'],second)
        with engine.connect() as c:
            self.assertEqual(c.scalar(select(func.count()).select_from(Base.metadata.tables['party_android_artwork'])),2)
        service.call('root','reset',1,new,confirm=True)
        self.assertIsNone(service.call('user','status',1)['active'])
