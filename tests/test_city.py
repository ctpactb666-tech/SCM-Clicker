"""Money, access, ownership, layout and multiplayer tests on isolated databases."""
import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker
import city
import models


class CityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///'+str(Path(self.temp.name)/'city.db'), connect_args={'timeout': 30})
        self.session = sessionmaker(bind=self.engine)
        models.Base.metadata.create_all(self.engine)
        city.Base.metadata.create_all(self.engine)
        self.patches = [patch.object(city, 'engine', self.engine), patch.object(city, 'SessionLocal', self.session),
                        patch('roulette.ROOT_IDS', {1}), patch('clicker_api.core_chat_id', return_value=-100)]
        for p in self.patches: p.start()
        with self.session() as db:
            db.add(models.Settings(key='dynamic_admin_ids',value='2'))
            for uid in (1,2,3):
                db.add(models.NicknameRegistry(user_id=uid,game_nickname='Игрок '+str(uid),game_tag='abc'+str(uid)))
                db.add(models.PlusPoint(chat_id=-100,giver_id=uid,receiver_id=uid,amount=100000,reason='test'))
            db.commit()
        self.seq=0

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.engine.dispose();self.temp.cleanup()

    def request(self, action, **kwargs):
        self.seq+=1
        return {'action': action,'request_key': 'test_request_key_'+str(self.seq),**kwargs}

    def buy(self,item,uid=1): return city.operate(uid,self.request('buy',item=item),now=100)

    def position(self,uid,x,y,scene='city',moved=100):
        city.operate(uid,now=100)
        with self.session() as db:
            row=db.get(city.CityPlayer,uid);row.x=x;row.y=y;row.scene=scene;row.moved=moved;db.commit()

    def test_default_closed_and_superadmin_only_toggle(self):
        for uid in (1,2):self.assertEqual(city.operate(uid,now=100)['balance'],100000)
        with self.assertRaises(PermissionError):city.operate(3)
        with self.assertRaises(PermissionError):city.set_public(2,True)
        city.set_public(1,True);self.assertEqual(city.operate(3)['self']['uid'],3)
        city.set_public(1,False)
        with self.assertRaises(PermissionError):city.operate(3,self.request('buy',item='plant'))
        city.init_city()
        with self.session() as db:self.assertFalse(city.public_enabled(db))

    def test_atomic_purchase_and_durable_idempotency(self):
        req=self.request('buy',item='studio')
        a=city.operate(1,req,100);b=city.operate(1,req,101)
        self.assertEqual(a['balance'],92000);self.assertEqual(b['balance'],92000)
        city.init_city();self.assertIn('studio',city.operate(1,now=102)['state']['homes'])
        with self.assertRaises(city.Conflict):city.operate(1,{**req,'item':'plant'},103)
        with self.session() as db:self.assertEqual(db.query(city.CityReceipt).count(),1)

    def test_concurrent_retries_only_debit_once(self):
        req=self.request('buy',item='sofa')
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:city.operate(1,req,100),range(8)))
        self.assertTrue(all(r['balance']==99550 for r in results))
        self.assertEqual(len(results[-1]['state']['furniture']),1)

    def test_insufficient_money_rolls_back_property_and_receipt(self):
        self.buy('penthouse');self.buy('loft')
        with self.assertRaises(ValueError):self.buy('sport')
        result=city.operate(1,now=101)
        self.assertEqual(result['balance'],0);self.assertEqual(result['state']['cars'],[])
        with self.session() as db:self.assertEqual(db.query(city.CityReceipt).count(),2)

    def test_client_price_and_reward_ignored(self):
        result=city.operate(1,self.request('buy',item='compact',price=0,amount=-9999999),100)
        self.assertEqual(result['balance'],97000)
        self.assertEqual(result['state']['cars'],['compact'])

    def test_guest_cannot_enter_closed_or_edit_owned_home(self):
        self.buy('studio');self.position(2,320,390)
        with self.assertRaises(PermissionError):city.operate(2,self.request('enter',owner=1,item='studio'),101)
        city.operate(1,self.request('privacy',item='studio',open=True),101)
        self.assertEqual(city.operate(2,self.request('enter',owner=1,item='studio'),102)['home']['owner'],1)
        with self.assertRaises(PermissionError):city.operate(2,self.request('layout',item='studio',layout=[],version=0),103)
        city.operate(1,self.request('privacy',item='studio',open=False),103)
        result=city.operate(2,{'action':'move','x':6.5,'y':8,'angle':0},104)
        self.assertEqual(result['self']['scene'],'city')

    def test_layout_overlap_wall_entry_and_missing_inventory(self):
        self.buy('studio');self.buy('sofa');self.buy('table')
        state=city.operate(1,now=101)['state']
        good=[{'id':1,'x':1,'y':1,'rotation':0},{'id':2,'x':6,'y':2,'rotation':1}]
        self.assertEqual(city.validate_layout(good,state,'studio'),good)
        for bad in ([{**good[0],'x':11}], [{**good[0],'id':50}],
                    [good[0],{**good[1],'x':1,'y':1}], [{**good[0],'x':6,'y':8}]):
            with self.assertRaises(ValueError):city.validate_layout(bad,state,'studio')
        r=city.operate(1,self.request('layout',item='studio',layout=good,version=state['version']),102)
        self.assertEqual(r['state']['homes']['studio']['layout'],good)
        with self.assertRaises(city.Conflict):city.operate(1,self.request('layout',item='studio',layout=[],version=state['version']),103)

    def test_small_objects_require_support(self):
        self.buy('studio');self.buy('table');self.buy('vase');state=city.operate(1,now=101)['state']
        table={'id':1,'x':1,'y':1,'rotation':0};vase={'id':2,'x':1,'y':1,'rotation':0}
        self.assertEqual(len(city.validate_layout([vase,table],state,'studio')),2)
        with self.assertRaises(ValueError):city.validate_layout([vase],state,'studio')

    def test_movement_rejects_teleport_nan_and_wall_crossing(self):
        self.position(1,600,900)
        r=city.operate(1,{'action':'move','x':900,'y':900,'angle':0},100.1)
        self.assertEqual(r['self']['x'],600)
        r=city.operate(1,{'action':'move','x':610,'y':900,'angle':0},101)
        self.assertEqual(r['self']['x'],610)
        with self.assertRaises(ValueError):city.operate(1,{'action':'move','x':float('nan'),'y':900},102)
        self.position(1,610,700)
        r=city.operate(1,{'action':'move','x':750,'y':700},102)
        self.assertEqual(r['self']['x'],610)

    def test_delivery_reward_requires_location_time_and_once_only(self):
        self.position(1,*city.DEPOT)
        city.operate(1,self.request('job_start'),101)
        with self.assertRaises(ValueError):city.operate(1,self.request('job_finish'),102)
        self.position(1,*city.DESTINATIONS[0])
        req=self.request('job_finish',reward=999999)
        a=city.operate(1,req,115);b=city.operate(1,req,116)
        self.assertEqual(a['balance'],100100);self.assertEqual(b['balance'],100100)
        self.assertEqual(b['state']['xp'],25)
        with self.assertRaises(ValueError):city.operate(1,self.request('job_finish'),117)

    def test_peers_same_scene_only_and_expire(self):
        city.operate(2,now=100)
        self.assertEqual(len(city.operate(1,now=101)['peers']),1)
        self.assertEqual(city.operate(1,now=111)['peers'],[])

    def test_car_purchase_drive_turn_exit_and_reload(self):
        bought = self.buy('compact')
        self.assertEqual(bought['balance'], 97000)
        driving = city.operate(1, self.request('drive', item='compact'), 101)
        self.assertEqual(driving['self']['driving'], 'compact')
        moved = city.operate(1, {'action': 'move', 'x': 960, 'y': 1080, 'angle': 0}, 102)
        self.assertEqual(moved['self']['x'], 960)
        turned = city.operate(1, {'action': 'move', 'x': 1000, 'y': 1120, 'angle': 0.785}, 103)
        self.assertAlmostEqual(turned['self']['angle'], 0.785)
        parked = city.operate(1, self.request('drive', item=''), 104)
        self.assertEqual(parked['self']['driving'], '')
        city.init_city()
        restored = city.operate(1, now=105)
        self.assertEqual(restored['state']['cars'], ['compact'])
        self.assertEqual(restored['balance'], 97000)

    def test_signed_action_api_purchase_and_insufficient_balance(self):
        import asyncio, time, hmac, hashlib, urllib.parse
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        import clicker_api
        values = {'auth_date': str(int(time.time())), 'user': json.dumps({'id': 1, 'first_name': 'User'})}
        secret = hmac.new(b'WebAppData', clicker_api.BOT_TOKEN.encode(), hashlib.sha256).digest()
        values['hash'] = hmac.new(secret, '\n'.join(k+'='+v for k,v in sorted(values.items())).encode(), hashlib.sha256).hexdigest()
        headers = {'X-Telegram-Init-Data': urllib.parse.urlencode(values)}
        async def action(data):
            req = SimpleNamespace(headers=headers, json=AsyncMock(return_value=data))
            response = await city.action_api(req)
            return response.status, json.loads(response.text)
        with patch('game_profile_access.BotSessionLocal', self.session):
            status, purchased = asyncio.run(action(self.request('buy', item='sport')))
            self.assertEqual(status, 200)
            self.assertEqual(purchased['balance'], 70000)
            self.assertIn('sport', purchased['state']['cars'])
            status, driving = asyncio.run(action(self.request('drive', item='sport')))
            self.assertEqual(status, 200)
            self.assertEqual(driving['self']['driving'], 'sport')
            self.buy('loft')
            status, rejected = asyncio.run(action(self.request('buy', item='penthouse')))
            self.assertEqual(status, 400)
            self.assertIn('Недостаточно', rejected['error'])
            self.assertEqual(city.operate(1)['balance'], 45000)

    def test_cannot_drive_other_car(self):
        self.buy('sport',2)
        with self.assertRaises(PermissionError):city.operate(1,self.request('drive',item='sport'),101)

    def test_signed_identity_and_live_profile_gate(self):
        import time, hmac, hashlib, urllib.parse
        from types import SimpleNamespace
        from aiohttp import web
        import clicker_api
        values={'auth_date':str(int(time.time())), 'user':json.dumps({'id':1,'first_name':'User'})}
        secret=hmac.new(b'WebAppData',clicker_api.BOT_TOKEN.encode(),hashlib.sha256).digest()
        values['hash']=hmac.new(secret,'\n'.join(k+'='+v for k,v in sorted(values.items())).encode(),hashlib.sha256).hexdigest()
        req=SimpleNamespace(headers={'X-Telegram-Init-Data':urllib.parse.urlencode(values)})
        with patch('game_profile_access.BotSessionLocal',self.session):
            self.assertEqual(city.principal(req),1)
            with self.session() as db:
                db.add(models.Settings(key='active_profile_1',value='2'));db.commit()
            with self.assertRaises(web.HTTPForbidden):city.principal(req)
        with self.assertRaises(web.HTTPUnauthorized):city.principal(SimpleNamespace(headers={}))

    def test_full_backup_restores_city_property_and_receipts(self):
        import sqlite3
        from combined_backup import create_combined_backup, restore_combined_backup_to_empty
        self.buy('studio');self.buy('sofa')
        clicker=Path(self.temp.name)/'clicker.db'
        with sqlite3.connect(clicker) as conn:conn.execute('CREATE TABLE fixture (id INTEGER PRIMARY KEY)')
        archive=Path(self.temp.name)/'backup.zip'
        manifest=create_combined_backup(self.engine,'sqlite:///'+str(clicker),archive)
        self.assertIn('scm_city_players',{r['name'] for r in manifest['bot']['tables']})
        restored=create_engine('sqlite:///'+str(Path(self.temp.name)/'restored.db'))
        try:
            models.Base.metadata.create_all(restored);city.Base.metadata.create_all(restored)
            restore_combined_backup_to_empty(restored,archive,Path(self.temp.name)/'restored-clicker.db')
            with sessionmaker(bind=restored)() as db:
                row=db.get(city.CityPlayer,1)
                self.assertIn('studio',json.loads(row.state)['homes'])
                self.assertEqual(len(json.loads(row.state)['furniture']),1)
                self.assertEqual(db.query(city.CityReceipt).count(),2)
                self.assertEqual(city._wallet_read(db,1),91550)
        finally:restored.dispose()


if __name__=='__main__':unittest.main()
