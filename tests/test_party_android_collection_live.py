import asyncio
import unittest
from sqlalchemy import create_engine,Column,Integer,String
from sqlalchemy.orm import declarative_base,Session
from party_android_collection_live import install_hooks,_subscribers,_lock,prepare_live_socket
from unittest.mock import AsyncMock, Mock

Base=declarative_base()
class Entry(Base):
    __tablename__='collection_entries'
    id=Column(Integer,primary_key=True)
    state=Column(String)
class Unrelated(Base):
    __tablename__='unrelated'
    id=Column(Integer,primary_key=True)

class CollectionLiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_disconnected_handshake_is_not_server_error(self):
        request=Mock(transport=None)
        ws=Mock(prepare=AsyncMock())
        self.assertFalse(await prepare_live_socket(request,ws))
        ws.prepare.assert_not_awaited()
        request.transport=Mock(is_closing=Mock(return_value=False))
        async def disconnect(_):
            request.transport=None
            raise AssertionError('transport is not None')
        ws.prepare.side_effect=disconnect
        self.assertFalse(await prepare_live_socket(request,ws))
        request.transport=Mock(is_closing=Mock(return_value=False))
        ws.prepare.side_effect=AssertionError('unrelated assertion')
        with self.assertRaises(AssertionError): await prepare_live_socket(request,ws)

    async def test_only_committed_collection_mutations_signal(self):
        install_hooks()
        engine=create_engine('sqlite://')
        Base.metadata.create_all(engine)
        signal=asyncio.Event()
        item=(asyncio.get_running_loop(),signal)
        with _lock: _subscribers.add(item)
        try:
            with Session(engine) as db:
                db.add(Unrelated(id=1));db.commit()
                await asyncio.sleep(0)
                self.assertFalse(signal.is_set())
                db.add(Entry(id=1,state='draft'));db.flush()
                await asyncio.sleep(0)
                self.assertFalse(signal.is_set())
                db.commit()
                await asyncio.wait_for(signal.wait(),1)
                signal.clear()
                row=db.get(Entry,1);row.state='review';db.flush();db.rollback()
                await asyncio.sleep(0)
                self.assertFalse(signal.is_set())
                row=db.get(Entry,1);row.state='review';db.commit()
                await asyncio.wait_for(signal.wait(),1)
                signal.clear()
                db.query(Entry).filter_by(id=1).update({'state':'approved'});db.commit()
                await asyncio.wait_for(signal.wait(),1)
        finally:
            with _lock: _subscribers.discard(item)
            engine.dispose()
