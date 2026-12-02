import asyncio
import unittest
from sqlalchemy import create_engine,Column,Integer,String
from sqlalchemy.orm import declarative_base,Session
from party_android_collection_live import install_hooks,_subscribers,_lock

Base=declarative_base()
class Entry(Base):
    __tablename__='collection_entries'
    id=Column(Integer,primary_key=True)
    state=Column(String)
class Unrelated(Base):
    __tablename__='unrelated'
    id=Column(Integer,primary_key=True)

class CollectionLiveTests(unittest.IsolatedAsyncioTestCase):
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
