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
