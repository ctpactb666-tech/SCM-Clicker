"""Production aiohttp routes and wallet, two signed clients, SQLite or PostgreSQL.
Runs in its own process/database so it cannot patch other regression modules.
"""
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlencode
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from aiohttp.test_utils import TestClient, TestServer
from models import Base, engine, SessionLocal, NicknameRegistry, PlusPoint, Settings
from clicker_api import make_app, core_chat_id
from roulette import _wallet_read
from slots import set_public


def signed(uid):
    fields={'auth_date':str(int(time.time())),'user':json.dumps({'id':uid,'first_name':'Poker Test'})}
    secret=hmac.new(b'WebAppData',os.environ['BOT_TOKEN'].encode(),hashlib.sha256).digest()
    fields['hash']=hmac.new(secret,'\n'.join(k+'='+fields[k] for k in sorted(fields)).encode(),hashlib.sha256).hexdigest()
    return {'X-Telegram-Init-Data':urlencode(fields)}


async def main():
    Base.metadata.create_all(engine)
    application=make_app();set_public(True)
    with SessionLocal() as db:
        cid=core_chat_id(db)
        for uid in (201,202,203):
            db.add(NicknameRegistry(user_id=uid,game_nickname='SCM '+str(uid),game_tag='tag'+str(uid)))
            db.add(PlusPoint(chat_id=cid,giver_id=1,receiver_id=uid,amount=10000,reason='poker_test_seed'))
        db.commit()
    client=TestClient(TestServer(application));await client.start_server()
    async def get(uid):
        resp=await client.get('/api/poker/state',headers=signed(uid));assert resp.status==200,await resp.text()
        return await resp.json()
    async def post(uid,data):
        resp=await client.post('/api/poker/action',json=data,headers=signed(uid));return resp.status,await resp.json()
    try:
        for path in ('/api/poker/state','/api/poker/action','/api/poker/admin'):
            response=await (client.get(path) if path.endswith('state') else client.post(path,json={}))
            assert response.status==401,(path,await response.text())
        with SessionLocal() as db:db.add(Settings(key='active_profile_201',value='2'));db.commit()
        response=await client.get('/api/poker/state',headers=signed(201));assert response.status==403
        with SessionLocal() as db:db.query(Settings).filter_by(key='active_profile_201').delete();db.commit()
        tickets={uid:{'action':'join','table_id':1,'seat':0,'amount':1000,'request_key':('join_'+str(uid)).ljust(20,'_')} for uid in (201,202)}
        replies=await asyncio.gather(*(post(uid,tickets[uid]) for uid in (201,202)))
        assert sorted(status for status,_ in replies)==[200,409],replies
        first=(201,202)[next(i for i,(status,_) in enumerate(replies) if status==200)]
        other=403-first
        assert (await post(first,tickets[first]))[0]==200
        status,result=await post(other,{'action':'join','table_id':1,'seat':1,'amount':1000,'request_key':'join_other_1234567890'})
        assert status==200,result
        a=await get(first);b=await get(other);watcher=await get(203)
        assert len(a['tables'][0]['seats'][0]['cards'])==2
        assert a['tables'][0]['seats'][1]['cards']==[]
        assert b['tables'][0]['seats'][0]['cards']==[]
        assert all(not p['cards'] for p in watcher['tables'][0]['seats'] if p)
        assert '"deck"' not in json.dumps(a)
        # Re-create the actual app while funds and a hand are in flight.
        await client.close();client=TestClient(TestServer(make_app()));await client.start_server()
        a=await get(first);t=a['tables'][0]
        ticket={'action':'call','table_id':1,'version':t['version'],'hand_id':t['hand']['id'],'request_key':'call_retry_1234567890'}
        replay=await asyncio.gather(post(first,ticket),post(first,ticket))
        assert all(status==200 for status,_ in replay),replay
        assert all(result['tables'][0]['hand']['pot']==100 for _,result in replay)
        t=(await get(other))['tables'][0]
        status,done=await post(other,{'action':'fold','table_id':1,'version':t['version'],'hand_id':t['hand']['id'],'request_key':'fold_123456789012345'})
        assert status==200,done
        assert done['tables'][0]['last_result']['revealed']=={}
        for uid in (first,other):
            status,result=await post(uid,{'action':'leave','table_id':1,'request_key':('leave_'+str(uid)).ljust(20,'_')})
            assert status==200,result
        with SessionLocal() as db:
            assert _wallet_read(db,first)==10050,_wallet_read(db,first)
            assert _wallet_read(db,other)==9950,_wallet_read(db,other)
            assert sum(_wallet_read(db,uid) for uid in (201,202,203))==30000
        print('Live '+engine.dialect.name+': signed identities, primary-only guard, concurrent seat/join, hidden cards, restart, duplicate action and shared-wallet cash-out passed')
    finally:await client.close()


asyncio.run(main())
