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
                        patch('roulette.ROOT_IDS', {1}), patch('clicker_api.core_chat_id', return_value=-100),
                        patch('clicker_api.BOT_TOKEN', '123456789:TEST_ONLY_CITY_HMAC_KEY_NOT_REAL')]
        for p in self.patches: p.start()
        with self.session() as db:
            db.add(models.Settings(key='dynamic_admin_ids',value='2'))
            for uid in (1,2,3):
                db.add(models.NicknameRegistry(user_id=uid,game_nickname='Игрок '+str(uid),game_tag='abc'+str(uid)))
                db.add(models.PlusPoint(chat_id=-100,giver_id=uid,receiver_id=uid,amount=100000,reason='test'))
            db.commit()
        self.seq=0
        # Physics scenarios begin on the same empty street; real first entry is tested separately.
        self.position(1,900,1080)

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

    def test_sanctioned_player_cannot_recreate_city_state(self):
        city.set_public(1,True)
        with self.session() as db:
            db.add(models.Settings(key='manual_sanction_pending:3',value='1'))
            db.commit()
        with self.assertRaises(PermissionError):city.operate(3,now=101)
        with self.assertRaises(PermissionError):city.operate_boxing(3,now=101)
        with self.session() as db:self.assertIsNone(db.get(city.CityPlayer,3))

    def test_council_entry_is_staff_only_and_exit_returns_to_door(self):
        city.set_public(1,True)
        for uid in (1,2,3):self.position(uid,*city.spaces.door())
        with self.assertRaises(PermissionError):city.operate(3,self.request('council_enter'),101)
        for uid in (1,2):
            result=city.operate(uid,self.request('council_enter'),101)
            self.assertEqual(result['self']['scene'],'council');self.assertEqual(result['space']['w'],24)
            moved=city.operate(uid,{'action':'move','x':12,'y':12,'angle':0},102)
            self.assertEqual(moved['self']['y'],12)
            out=city.operate(uid,self.request('exit'),103)
            self.assertEqual(out['self']['scene'],'city');self.assertEqual([out['self']['x'],out['self']['y']],city.spaces.door())

    def test_revoked_admin_is_removed_from_council(self):
        city.set_public(1,True);self.position(2,*city.spaces.door());city.operate(2,self.request('council_enter'),101)
        with self.session() as db:db.query(models.Settings).filter_by(key='dynamic_admin_ids').one().value='';db.commit()
        self.assertEqual(city.operate(2,now=102)['self']['scene'],'city')

    def test_vending_location_energy_money_and_retry(self):
        self.position(1,*city.spaces.door());city.operate(1,self.request('council_enter'),101)
        with self.session() as db:
            row=db.get(city.CityPlayer,1);row.x,row.y=3,4.7;state=json.loads(row.state);state['energy']=30;row.state=city.encode(state);db.commit()
        request=self.request('vending_buy',machine='coffee',expected_price=80)
        result=city.operate(1,request,102)
        self.assertEqual(result['self']['energy'],50);self.assertEqual(result['balance'],99920)
        again=city.operate(1,request,103);self.assertEqual(again['self']['energy'],50);self.assertEqual(again['balance'],99920)
        with self.assertRaises(ValueError):city.operate(1,self.request('vending_buy',machine='snack',expected_price=20),104)
        self.position(1,7,4.7,scene='council')
        result=city.operate(1,self.request('vending_buy',machine='snack',expected_price=20),105)
        self.assertEqual(result['state']['consumables']['chocolate_10'],1)
        self.assertEqual(result['balance'],99900)

    def test_park_benches_clear_paths_and_larger_pond(self):
        pond=next(b for b in city.LANDMARKS if b['kind']=='waterfront')
        self.assertGreaterEqual(pond['w']*pond['h'],60000)
        # Main promenade, central paths, and NPC strolling tracks stay clear.
        for bench in city.BENCHES:
            self.assertGreater(abs(bench['x']-1775),45)
            self.assertGreater(abs(bench['x']-2250),45)
            self.assertGreater(abs(bench['y']-1520),35)
            self.assertGreater(abs(bench['y']-1176),25)
            self.assertTrue(city.city_free(bench['x'],bench['y']))
            self.assertFalse(pond['x']-25<bench['x']<pond['x']+pond['w']+25 and pond['y']-20<bench['y']<pond['y']+pond['h']+20)

    def test_impound_fence_and_entry_have_matching_collision_geometry(self):
        p=city.IMPOUND
        self.assertFalse(city.city_free(p['x']+3,p['y']+90))
        self.assertFalse(city.city_free(p['x']+p['w']-3,p['y']+90))
        self.assertTrue(city.city_free(900,p['y']+p['h']))
        self.assertTrue(city.city_free(900,p['y']+p['h']+18))
        self.assertTrue(any(r['kind']=='street' and r['x1']==610 and r['y1']<1800<r['y2'] and r['half']>=45 for r in city.ROADS))
        self.assertEqual(len([b for b in city.PARKING if b.get('venue')=='impound']),2)

    def test_every_pump_has_a_wide_continuous_drivable_approach(self):
        for pump in city.FUEL_PUMPS:
            self.assertTrue(any(r['kind']=='driveway' and r['x1']==pump['x'] and r['half']>=40 for r in city.ROADS))
            for y in range(1365,1506,5):self.assertTrue(city.city_free(pump['x'],y),(pump['id'],y))

    def test_service_car_emerges_only_once_per_five_minute_cycle(self):
        definition=next(v for v in city.TRAFFIC if v.get('service_cycle'))
        self.assertEqual(definition['service_cycle'],300)
        self.assertFalse(city.world.motion(definition,302)['active'])
        first=city.world.motion(definition,304)
        later=city.world.motion(definition,310)
        self.assertTrue(first['active']);self.assertTrue(later['active'])
        self.assertGreater(later['y'],first['y'])
        self.assertFalse(city.world.motion(definition,391)['active'])
        self.assertFalse(any(v['item']==definition['item'] for v in city.traffic_at(391)))
        again=city.world.motion(definition,604)
        self.assertAlmostEqual(first['x'],again['x']);self.assertAlmostEqual(first['y'],again['y'])

    def test_bench_action_can_stand_without_teleporting_or_extra_recovery(self):
        b=city.BENCHES[0];self.position(1,b['x'],b['y'])
        city.operate(1,self.request('sit',bench=b['id']),101)
        stood=city.operate(1,self.request('stand'),102)
        self.assertIsNone(stood['self']['pose']);self.assertNotIn('rest',stood['state'])
        self.assertEqual(stood['self']['x'],b['x']);self.assertEqual(stood['self']['y'],b['y'])

    def test_bench_recovers_five_health_per_complete_minute_and_stops_on_movement(self):
        self.position(1,city.BENCHES[0]['x'],city.BENCHES[0]['y'])
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['health']=60;row.state=city.encode(state);db.commit()
        request=self.request('sit',bench=0);city.operate(1,request,101)
        self.assertEqual(city.operate(1,now=160.9)['self']['health'],60)
        self.assertEqual(city.operate(1,now=161)['self']['health'],65)
        self.assertEqual(city.operate(1,request,162)['self']['health'],65)
        self.assertEqual(city.operate(1,now=221)['self']['health'],70)
        city.operate(1,{'action':'move','x':1340,'y':1185,'angle':0},222)
        self.assertEqual(city.operate(1,now=400)['self']['health'],70)

    def test_sleep_is_anchored_to_bed_and_restores_only_ten_energy_per_minute(self):
        self.buy('studio');self.buy('bed')
        state=city.operate(1,now=101)['state'];bed=state['furniture'][0]['id']
        city.operate(1,self.request('layout',item='studio',version=state['version'],layout=[{'id':bed,'x':2,'y':2,'rotation':0}]),102)
        self.position(1,3,5.5,scene='home:1:studio')
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['energy']=40;row.state=city.encode(state);db.commit()
        req=self.request('furniture_rest',placed=bed);result=city.operate(1,req,104)
        self.assertEqual(result['self']['pose'],'sleep');self.assertEqual([result['self']['x'],result['self']['y']],[3,3.5])
        self.assertEqual(city.operate(1,now=164)['self']['energy'],50)
        self.assertEqual(city.operate(1,req,165)['self']['energy'],50)
        self.assertEqual(city.operate(1,now=224)['self']['energy'],60)
        result=city.operate(1,{'action':'move','x':3,'y':5.7,'angle':0},225)
        self.assertIsNone(result['self']['pose']);self.assertNotIn('rest',result['state'])
        self.assertFalse(1.8<result['self']['x']<4.2 and 1.8<result['self']['y']<5.2)
        self.assertEqual(city.operate(1,now=400)['self']['energy'],60)

    def test_gang_badges_persist_and_only_superadmin_can_edit(self):
        city.operate(1,self.request('gang_create',name='Львы SCM',fee=10,emblem='lion',color='#d7ae61'),101)
        with self.session() as db:gid=db.query(city.CityGang.id).scalar();self.assertEqual(city.spaces.badges(db)[str(gid)]['emblem'],'lion')
        with self.assertRaises(PermissionError):city.operate(2,self.request('gang_badge',gang=gid,emblem='wolf',color='#5e87ac'),102)
        city.operate(1,self.request('gang_badge',gang=gid,emblem='wolf',color='#5e87ac'),103)
        with self.session() as db:self.assertEqual(city.spaces.badges(db)[str(gid)],{'emblem':'wolf','color':'#5e87ac'})
        with self.assertRaises(ValueError):city.operate(1,self.request('gang_badge',gang=gid,emblem='anything',color='#5e87ac'),104)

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
        self.assertGreater(r['self']['x'],610);self.assertLessEqual(r['self']['x'],666)
        self.assertEqual(r['state']['motion']['reason'],'wall')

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
        parked = city.operate(1, self.request('drive', item='', confirm_fine=True), 104)
        self.assertEqual(parked['self']['driving'], '')
        city.init_city()
        restored = city.operate(1, now=105)
        self.assertEqual(restored['state']['cars'], ['compact'])
        self.assertEqual(restored['balance'], 96000)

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

    def test_parked_vehicle_exit_reenter_and_cannot_take_someone_elses(self):
        self.buy('compact')
        city.operate(1, self.request('drive', item='compact'), 101)
        city.operate(1, {'action': 'move', 'x': 960, 'y': 1080, 'angle': 0}, 102)
        parked = city.operate(1, self.request('drive', item='', confirm_fine=True), 103)
        self.assertEqual(parked['self']['driving'], '')
        vehicle = next(v for v in parked['vehicles'] if v['owner'] == 1)
        self.assertEqual((vehicle['x'], vehicle['y']), (960, 1080))
        self.assertNotEqual((parked['self']['x'],parked['self']['y']),(vehicle['x'],vehicle['y']))
        city.init_city()
        seated = city.operate(1, self.request('drive', item='compact', nearby=True), 104)
        self.assertEqual(seated['self']['x'], 960)
        self.assertEqual(seated['self']['driving'], 'compact')
        self.assertEqual(seated['vehicles'], [])
        with self.assertRaises(PermissionError):
            city.operate(2, self.request('drive', item='compact', nearby=True), 104)
        city.operate(1, self.request('drive', item='', confirm_fine=True), 105)
        self.position(1, 1600, 1000)
        with self.assertRaises(ValueError):
            city.operate(1, self.request('drive', item='compact', nearby=True), 106)

    def test_old_car_inventory_gets_parking_without_schema_changes(self):
        city.operate(1, now=100)
        with self.session() as db:
            row = db.get(city.CityPlayer, 1)
            state = json.loads(row.state);state['cars'] = ['compact']
            row.state = city.encode(state);db.commit()
        result = city.operate(1, now=101)
        self.assertTrue(any(v['item'] == 'compact' for v in result['vehicles']))
        self.assertEqual(result['balance'], 100000)

    def test_local_speech_addressed_nearby_expires_and_does_not_spend(self):
        self.position(1, 900, 1080);self.position(2, 940, 1080)
        phrase = self.request('say', target=2, text='Привет, Макс!')
        own = city.operate(1, phrase, 101)
        self.assertEqual(own['balance'], 100000)
        self.assertEqual(own['self']['speech']['text'], 'Привет, Макс!')
        result = city.operate(2, now=102)
        self.assertEqual(result['peers'][0]['speech']['to'], 'Игрок 2')
        self.assertEqual(result['peers'][0]['speech']['remaining_ms'], 8000)
        city.operate(1, phrase, 102)  # retry does not extend or duplicate speech
        with self.session() as db:
            row = db.get(city.CityPlayer, 1)
            self.assertEqual(json.loads(row.state)['speech']['until'], 110)
        city.operate(1, now=111)
        result = city.operate(2, now=111)
        self.assertNotIn('speech', result['peers'][0])

    def test_local_speech_rate_limit_and_target_validation(self):
        self.position(1, 900, 1080);self.position(2, 940, 1080)
        city.operate(1, self.request('wave', target=2), 101)
        with self.assertRaises(ValueError):city.operate(1, self.request('say', text='spam'), 102)
        for target in (1, True, '2', 99):
            with self.assertRaises(ValueError):city.operate(1, self.request('say', text='hey', target=target), 104)
        for phrase in ('', 'x'*141, '\u202etext', 12):
            with self.assertRaises(ValueError):city.operate(1, self.request('say', text=phrase), 104)
        self.position(2, 1500, 1080)
        with self.assertRaises(ValueError):city.operate(1, self.request('say', text='hey', target=2), 104)

    def test_speech_not_visible_outside_nearby_range_or_in_other_scene(self):
        self.position(1, 900, 1080);self.position(2, 1500, 1080)
        city.operate(1, self.request('say', text='hello'), 101)
        distant = city.operate(2, now=102)
        self.assertNotIn('speech', distant['peers'][0])
        self.buy('studio')
        self.position(2, 6.5, 8, 'home:1:studio')
        # Closed guest is removed from the room before receiving a world snapshot.
        self.assertEqual(city.operate(2, now=103)['peers'], [])

    def test_city_size_landmarks_and_banks_have_no_entry_action(self):
        self.assertEqual((city.WIDTH, city.HEIGHT), (3000, 2700))
        self.assertLessEqual(len(city.BUILDINGS), 27)
        banks = [b for b in city.LANDMARKS if b['kind'] == 'bank']
        self.assertEqual({b['name'] for b in banks}, {'SCM БАНК', 'SCM Е-БАНК'})
        for b in banks:
            self.position(1, b['x']+b['w']/2, b['y']+b['h']+45)
            with self.assertRaises(ValueError):
                city.operate(1, self.request('enter', item=b['name']), 101)

    def test_avatar_clothing_purchase_equip_and_peer_appearance(self):
        with self.assertRaises(ValueError):self.buy('womens_skirt')
        city.operate(1, self.request('avatar', gender='female'), 100)
        self.buy('womens_skirt')
        dressed = city.operate(1, self.request('equip', item='womens_skirt'), 101)
        self.assertEqual(dressed['balance'], 99750)
        self.assertEqual(dressed['self']['appearance'], {'gender': 'female', 'outfit': 'womens_skirt'})
        with self.assertRaises(ValueError):self.buy('mens_suit')
        with self.assertRaises(PermissionError):city.operate(1, self.request('equip', item='womens_dress'), 102)
        with self.assertRaises(ValueError):city.operate(1, self.request('avatar', gender='unknown'), 102)
        with self.assertRaises(ValueError):city.operate(1, self.request('avatar', gender='male'), 102)
        other = city.operate(2, now=102)
        self.assertEqual(other['peers'][0]['appearance']['outfit'], 'womens_skirt')
        city.init_city()
        self.assertEqual(city.operate(1, now=103)['state']['wearing'], 'womens_skirt')

    def join_boxers(self):
        arena = next(b for b in city.LANDMARKS if b['kind'] == 'arena')
        for uid in (1, 2):self.position(uid, arena['x']+arena['w']/2, arena['y']+arena['h']+45)
        a = city.operate(1, self.request('boxing_join'), 101)
        self.assertEqual(a['boxing']['status'], 'waiting')
        b = city.operate(2, self.request('boxing_join'), 102)
        self.assertEqual(b['boxing']['status'], 'active')
        self.assertEqual([f['health'] for f in b['boxing']['fighters']], [100, 100])
        return b

    def test_boxing_two_players_health_guard_dodge_and_no_money(self):
        self.join_boxers()
        with self.assertRaises(ValueError):city.operate(1, self.request('boxing_jab'), 103)
        city.operate(1, self.request('boxing_jab', damage=1000), 106)
        jab = city.operate(1, now=106.17)
        self.assertEqual(jab['boxing']['fighters'][1]['health'], 92)
        with self.assertRaises(ValueError):city.operate(1, self.request('boxing_jab'), 106.1)
        city.operate(1, self.request('boxing_step', direction=1), 106.8)
        city.operate(2, self.request('boxing_guard'), 107)
        city.operate(1, self.request('boxing_heavy'), 107.2)
        blocked = city.operate(1, now=107.5)
        self.assertEqual(blocked['boxing']['fighters'][1]['health'], 88)
        city.operate(2, self.request('boxing_dodge'), 109)
        city.operate(1, self.request('boxing_jab'), 109.1)
        dodged = city.operate(1, now=109.3)
        self.assertEqual(dodged['boxing']['fighters'][1]['health'], 88)
        self.assertEqual(dodged['balance'], 100000)
        other = city.operate(2, now=109.4)
        self.assertEqual(other['boxing']['fighters'][1]['health'], 88)

    def test_boxing_win_and_return_to_city(self):
        self.join_boxers()
        city.operate(1, self.request('boxing_step', direction=1), 105.5)
        for i in range(6):
            city.operate(1, self.request('boxing_heavy'), 106+i*4)
            result = city.operate(1, now=106.3+i*4)
        self.assertEqual(result['boxing']['status'], 'finished')
        self.assertEqual(result['boxing']['winner'], 1)
        self.assertEqual(result['boxing']['fighters'][1]['health'], 0)
        exited = city.operate(1, self.request('boxing_leave'), 132)
        self.assertIsNone(exited['boxing'])
        self.assertEqual(exited['self']['scene'], 'city')
        self.assertEqual(exited['balance'], 100000)

    def test_boxing_join_concurrency_creates_one_match_and_hit_retry_once(self):
        arena = next(b for b in city.LANDMARKS if b['kind'] == 'arena')
        for uid in (1, 2):self.position(uid, arena['x']+arena['w']/2, arena['y']+arena['h']+45)
        reqs = {uid:self.request('boxing_join') for uid in (1,2)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda uid:city.operate(uid, reqs[uid], 101), (1,2)))
        with self.session() as db:
            self.assertEqual(db.query(city.CityBoxing).count(), 1)
            self.assertEqual(db.query(city.CityBoxing).one().status, 'active')
        req = self.request('boxing_jab')
        a = city.operate(1, req, 106);b = city.operate(1, req, 106.1)
        hp_a = {f['uid']: f['health'] for f in a['boxing']['fighters']}
        hp_b = {f['uid']: f['health'] for f in b['boxing']['fighters']}
        self.assertEqual(hp_a, hp_b)
        self.assertEqual(hp_b[2], 100)
        resolved = city.operate(1, now=106.2)
        self.assertEqual({f['uid']:f['health'] for f in resolved['boxing']['fighters']}[2], 92)

    def test_boxing_queue_expiry_leave_and_world_movement_blocked(self):
        active = self.join_boxers()
        row = active['self']
        moved = city.operate(2, {'action': 'move', 'x': row['x']+20, 'y': row['y'], 'angle': 0}, 106)
        self.assertEqual(moved['self']['x'], row['x'])
        city.operate(1, self.request('boxing_leave'), 107)
        self.assertEqual(city.operate(2, now=108)['boxing']['winner'], 2)
        with self.assertRaises(ValueError):city.operate(1, self.request('boxing_jab'), 109)
        timeout = city.operate(2, self.request('boxing_join'), 110)
        self.assertEqual(timeout['boxing']['status'], 'waiting')
        self.assertEqual(city.operate(2, now=210)['boxing']['status'], 'finished')
        self.assertIsNone(city.operate(2, self.request('boxing_leave'), 211)['boxing'])

    def start_bot(self, gender='female'):
        arena=next(b for b in city.LANDMARKS if b['kind']=='arena')
        self.position(1,arena['x']+arena['w']/2,arena['y']+arena['h']+45)
        return city.operate(1,self.request('boxing_join',mode='bot',bot_gender=gender),101)

    def test_boxing_bot_uses_female_avatar_real_nickname_and_no_wallet(self):
        start=self.start_bot()
        self.assertEqual(start['boxing']['mode'],'bot')
        self.assertEqual(start['boxing']['fighters'][0]['name'],'Игрок 1')
        bot=start['boxing']['fighters'][1]
        self.assertEqual(bot['appearance']['gender'],'female')
        self.assertEqual(bot['name'],'Вега · бот');self.assertTrue(bot['is_bot'])
        self.assertEqual(bot['health'],100)
        with self.assertRaises(ValueError):city.operate(1,self.request('boxing_jab'),102)
        later=city.operate(1,now=112)
        self.assertLess(later['boxing']['fighters'][0]['health'],100)
        self.assertLess(later['boxing']['fighters'][1]['stamina'],100)
        self.assertEqual(later['balance'],start['balance'])

    def test_boxing_bot_can_win_and_player_can_leave(self):
        self.start_bot('male')
        end=city.operate(1,now=220)['boxing']
        self.assertEqual(end['status'],'finished')
        self.assertEqual(end['winner'],0)
        self.assertEqual(end['fighters'][0]['health'],0)
        self.assertIsNone(city.operate(1,self.request('boxing_leave'),221)['boxing'])

    def test_boxing_bot_decisions_independent_of_polling_frequency(self):
        self.start_bot()
        with self.session() as db:
            bout=city.latest_bout(db,1)
            original=bout.body
            city.advance_boxing_bot(bout,json.loads(original),115)
            one=json.loads(bout.body)
            bout.status='active';bout.body=original
            for i in range(44):city.advance_boxing_bot(bout,json.loads(bout.body),104+i*.25)
            city.advance_boxing_bot(bout,json.loads(bout.body),115)
            many=json.loads(bout.body)
            for key in ('health','stamina','last','bot_seq','bot_next'):
                self.assertEqual(one[key],many[key],key)

    def test_boxing_waiting_player_can_choose_bot_without_duplicate_bout(self):
        arena=next(b for b in city.LANDMARKS if b['kind']=='arena')
        self.position(1,arena['x']+arena['w']/2,arena['y']+arena['h']+45)
        waiting=city.operate(1,self.request('boxing_join'),101)['boxing']
        request=self.request('boxing_join',mode='bot',bot_gender='female')
        first=city.operate(1,request,102)['boxing']
        repeated=city.operate(1,request,103)['boxing']
        self.assertEqual(first['id'],waiting['id']);self.assertEqual(repeated['id'],first['id'])
        self.assertEqual(first['status'],'active')
        with self.session() as db:self.assertEqual(db.query(city.CityBoxing).count(),1)

    def test_boxing_bot_obeys_same_damage_energy_and_defense_rules(self):
        self.start_bot()
        with self.session() as db:
            bout=city.latest_bout(db,1);body=json.loads(bout.body)
            body['positions']=[400,600]
            body['guard'][0]=106
            city.boxing_move(bout,body,1,'boxing_heavy',105)
            city.boxing_resolve(bout,body,105.3)
            self.assertEqual(body['health'][0],96)
            self.assertEqual(body['stamina'][1],75)
            with self.assertRaises(ValueError):city.boxing_move(bout,body,1,'boxing_heavy',105.1)
            body['dodge'][0]=108
            city.boxing_move(bout,body,1,'boxing_jab',107)
            city.boxing_resolve(bout,body,107.2)
            self.assertEqual(body['health'][0],96)

    def test_boxing_rejects_remote_entry_and_invalid_bot_choice(self):
        with self.assertRaises(ValueError):city.operate(1,self.request('boxing_join',mode='bot'),101)
        with self.assertRaises(ValueError):self.start_bot('unknown')

    def test_curved_movement_follows_route_and_tolerates_network_jitter(self):
        self.position(1, 650, 550)
        denied = city.operate(1, {'action':'move','x':900,'y':900},108)
        self.assertGreater(denied['self']['x'],650);self.assertLess(denied['self']['x'],666)
        self.position(1,650,550,moved=100)
        curved = city.operate(1, {'action':'move','x':900,'y':900,'path':[[650,900],[900,900]]},111)
        self.assertEqual((curved['self']['x'],curved['self']['y']),(900,900))
        self.position(2,900,1080)
        first = city.operate(2,{'action':'move','x':914,'y':1080},100.25)
        second = city.operate(2,{'action':'move','x':928,'y':1080},100.4)
        self.assertEqual(second['self']['x'],928)
        cheat = city.operate(2,{'action':'move','x':1180,'y':1080},100.41)
        self.assertEqual(cheat['self']['x'],928)
        with self.assertRaises(ValueError):city.operate(2,{'action':'move','x':985,'y':1080,'path':[[float('nan'),1080]]},101)

    def test_superadmin_prices_are_persistent_and_stale_price_does_not_charge(self):
        with self.assertRaises(PermissionError):city.operate(2,self.request('set_price',item='sport',price=25),101)
        city.operate(1,self.request('set_price',item='sport',price=1234),101)
        city.init_city()
        with self.assertRaises(city.Conflict):city.operate(2,self.request('buy',item='sport',expected_price=30000),102)
        bought=city.operate(2,self.request('buy',item='sport',expected_price=1234),103)
        self.assertEqual(bought['balance'],98766)
        self.assertEqual(bought['prices']['sport'],1234)
        self.assertFalse(bought['superadmin'])
        for value in (True,-1,1.5,1000000001):
            with self.assertRaises(ValueError):city.operate(1,self.request('set_price',item='sport',price=value),104)

    def test_fuel_purchase_to_bank_exactly_once_and_failure_rolls_back(self):
        self.buy('compact')
        city.operate(1,self.request('drive',item='compact'),101)
        moved=city.operate(1,{'action':'move','x':960,'y':1080,'angle':0},102)
        self.assertAlmostEqual(moved['fuel'],100-1/12,places=5)
        with self.assertRaises(ValueError):city.operate(1,self.request('refuel'),103)
        station=next(b for b in city.LANDMARKS if b['kind']=='fuel')
        self.position(1,*station['pumps'][0]['service'])
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['fuel']={'compact':50};row.state=city.encode(state);db.commit()
            before=db.execute(models.BankTotals.select()).one().cents
        req=self.request('refuel',expected_price=10,expected_amount=500)
        filled=city.operate(1,req,104);retry=city.operate(1,req,105)
        self.assertEqual(filled['fuel'],100)
        self.assertEqual(retry['balance'],96500)
        with self.session() as db:
            after=db.execute(models.BankTotals.select()).one().cents
            rows=db.execute(models.BankLedger.select().where(models.BankLedger.c.source=='city_buy:fuel')).all()
            self.assertEqual(after-before,50000)
            self.assertEqual(len(rows),1);self.assertEqual(rows[0].user_id,1)
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['fuel']['compact']=0;row.state=city.encode(state)
            db.add(models.PlusPoint(chat_id=-100,giver_id=1,receiver_id=1,amount=-96500,reason='test'));db.commit()
        with self.assertRaises(ValueError):city.operate(1,self.request('refuel'),106)
        result=city.operate(1,now=107)
        self.assertEqual(result['fuel'],0)
        self.assertEqual(result['balance'],0)
        frozen=city.operate(1,{'action':'move','x':result['self']['x']+10,'y':result['self']['y']},108)
        self.assertGreater(frozen['self']['x'],result['self']['x']);self.assertLessEqual(frozen['self']['x']-result['self']['x'],city.EMPTY_CAR_SPEED*1.6)

    def test_all_city_spending_credits_full_bank_amount(self):
        with self.session() as db:before=db.execute(models.BankTotals.select()).one().cents
        city.operate(1,self.request('avatar',gender='male'),100)
        for item in ['studio','sofa','mens_street','compact']:self.buy(item)
        city.operate(1,self.request('decorate',item='studio',wall=1,floor=1),101)
        total=8000+450+250+3000+100
        with self.session() as db:
            after=db.execute(models.BankTotals.select()).one().cents
            self.assertEqual(after-before,total*100)
            city_rows=db.execute(models.BankLedger.select().where(models.BankLedger.c.source.like('city_buy:%'))).all()
            self.assertEqual(sum(r.cents for r in city_rows),total*100)
            self.assertTrue(all(r.user_id==1 for r in city_rows))

    def test_inline_position_and_car_entry_commit_once(self):
        self.buy('compact')
        self.position(1, 1200, 1080)
        req=self.request('drive',item='compact',nearby=True,position={'x':980,'y':1080,'angle':0,'path':[[1100,1080],[980,1080]]})
        seated=city.operate(1,req,105)
        self.assertEqual(seated['self']['driving'],'compact')
        self.assertEqual(seated['self']['x'],940)
        self.assertEqual(city.operate(1,req,106)['self']['driving'],'compact')
        with self.session() as db:self.assertEqual(db.query(city.CityReceipt).count(),2)

    def prepare_weapon(self, weapon):
        self.buy(weapon)
        self.position(1,900,1080);self.position(2,940,1080)
        city.operate(1,self.request('combat_mode',item=weapon),100.5)

    def test_pistol_exactly_ten_hits_and_attack_retry_does_not_duplicate(self):
        self.prepare_weapon('pistol')
        first=self.request('attack',target=2,damage=10000)
        city.operate(1,first,101);city.operate(1,first,101.1)
        self.assertEqual(city.operate(2,now=101.2)['self']['health'],90)
        for i in range(1,9):city.operate(1,self.request('attack',target=2),101+i*.6+(2 if i>=7 else 0))
        self.assertEqual(city.operate(2,now=108)['self']['health'],10)
        final=city.operate(1,self.request('attack',target=2),108.5)
        victim=city.operate(2,now=108.6)
        self.assertTrue(final['state']['combat_event']['defeated'])
        self.assertEqual(final['state']['ammo']['pistol'],20)
        self.assertEqual(victim['self']['health'],100)
        self.assertEqual(victim['self']['life'],1)
        self.assertEqual([victim['self']['x'],victim['self']['y']],next(b['door'] for b in city.LANDMARKS if b['kind']=='hospital'))
        self.assertEqual(victim['balance'],99000)
        with self.assertRaises(ValueError):city.operate(1,self.request('attack',target=2),107.2)

    def test_rifle_five_hits_free_hands_and_fists(self):
        self.prepare_weapon('rifle')
        for i in range(4):city.operate(1,self.request('attack',target=2),101+i*.25)
        self.assertEqual(city.operate(2,now=101.9)['self']['health'],20)
        result=city.operate(1,self.request('attack',target=2),102)
        self.assertTrue(result['state']['combat_event']['defeated'])
        self.assertEqual(result['state']['ammo']['rifle'],85)
        city.operate(1,self.request('combat_mode',item='free'),106)
        with self.assertRaises(ValueError):city.operate(1,self.request('attack',target=2),106.1)
        city.operate(1,self.request('combat_mode',item='fists'),107)
        self.position(2,940,1080)
        hit=city.operate(1,self.request('attack',target=2),107.5)
        self.assertEqual(hit['state']['combat_event']['damage'],3)

    def test_attack_range_wall_cooldown_ammo_and_boxing_guards(self):
        self.prepare_weapon('pistol')
        with self.assertRaises(PermissionError):city.operate(1,self.request('combat_mode',item='rifle'),101)
        self.position(2,1350,1080)
        with self.assertRaises(ValueError):city.operate(1,self.request('attack',target=2),101)
        self.position(1,650,600);self.position(2,900,550)
        with self.assertRaisesRegex(ValueError,'препятствие'):city.operate(1,self.request('attack',target=2),102)
        self.position(1,900,1080);self.position(2,940,1080)
        city.operate(1,self.request('attack',target=2),103)
        with self.assertRaises(ValueError):city.operate(1,self.request('attack',target=2),103.1)
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['ammo']['pistol']=0;row.state=city.encode(state);db.commit()
        with self.assertRaisesRegex(ValueError,'Патроны'):city.operate(1,self.request('attack',target=2),104)
        self.assertEqual(city.operate(2,now=104.1)['self']['health'],90)
        self.join_boxers()
        with self.assertRaises(ValueError):city.operate(1,self.request('attack',target=2),106)

    def test_weapon_ammo_car_colour_and_paint_are_saved_and_credit_bank(self):
        with self.session() as db:before=db.execute(models.BankTotals.select()).one().cents
        bought=city.operate(1,self.request('buy',item='g_class',color='#e0dfd2'),100)
        self.assertEqual(bought['state']['car_colors']['g_class'],'#e0dfd2');self.assertIn('g_class',bought['state']['garaged']);self.assertEqual(bought['vehicles'],[])
        self.buy('pistol');self.buy('pistol_ammo')
        self.assertEqual(city.operate(1,now=101)['state']['ammo']['pistol'],60)
        req=self.request('paint',item='g_class',color='#aa4545',expected_price=200)
        city.operate(1,req,102);city.operate(1,req,103)
        with self.assertRaises(ValueError):city.operate(1,self.request('paint',item='g_class',color='bad'),104)
        city.init_city()
        saved=city.operate(1,now=105)
        self.assertEqual(saved['state']['car_colors']['g_class'],'#aa4545')
        self.assertEqual(saved['state']['weapons'],['pistol'])
        total=45000+2500+100+200
        self.assertEqual(saved['balance'],100000-total)
        with self.session() as db:self.assertEqual(db.execute(models.BankTotals.select()).one().cents-before,total*100)
        city.operate(1,self.request('set_price',item='rifle',price=123),106)
        self.assertEqual(self.buy('rifle')['prices']['rifle'],123)

    def test_simultaneous_attacks_do_not_lose_health_changes(self):
        city.set_public(1,True)
        self.prepare_weapon('pistol')
        self.buy('pistol',3);self.position(3,960,1080)
        city.operate(3,self.request('combat_mode',item='pistol'),100.5)
        requests={uid:self.request('attack',target=2) for uid in (1,3)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda uid:city.operate(uid,requests[uid],101),(1,3)))
        victim=city.operate(2,now=101.1)
        self.assertEqual(victim['self']['health'],80)

    def test_empty_ammo_blocks_each_weapon_without_borrowing_other_ammo(self):
        self.buy('pistol');self.buy('rifle')
        self.position(1,900,1080);self.position(2,940,1080)
        for index,weapon in enumerate(('pistol','rifle')):
            city.operate(1,self.request('combat_mode',item=weapon),101+index)
            with self.session() as db:
                row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['ammo'][weapon]=0;row.state=city.encode(state);db.commit()
            with self.assertRaisesRegex(ValueError,'Патроны'):
                city.operate(1,self.request('attack',target=2),103+index)
            snapshot=city.operate(1,now=104+index)
            self.assertEqual(snapshot['state']['ammo'][weapon],0)
            if weapon=='pistol':self.assertEqual(snapshot['state']['ammo']['rifle'],90)
        self.assertEqual(city.operate(2,now=108)['self']['health'],100)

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
        self.buy('studio');self.buy('sofa');self.buy('compact')
        with self.session() as db:
            city.set_condition(db,1,'compact',63);db.add(city.CityParking(owner_id=1,item='compact',deadline=802));db.commit()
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
                self.assertEqual(db.query(city.CityReceipt).count(),3)
                self.assertEqual(city._wallet_read(db,1),88550)
                self.assertEqual(db.query(city.CityVehicle).count(), 1)
                self.assertEqual(city.condition_for(db,1,'compact'),63)
                self.assertEqual(city.parking_record(db,1,'compact').deadline,802)
        finally:restored.dispose()



    def test_impact_damage_scales_with_energy_and_never_exceeds_cap(self):
        self.assertEqual(city.collision_damage(0),0)
        self.assertEqual(city.collision_damage(15),0)
        self.assertEqual(city.collision_damage(25/.22),5)
        self.assertEqual(city.collision_damage(35/.22),10)
        self.assertEqual(city.collision_damage(50/.22),20)
        self.assertEqual(city.collision_damage(99999),30)

    def test_traffic_crash_pause_is_shared_and_resumes_without_teleporting(self):
        import math
        entity=city.TRAFFIC[0];at=101
        with self.session() as db:
            pose=next(v for v in city.traffic_at(at,db) if v['item']==entity['item'])
            city.world.pause_car(db,pose,at);db.commit()
        with self.session() as db:
            frozen=next(v for v in city.traffic_at(at+.8,db) if v['item']==entity['item'])
            self.assertEqual((frozen['x'],frozen['y']),(pose['x'],pose['y']))
            self.assertTrue(frozen['stopped'])
            resumed=next(v for v in city.traffic_at(at+1.21,db) if v['item']==entity['item'])
            self.assertLess(math.hypot(resumed['x']-pose['x'],resumed['y']-pose['y']),1)
            for t in range(1,80):
                later=next(v for v in city.traffic_at(at+1.2+t*.1,db) if v['item']==entity['item'])
                self.assertTrue(city.city_free(later['x'],later['y']))

    def test_crashed_traffic_at_stop_line_waits_for_current_green(self):
        entity=city.TRAFFIC[0];stop=entity['stops'][0]
        self.assertEqual(stop['axis'],'ew')
        anchor={'at':100,'until':101.2,'progress':stop['distance'],'x':0,'y':0,'angle':0}
        waiting=city.world.motion(entity,102,anchor)
        self.assertTrue(waiting['stopped'])
        self.assertAlmostEqual(waiting['progress'],stop['distance'])
        self.assertTrue(city.world.motion(entity,119.9,anchor)['stopped'])
        self.assertFalse(city.world.motion(entity,120.1,anchor)['stopped'])

    def test_delayed_burst_rate_ammo_and_receipt_idempotency(self):
        self.prepare_weapon('rifle')
        city.operate(1,self.request('attack',target_kind='air',angle=3.14),101)
        req=self.request('fire_batch',weapon='rifle',shots=[{'target_kind':'air','angle':3.14} for _ in range(5)])
        result=city.operate(1,req,102)
        self.assertEqual(result['state']['fire_result']['accepted'],5)
        self.assertEqual(result['state']['ammo']['rifle'],84)
        self.assertEqual(result['state']['magazines']['rifle'],24)
        self.assertEqual(city.operate(1,req,102.1)['state']['ammo']['rifle'],84)
        rapid=city.operate(1,self.request('fire_batch',weapon='rifle',shots=[{'target_kind':'air','angle':3.14}]*10),102.01)
        self.assertEqual(rapid['state']['fire_result']['accepted'],0)
        self.assertEqual(rapid['state']['ammo']['rifle'],84)

    def test_burst_cannot_cross_magazine_reload_or_invent_past_reload_shots(self):
        self.prepare_weapon('pistol')
        first=city.operate(1,self.request('fire_batch',weapon='pistol',shots=[{'target_kind':'air','angle':3.14}]*10),101)
        self.assertEqual(first['state']['fire_result']['accepted'],1)
        exhausted=city.operate(1,self.request('fire_batch',weapon='pistol',shots=[{'target_kind':'air','angle':3.14}]*10),105)
        self.assertEqual(exhausted['state']['fire_result']['accepted'],6)
        self.assertEqual(exhausted['state']['reload_until']['pistol'],107)
        with self.assertRaises(ValueError):city.operate(1,self.request('fire_batch',weapon='pistol',shots=[{'target_kind':'air','angle':3.14}]),106)
        ready=city.operate(1,self.request('fire_batch',weapon='pistol',shots=[{'target_kind':'air','angle':3.14}]*10),107)
        self.assertEqual(ready['state']['fire_result']['accepted'],1)
        self.assertEqual(ready['state']['magazines']['pistol'],6)

    def test_burst_keeps_firing_when_target_dies_without_duplicate_rewards(self):
        self.prepare_weapon('rifle')
        city.operate(1,self.request('attack',target=2),101)
        result=city.operate(1,self.request('fire_batch',weapon='rifle',shots=[{'target':2,'angle':0}]*5),102)
        self.assertEqual(result['state']['ammo']['rifle'],84)
        with self.session() as db:
            self.assertEqual(db.query(models.PlusPoint).filter_by(reason='city_pvp_transfer').count(),2)

    def test_real_npc_collision_returns_shared_stop_and_damage_in_light_sync(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        self.position(1,900,1080,moved=101)
        traffic={'owner':0,'item':'traffic_crash_test','model':'sedan','color':'#999','speed':28,'phase':344,'route':[[1100,1080],[1500,1080]],'stops':[]}
        with patch.object(city,'TRAFFIC',[traffic]):
            result=city.operate(1,{'action':'move','x':1130,'y':1080,'angle':0,'path':[[960,1080],[1020,1080],[1130,1080]],'driving_seconds':1,'sync_only':True},102)
            self.assertFalse(result.get('motion_only',False))
            self.assertLess(result['self']['condition'],100)
            self.assertLess(result['scenery_condition']['traffic_crash_test'],100)
            self.assertTrue(result['traffic'][0]['stopped'])
            later=city.operate(1,now=102.8)
            self.assertEqual(later['traffic'][0]['x'],result['traffic'][0]['x'])
            # An unchanged position against the car does not repeatedly damage it.
            before=later['self']['condition']
            repeated=city.operate(1,{'action':'move','x':later['self']['x'],'y':later['self']['y'],'angle':0},103)
            self.assertEqual(repeated['self']['condition'],before)

    def test_reversing_into_parked_car_damages_both(self):
        self.buy('compact');self.buy('sedan',uid=2)
        city.operate(1,self.request('drive',item='compact'),101)
        self.position(1,1250,1080,moved=101);self.position(2,1100,1080)
        with self.session() as db:
            vehicle=db.query(city.CityVehicle).filter_by(owner_id=2,item='sedan').one();vehicle.x=1100;vehicle.y=1080;vehicle.angle=0
            row=db.get(city.CityPlayer,2);state=json.loads(row.state);state['garaged']=[];row.state=city.encode(state);db.commit()
        result=city.operate(1,{'action':'move','x':1090,'y':1080,'angle':0,'path':[[1200,1080],[1150,1080],[1090,1080]],'driving_seconds':1},102)
        self.assertLess(result['self']['condition'],100)
        self.assertLess(next(v for v in result['vehicles'] if v['owner']==2)['condition'],100)

    def test_collision_stops_at_contact_damages_both_and_preserves_valid_path(self):
        self.buy('compact');self.buy('sedan',uid=2)
        self.position(1,900,1080);city.operate(1,self.request('drive',item='compact'),101)
        self.position(2,1100,1080)
        with self.session() as db:
            v=db.query(city.CityVehicle).filter_by(owner_id=2,item='sedan').one();v.x=1100;v.y=1080;v.angle=0;p=db.get(city.CityPlayer,2);st=json.loads(p.state);st['garaged']=[];p.state=city.encode(st);db.commit()
        r=city.operate(1,{'action':'move','x':1120,'y':1080,'path':[[960,1080],[1020,1080],[1120,1080]]},102)
        self.assertGreater(r['self']['x'],1020);self.assertLessEqual(r['self']['x'],1051)
        self.assertEqual(r['state']['motion'],{'reason':'vehicle','partial':True})
        self.assertLess(r['self']['condition'],100)
        self.assertLess(next(v for v in r['vehicles'] if v['owner']==2)['condition'],100)
        self.assertLess(r['fuel'],100)

    def test_repair_price_bank_and_idempotency(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        b=next(b for b in city.LANDMARKS if b['kind']=='repair')
        self.position(1,b['x']+b['w']/2,b['y']+b['h']+55)
        with self.session() as db:
            row=db.get(city.CityPlayer,1);row.angle=-__import__('math').pi/2;city.set_condition(db,1,'compact',60);db.commit()
        with self.assertRaises(ValueError):city.operate(1,self.request('repair',expected_amount=400),101.1)
        entered=city.operate(1,self.request('workshop_enter'),102)
        self.assertTrue(entered['space']['workshop']);self.assertEqual(entered['self']['driving'],'compact')
        with self.assertRaises(city.Conflict):city.operate(1,self.request('repair',expected_amount=1),103)
        req=self.request('repair',expected_amount=400)
        first=city.operate(1,req,104);again=city.operate(1,req,105)
        self.assertEqual(first['balance'],96600);self.assertEqual(again['balance'],96600)
        self.assertEqual(again['self']['condition'],60)
        with self.assertRaises(ValueError):city.operate(1,self.request('workshop_leave'),106)
        resumed=city.operate(1,self.request('arrive'),106.1)
        self.assertTrue(resumed['self']['scene'].startswith('workshop:'))
        done=city.operate(1,now=108.1);self.assertEqual(done['self']['condition'],100)
        left=city.operate(1,self.request('workshop_leave'),109)
        self.assertEqual(left['self']['scene'],'city');self.assertEqual(left['self']['driving'],'compact')
        with self.session() as db:
            spent=db.query(models.PlusPoint).filter(models.PlusPoint.reason=='city_buy:repair').all()
            self.assertEqual(len(spent),1);self.assertEqual(spent[0].amount,-400)

    def test_workshop_entry_requires_owned_car_alignment_and_free_bay(self):
        import math
        b=next(b for b in city.LANDMARKS if b['kind']=='repair');x,y=city.workshop.gates(b)[1]
        self.position(1,x,y+55)
        with self.assertRaises(ValueError):city.operate(1,self.request('workshop_enter'),101)
        for uid in (1,2):
            city.operate(uid,self.request('buy',item='compact',expected_price=3000),102)
            city.operate(uid,self.request('drive',item='compact'),103)
            self.position(uid,x,y+55)
            with self.session() as db:
                row=db.get(city.CityPlayer,uid);row.angle=-math.pi/2;db.commit()
        city.operate(1,self.request('workshop_enter'),104)
        with self.assertRaises(ValueError):city.operate(2,self.request('workshop_enter'),105)
        self.position(2,x+129,y+55)
        entered=city.operate(2,self.request('workshop_enter'),106)
        self.assertEqual(entered['state']['workshop']['bay'],2)
        self.assertNotEqual(entered['self']['scene'],'workshop:1')

    def test_workshop_locks_car_inventory_and_movement(self):
        import math
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        b=next(b for b in city.LANDMARKS if b['kind']=='repair');x,y=city.workshop.gates(b)[0]
        self.position(1,x,y+55)
        with self.session() as db:row=db.get(city.CityPlayer,1);row.angle=math.pi/2;db.commit()
        with self.assertRaises(ValueError):city.operate(1,self.request('workshop_enter'),102)
        with self.session() as db:row=db.get(city.CityPlayer,1);row.angle=-math.pi/2;db.commit()
        entered=city.operate(1,self.request('workshop_enter'),103)
        for action,args in [('drive',{'item':''}),('store_car',{'item':'compact'}),('exit',{})]:
            with self.assertRaises(ValueError):city.operate(1,self.request(action,**args),104)
        moved=city.operate(1,{'action':'move','x':23,'y':18,'angle':0},105)
        self.assertEqual([moved['self']['x'],moved['self']['y']],[entered['self']['x'],entered['self']['y']])
        self.assertEqual(moved['self']['driving'],'compact')

    def test_workshop_exit_does_not_spawn_inside_a_parked_car(self):
        import math
        from unittest.mock import patch
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        b=next(b for b in city.LANDMARKS if b['kind']=='repair');x,y=city.workshop.gates(b)[1];self.position(1,x,y+55)
        with self.session() as db:row=db.get(city.CityPlayer,1);row.angle=-math.pi/2;db.commit()
        entered=city.operate(1,self.request('workshop_enter'),102)
        obstacle={'owner':2,'item':'sedan','x':x,'y':y+70,'angle':0}
        with patch.object(city,'vehicle_obstacles',return_value=[obstacle]):
            left=city.operate(1,self.request('workshop_leave'),103)
        self.assertNotEqual([left['self']['x'],left['self']['y']],[x,y+70])
        self.assertEqual(left['self']['driving'],'compact')

    def test_parking_fine_requires_confirmation_and_charges_only_once(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        with self.assertRaises(city.Conflict):city.operate(1,self.request('drive',item=''),102)
        req=self.request('drive',item='',confirm_fine=True)
        self.assertEqual(city.operate(1,req,103)['balance'],96000)
        self.assertEqual(city.operate(1,req,104)['balance'],96000)

    def test_designated_parking_and_garage_are_free_and_durable(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        self.position(1,905,1210)
        parked=city.operate(1,self.request('drive',item=''),102)
        self.assertEqual(parked['balance'],97000)
        stored=city.operate(1,self.request('store_car',item='compact'),103)
        self.assertEqual(stored['balance'],97000);self.assertEqual(stored['vehicles'],[])
        city.init_city();self.assertIn('compact',city.operate(1,now=104)['state']['garaged'])
        called=city.operate(1,self.request('drive',item='compact'),105)
        self.assertNotIn('compact',called['state']['garaged'])

    def test_shop_presence_is_shared_and_exits_at_the_same_door(self):
        self.position(1,900,390);self.position(2,930,390)
        inside=city.operate(1,self.request('shop_enter',kind='car'),101)
        self.assertEqual(inside['state']['interior'],'car');self.assertEqual(inside['peers'],[])
        self.assertEqual(city.operate(2,now=102)['peers'],[])
        frozen=city.operate(1,{'action':'move','x':1000,'y':390},103)
        self.assertEqual(frozen['self']['x'],900)
        bought=city.operate(1,self.request('buy',item='compact'),104)
        self.assertEqual(bought['balance'],97000);self.assertEqual(bought['state']['interior'],'car')
        exited=city.operate(1,self.request('shop_exit'),105)
        self.assertNotIn('interior',exited['state']);self.assertEqual(exited['self']['x'],900)
        self.assertEqual(city.operate(2,now=106)['peers'][0]['uid'],1)
        self.position(1,900,1080)
        with self.assertRaises(ValueError):city.operate(1,self.request('shop_enter',kind='car'),107)

    def test_indoor_players_cannot_be_shot_or_attack(self):
        self.buy('pistol',uid=2);self.position(2,930,390)
        city.operate(2,self.request('combat_mode',item='pistol'),101)
        self.position(1,900,390);city.operate(1,self.request('shop_enter',kind='car'),102)
        with self.assertRaises(ValueError):city.operate(2,self.request('attack',target=1),103)
        with self.assertRaises(ValueError):city.operate(1,self.request('attack',target=2),103)

    def test_park_walkable_and_bench_pose_clears_after_walking(self):
        self.position(1,city.BENCHES[0]['x'],city.BENCHES[0]['y'])
        seated=city.operate(1,self.request('sit',bench=0),101)
        self.assertEqual(seated['self']['pose'],'sit')
        moved=city.operate(1,{'action':'move','x':1340,'y':1185},102)
        self.assertEqual(moved['self']['x'],1340);self.assertIsNone(moved['self']['pose'])

    def test_clothes_purchase_does_not_equip_and_short_colour_persists(self):
        city.operate(1,self.request('avatar',gender='male'),101)
        bought=self.buy('mens_red_shorts')
        self.assertNotEqual(bought['state'].get('wearing'),'mens_red_shorts')
        r=city.operate(1,self.request('equip',item='mens_red_shorts'),102)
        self.assertEqual(r['self']['appearance']['outfit'],'mens_red_shorts')
        self.assertEqual(city.ITEMS['mens_red_shorts']['style'],'shorts')
        self.assertEqual(city.ITEMS['mens_red_shorts']['color'],'#c94843')



    def test_legal_parking_stores_car_immediately_without_fine(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        self.position(1,905,1210)
        r=city.operate(1,self.request('drive',item=''),102)
        self.assertEqual(r['self']['driving'],'');self.assertIn('compact',r['state']['garaged'])
        self.assertEqual(r['vehicles'],[]);self.assertEqual(r['balance'],97000)
        self.assertEqual(r['parking_deadlines'],{});self.assertEqual(r['impounded'],[])

    def test_illegal_parking_tows_at_ten_minutes_and_cannot_summon_or_hide(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        r=city.operate(1,self.request('drive',item='',confirm_fine=True),102)
        self.assertEqual(r['balance'],96000);self.assertEqual(r['parking_deadlines']['compact'],702)
        self.assertTrue(any(v['owner']==1 for v in city.operate(1,now=701.99)['vehicles']))
        city.init_city()
        r=city.operate(1,now=702);self.assertEqual(r['impounded'],['compact']);self.assertEqual(r['vehicles'],[])
        with self.assertRaises(ValueError):city.operate(1,self.request('drive',item='compact'),703)
        with self.assertRaises(ValueError):city.operate(1,self.request('store_car',item='compact'),703)
        self.position(2,900,1080)
        self.assertFalse(any(v['owner']==1 for v in city.operate(2,now=702)['vehicles']))

    def test_release_impounded_car_requires_location_payment_and_is_idempotent(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        city.operate(1,self.request('drive',item='',confirm_fine=True),102)
        with self.assertRaises(ValueError):city.operate(1,self.request('release_car',item='compact',expected_price=1500),703)
        b=next(b for b in city.LANDMARKS if b['kind']=='impound');self.position(1,b['x']+b['w']/2,b['y']+b['h']+45)
        with self.assertRaises(city.Conflict):city.operate(1,self.request('release_car',item='compact',expected_price=1),703)
        req=self.request('release_car',item='compact',expected_price=1500)
        r=city.operate(1,req,704);again=city.operate(1,req,705)
        self.assertEqual(r['balance'],94500);self.assertEqual(again['balance'],94500)
        self.assertEqual(r['self']['driving'],'');self.assertIn('compact',r['state']['garaged']);self.assertEqual(r['impounded'],[])
        with self.session() as db:
            self.assertEqual(db.query(models.PlusPoint).filter_by(reason='city_buy:impound_release').count(),1)
            rows=db.execute(models.BankLedger.select().where(models.BankLedger.c.source.in_(['city_buy:parking_fine','city_buy:impound_release']))).all()
            self.assertEqual(sum(v.cents for v in rows),250000);self.assertEqual(len(rows),2)
        self.position(2,b['x']+b['w']/2,b['y']+b['h']+45)
        with self.assertRaises(ValueError):city.operate(2,self.request('release_car',item='compact',expected_price=1500),706)

    def test_getting_back_before_towing_cancels_old_deadline(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        city.operate(1,self.request('drive',item='',confirm_fine=True),102)
        got=city.operate(1,self.request('drive',item='compact',nearby=True),200)
        self.assertEqual(got['parking_deadlines'],{})
        self.assertEqual(city.operate(1,now=800)['impounded'],[])
        left=city.operate(1,self.request('drive',item='',confirm_fine=True),801)
        self.assertEqual(left['parking_deadlines']['compact'],1401)

    def test_retrying_acknowledged_motion_does_not_backtrack_or_consume_fuel_twice(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        stream='motion_session_test_123'
        a={'action':'move','stream':stream,'seq':1,'x':950,'y':1080,'path':[[925,1080],[950,1080]]}
        first=city.operate(1,a,102);retry=city.operate(1,a,103)
        self.assertEqual(retry['self']['x'],950);self.assertEqual(retry['fuel'],first['fuel'])
        b={**a,'seq':2,'x':1000,'path':[[975,1080],[1000,1080]]}
        city.operate(1,b,104);late=city.operate(1,a,105)
        self.assertEqual(late['self']['x'],1000);self.assertEqual(late['state']['_motion_ack']['seq'],2)

    def test_curved_route_and_jitter_in_both_travel_modes(self):
        for driving in (False,True):
            uid=2 if driving else 1
            if driving:self.buy('compact',uid);city.operate(uid,self.request('drive',item='compact'),101)
            self.position(uid,650,550,moved=100)
            # Preserve the actual corner points; a chord through the building is forbidden.
            data={'action':'move','stream':'corner_session_123456','seq':1,'x':900,'y':900,'path':[[650,700],[650,900],[800,900],[900,900]]}
            r=city.operate(uid,data,111)
            self.assertEqual((r['self']['x'],r['self']['y']),(900,900));self.assertIsNone(r['state']['motion']['reason'])
            duplicate=city.operate(uid,data,111.01);self.assertEqual(duplicate['self']['x'],900)




    def test_partial_litre_refuelling_amount_balance_and_retry(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        station=next(b for b in city.LANDMARKS if b['kind']=='fuel');self.position(1,*station['pumps'][0]['service'])
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['fuel']={'compact':40.0};row.state=city.encode(state);db.commit()
        for amount in (-1,0,61,float('nan'),True):
            with self.assertRaises(ValueError):city.operate(1,self.request('refuel',liters=amount),102)
        req=self.request('refuel',liters=12.5,expected_price=10,expected_amount=125)
        r=city.operate(1,req,103);retry=city.operate(1,req,104)
        self.assertEqual(r['fuel'],52.5);self.assertEqual(retry['fuel'],52.5);self.assertEqual(r['balance'],96875);self.assertEqual(retry['balance'],96875)
        with self.assertRaises(city.Conflict):city.operate(1,self.request('refuel',liters=10,expected_amount=1),105)
        self.assertEqual(city.operate(1,now=106)['fuel'],52.5)

    def test_hundred_litres_last_twenty_minutes_moving_and_idle_costs_nothing(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        for i in range(240):
            r=city.operate(1,{'action':'move','x':950 if i%2==0 else 900,'y':1080,'driving_seconds':5},106+i*5)
        self.assertAlmostEqual(r['fuel'],0,places=3)
        before=r['self']['x'];r=city.operate(1,{'action':'move','x':before+10,'y':1080,'driving_seconds':1},1302)
        self.assertEqual(r['self']['x'],before+10);self.assertEqual(r['fuel'],0)
        # Verify a fresh tank remains unchanged for a long idle interval.
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['fuel']['compact']=100;row.state=city.encode(state);db.commit()
        r=city.operate(1,{'action':'move','x':r['self']['x'],'y':1080,'driving_seconds':0},1400)
        self.assertEqual(r['fuel'],100)

    def test_compact_world_preserves_homes_and_relocates_old_positions(self):
        self.buy('studio');self.buy('compact');self.position(1,5100,4000)
        r=city.operate(1,now=102)
        self.assertIn('studio',r['state']['homes']);self.assertIn('compact',r['state']['cars'])
        self.assertTrue(city.city_free(r['self']['x'],r['self']['y']))
        park=next(b for b in city.BUILDINGS if b.get('kind')=='park')
        self.assertGreater(park['w']*park['h'],800000)
        self.assertGreaterEqual(len(city.BENCHES),12)
        for bench in city.BENCHES:self.assertTrue(city.city_free(bench['x'],bench['y']+9))
        self.assertTrue(all(b['x']+b['w']<=city.WIDTH and b['y']+b['h']<=city.HEIGHT for b in city.BUILDINGS))



    def test_light_movement_skips_wallet_prices_and_peer_snapshot(self):
        self.position(1,900,1080)
        with patch.object(city,'snapshot',side_effect=AssertionError('full snapshot forbidden')):
            r=city.operate(1,{'action':'move','sync_only':True,'x':940,'y':1080,'path':[[920,1080],[940,1080]]},101)
        self.assertTrue(r['motion_only']);self.assertEqual(r['self']['x'],940)
        self.assertNotIn('balance',r);self.assertNotIn('prices',r);self.assertNotIn('peers',r)
        self.assertEqual(city.operate(1,now=102)['self']['x'],940)

    def test_long_latency_route_keeps_valid_travel_after_four_seconds(self):
        self.position(1,900,1080)
        # A 6-second response time must not invalidate lawful walking.
        r=city.operate(1,{'action':'move','x':1220,'y':1080,'path':[[1060,1080],[1140,1080],[1220,1080]],'sync_only':True},106)
        self.assertIsNone(r['motion']['reason']);self.assertEqual(r['self']['x'],1220)

    def change_state(self,uid,**changes):
        with self.session() as db:
            row=db.get(city.CityPlayer,uid);state=json.loads(row.state);state.update(changes);row.state=city.encode(state);db.commit()

    def test_thirtieth_fist_hit_is_fatal_without_murder_fine(self):
        self.position(1,900,1080);self.position(2,940,1080)
        city.operate(1,self.request('combat_mode',item='fists'),101)
        for i in range(29):
            now=102+i*.5
            city.operate(2,now=now)
            result=city.operate(1,self.request('attack',target=2),now)
            self.assertFalse(result['state']['combat_event']['defeated'])
        self.assertEqual(city.operate(2,now=116.1)['self']['health'],4)
        req=self.request('attack',target=2)
        final=city.operate(1,req,116.5);retry=city.operate(1,req,116.6)
        self.assertTrue(final['state']['combat_event']['defeated'])
        self.assertEqual(final['balance'],101000);self.assertEqual(retry['balance'],101000)
        self.assertNotIn('crime_fine_notice',final['state'])
        with self.session() as db:self.assertEqual(db.query(models.PlusPoint).filter_by(reason='city_buy:murder_fine').count(),0)

    def test_entering_game_always_starts_in_park_and_stores_driven_car(self):
        city.set_public(1,True)
        first=city.operate(3,now=100)
        self.assertEqual([first['self']['x'],first['self']['y']],city.SPAWN)
        park=next(b for b in city.BUILDINGS if b.get('kind')=='park')
        self.assertTrue(park['x']<city.SPAWN[0]<park['x']+park['w'] and park['y']<city.SPAWN[1]<park['y']+park['h'])
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        self.position(1,610,650)
        req=self.request('arrive')
        result=city.operate(1,req,102);retry=city.operate(1,req,103)
        self.assertEqual([result['self']['x'],result['self']['y']],city.SPAWN)
        self.assertEqual(result['self']['driving'],'');self.assertIn('compact',result['state']['garaged'])
        self.assertEqual(result['balance'],97000);self.assertEqual(retry['balance'],97000)
        self.assertNotIn('interior',result['state'])

    def test_health_items_inventory_cap_prices_and_idempotent_use(self):
        self.buy('medicine_50');self.buy('medicine_100');self.buy('chocolate_10');self.buy('chocolate_20');self.buy('chocolate_30')
        initial=city.operate(1,now=101)
        self.assertEqual(initial['state']['consumables']['medicine_50'],1)
        with self.assertRaises(ValueError):city.operate(1,self.request('use_health',item='medicine_50'),102)
        self.change_state(1,health=15)
        req=self.request('use_health',item='medicine_50')
        a=city.operate(1,req,103);b=city.operate(1,req,104)
        self.assertEqual(a['self']['health'],65);self.assertEqual(b['self']['health'],65)
        self.assertEqual(b['state']['consumables']['medicine_50'],0)
        self.assertEqual(b['balance'],initial['balance'])
        with self.assertRaises(ValueError):city.operate(1,self.request('use_health',item='medicine_50'),105)
        result=city.operate(1,self.request('use_health',item='medicine_100'),106)
        self.assertEqual(result['self']['health'],100)
        self.assertEqual(result['state']['consumables']['medicine_100'],0)
        self.assertNotIn('medicine_50',[p['item'] for p in result['state']['furniture']])

    def test_pharmacy_hospital_and_grocery_entry_points(self):
        for kind,shop in [('pharmacy','medicine'),('hospital','medicine'),('grocery','food')]:
            venue=next(b for b in city.LANDMARKS if b['kind']==kind)
            point=venue.get('door',[venue['x']+venue['w']/2,venue['y']+venue['h']+45])
            self.assertTrue(city.city_free(*point))
            self.position(1,*point)
            self.assertEqual(city.operate(1,self.request('shop_enter',kind=shop),101)['state']['interior'],shop)
            city.operate(1,self.request('shop_exit'),102)
        self.position(1,900,1080)
        with self.assertRaises(ValueError):city.operate(1,self.request('shop_enter',kind='medicine'),103)

    def test_new_colour_ownership_persistent_price_and_actual_palette(self):
        self.assertNotEqual(city.ITEMS['womens_dress_red']['color'],city.ITEMS['womens_dress_blue']['color'])
        self.assertNotEqual(city.ITEMS['mens_trousers_red']['bottom'],city.ITEMS['mens_trousers_blue']['bottom'])
        city.operate(1,self.request('set_price',item='mens_shirt',price=731),100)
        with self.session() as db:
            self.assertEqual(city.price_for(db,'mens_shirt_red'),731)
            self.assertEqual(city.public_prices(db)['mens_shirt_red'],731)
        city.operate(1,self.request('avatar',gender='male'),101)
        req=self.request('buy',item='mens_shirt_red',expected_price=731)
        r=city.operate(1,req,102);city.operate(1,req,103)
        self.assertEqual(r['balance'],99269)
        self.assertEqual(city.operate(1,self.request('equip',item='mens_shirt_red'),104)['self']['appearance']['outfit'],'mens_shirt_red')
        with self.assertRaises(PermissionError):city.operate(1,self.request('equip',item='mens_shirt_blue'),105)

    def test_safe_summon_does_not_overlap_an_existing_car(self):
        self.buy('compact');self.buy('sedan',2)
        self.position(2,900,1080);city.operate(2,self.request('drive',item='sedan'),101)
        self.position(2,900,1080)
        self.position(1,900,1080)
        result=city.operate(1,self.request('drive',item='compact'),102)
        self.assertGreaterEqual(((result['self']['x']-900)**2+(result['self']['y']-1080)**2)**.5,65)
        with self.session() as db:
            row=db.get(city.CityPlayer,1)
            self.assertFalse(any(city.overlaps_vehicle(row.x,row.y,v,19) for v in city.vehicle_obstacles(db,row,102)))

    def prepare_runover(self,health=100):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        self.position(1,900,1080,moved=100);self.position(2,1000,1080,moved=100)
        self.change_state(2,health=health)
        return {'action':'move','stream':'runover_stream_1234','seq':1,'x':1100,'y':1080,'angle':0,'path':[[950,1080],[1050,1080],[1100,1080]]}

    def test_runover_half_health_knockdown_and_duplicate_protection(self):
        req=self.prepare_runover()
        driver=city.operate(1,req,101);retry=city.operate(1,req,101.1)
        self.assertEqual(driver['balance'],96500);self.assertEqual(retry['balance'],96500)
        victim=city.operate(2,now=101.2)
        self.assertEqual(victim['self']['health'],50);self.assertEqual(victim['balance'],100000)
        self.assertGreater(victim['self']['knocked_ms'],0)
        pos=(victim['self']['x'],victim['self']['y'])
        frozen=city.operate(2,{'action':'move','x':pos[0]+10,'y':pos[1]},101.3)
        self.assertEqual((frozen['self']['x'],frozen['self']['y']),pos)
        recovered=city.operate(2,{'action':'move','x':pos[0]+10,'y':pos[1]},103)
        self.assertEqual(recovered['self']['x'],pos[0]+10)
        self.assertEqual(recovered['self']['knocked_ms'],0)

    def test_fatal_runover_hospital_fee_no_driver_reward_and_corpse_expiry(self):
        req=self.prepare_runover(50)
        with self.session() as db:bank_before=db.execute(models.BankTotals.select()).one().cents
        driver=city.operate(1,req,101)
        victim=city.operate(2,now=101.1)
        self.assertEqual(driver['balance'],95500)
        self.assertEqual(victim['balance'],99900);self.assertEqual(victim['self']['health'],100)
        self.assertEqual(victim['self']['life'],1)
        self.assertEqual([victim['self']['x'],victim['self']['y']],next(b['door'] for b in city.LANDMARKS if b['kind']=='hospital'))
        self.assertEqual(len(driver['corpses']),1)
        self.assertEqual(driver['corpses'][0]['x'],1000)
        self.assertEqual(city.operate(1,now=111.01)['corpses'],[])
        city.operate(1,req,112)
        self.assertEqual(city.operate(2,now=112)['balance'],99900)
        with self.session() as db:
            self.assertEqual(db.execute(models.BankTotals.select()).one().cents-bank_before,160000)
            self.assertEqual(db.query(models.PlusPoint).filter_by(reason='city_buy:hospital_recovery').count(),1)

    def test_traffic_fine_shortfall_is_durable_and_does_not_block_motion(self):
        req=self.prepare_runover()
        with self.session() as db:
            for point in db.query(models.PlusPoint).filter_by(receiver_id=1):db.delete(point)
            db.add(models.PlusPoint(chat_id=-100,giver_id=1,receiver_id=1,amount=120,reason='test'));db.commit()
        result=city.operate(1,req,101)
        self.assertEqual(result['balance'],0);self.assertEqual(result['state']['traffic_debt'],380)
        result=city.operate(1,{'action':'move','x':1120,'y':1080},102)
        self.assertEqual(result['self']['x'],1120)
        with self.session() as db:
            db.add(models.PlusPoint(chat_id=-100,giver_id=1,receiver_id=1,amount=1000,reason='test'));db.commit()
        result=city.operate(1,now=103)
        self.assertEqual(result['balance'],620);self.assertEqual(result['state']['traffic_debt'],0)
        self.assertEqual(city.operate(1,now=104)['balance'],620)

    def test_runover_ignores_shop_and_protected_pedestrian(self):
        req=self.prepare_runover(50);self.change_state(2,interior='car')
        city.operate(1,req,101)
        self.assertEqual(city.operate(2,now=102)['self']['health'],50)
        req={**req,'seq':2}
        self.change_state(2,interior=None,protected_until=110)
        self.position(1,900,1080,moved=102)
        city.operate(1,req,103)
        self.assertEqual(city.operate(2,now=104)['self']['health'],50)

    def test_pvp_robbery_transfers_only_available_balance_and_only_fine_credits_bank(self):
        self.prepare_weapon('rifle')
        with self.session() as db:
            for point in db.query(models.PlusPoint).filter_by(receiver_id=2):db.delete(point)
            db.add(models.PlusPoint(chat_id=-100,giver_id=2,receiver_id=2,amount=350,reason='test'));db.commit()
            bank_before=db.execute(models.BankTotals.select()).one().cents
        for i in range(5):result=city.operate(1,self.request('attack',target=2),101+i*.3)
        self.assertEqual(result['state']['loot_notice']['amount'],350)
        self.assertEqual(result['balance'],89850)
        self.assertEqual(city.operate(2,now=103)['balance'],0)
        self.assertEqual(len(result['corpses']),1)
        with self.session() as db:
            self.assertEqual(db.execute(models.BankTotals.select()).one().cents-bank_before,50000)
            points=db.query(models.PlusPoint).filter_by(reason='city_pvp_transfer').all()
            self.assertEqual(len(points),2);self.assertEqual(sum(p.amount for p in points),0)

    def test_home_invitation_ownership_guest_access_and_expiry(self):
        self.buy('studio');city.operate(2,now=100)
        with self.assertRaises(PermissionError):city.operate(2,self.request('invite_home',item='studio',target=1),101)
        city.operate(1,self.request('invite_home',item='studio',target=2),101)
        result=city.operate(2,now=102);self.assertEqual(result['state']['home_invites'][0]['owner'],1)
        self.position(2,320,390)
        self.assertEqual(city.operate(2,self.request('enter',owner=1,item='studio'),103)['home']['owner'],1)
        with self.assertRaises(ValueError):city.operate(1,self.request('invite_home',item='studio',target=True),104)

    def test_gang_permissions_fee_confirmation_membership_and_price_persistence(self):
        for uid in (1,2):city.operate(uid,now=100)
        with self.assertRaises(PermissionError):city.operate(2,self.request('gang_create',name='SCM City',fee=100),101)
        city.operate(1,self.request('gang_create',name='SCM City',fee=200),101)
        with self.session() as db:gid=db.query(city.CityGang.id).scalar()
        with self.assertRaises(city.Conflict):city.operate(2,self.request('gang_join',gang=gid,expected_price=100),102)
        req=self.request('gang_join',gang=gid,expected_price=200)
        self.assertEqual(city.operate(2,req,103)['balance'],99800)
        self.assertEqual(city.operate(2,req,104)['balance'],99800)
        with self.assertRaises(ValueError):city.operate(2,self.request('gang_join',gang=gid,expected_price=200),105)
        city.operate(1,self.request('gang_price',gang=gid,fee=500),106)
        city.init_city()
        with self.session() as db:self.assertEqual(db.get(city.CityGang,gid).fee,500)
        city.operate(1,self.request('gang_remove',gang=gid,target=2),107)
        with self.session() as db:self.assertIsNone(db.get(city.CityGangMember,2))

    def test_impound_has_five_visual_slots_but_all_cars_are_retrievable(self):
        # Large wallet to own all seven distinct vehicle models.
        with self.session() as db:
            db.add(models.PlusPoint(chat_id=-100,giver_id=1,receiver_id=1,amount=500000,reason='test'));db.commit()
        self.buy('studio');self.buy('loft');self.buy('penthouse')
        cars=[i['id'] for i in city.CATALOG if i['kind']=='car']
        for car in cars:self.buy(car)
        with self.session() as db:
            for car in cars:db.add(city.CityParking(owner_id=1,item=car,deadline=101))
            db.commit()
        result=city.operate(1,now=102)
        self.assertEqual(len(result['impound_cars']),5);self.assertEqual(set(result['impounded']),set(cars))
        venue=next(b for b in city.LANDMARKS if b['kind']=='impound');self.position(1,venue['x']+venue['w']/2,venue['y']+venue['h']+45)
        released=city.operate(1,self.request('release_car',item=cars[-1],expected_price=1500),103)
        self.assertIn(cars[-1],released['state']['garaged']);self.assertNotIn(cars[-1],released['impounded']);self.assertEqual(released['self']['driving'],'')

    def test_streets_never_cross_building_or_park_plots(self):
        self.assertTrue(city.ROADS)
        for r in city.ROADS:
            if r['x1']==r['x2']:x,y,w,h=r['x1']-r['half'],r['y1'],r['half']*2,r['y2']-r['y1']
            else:x,y,w,h=r['x1'],r['y1']-r['half'],r['x2']-r['x1'],r['half']*2
            for b in city.BUILDINGS:
                overlap=min(x+w,b['x']+b['w'])-max(x,b['x'])>0 and min(y+h,b['y']+b['h'])-max(y,b['y'])>0
                if r['kind']=='driveway' and (b.get('kind')=='fuel' or b.get('kind')=='impound' and r.get('parking')=='impound'):
                    for solid in b['solids']:
                        blocked=min(x+w,solid['x']+solid['w'])-max(x,solid['x'])>0 and min(y+h,solid['y']+solid['h'])-max(y,solid['y'])>0
                        self.assertFalse(blocked,(r,solid))
                else:self.assertFalse(overlap,(r,b['name']))

    def test_npc_traffic_uses_right_lanes_and_smooth_turns(self):
        import math
        checked=0
        for t in range(0,400):
            for car in city.traffic_at(t*.5):
                self.assertTrue(city.city_free(car['x'],car['y']))
                if abs(math.sin(car['angle']))<.001 and 1300<car['x']<2200:
                    center=465 if car['y']<700 else 985
                    self.assertAlmostEqual((car['y']-center)*math.cos(car['angle']),24,places=3);checked+=1
                if abs(math.cos(car['angle']))<.001 and 600<car['y']<850:
                    center=min([610,1190,2350],key=lambda x:abs(x-car['x']))
                    self.assertAlmostEqual((car['x']-center)*-math.sin(car['angle']),24,places=3);checked+=1
        self.assertGreater(checked,100)
        for car in city.TRAFFIC:
            route=car['route'];angles=[math.atan2(route[(i+1)%len(route)][1]-p[1],route[(i+1)%len(route)][0]-p[0]) for i,p in enumerate(route[:-1] if car.get('service_cycle') else route)]
            for a,b in zip(angles,angles[1:] if car.get('service_cycle') else angles[1:]+angles[:1]):self.assertLess(abs(math.atan2(math.sin(b-a),math.cos(b-a))),.4)

    def test_new_venue_parking_is_usable_and_outside_street_lanes(self):
        for venue,count in [('casino',5),('council',4),('hospital',2),('furniture',2),('cinema',2)]:
            bays=[b for b in city.PARKING if b.get('venue')==venue]
            self.assertEqual(len(bays),count)
            for bay in bays:
                x,y=bay['x']+bay['w']/2,bay['y']+bay['h']/2
                self.assertTrue(city.city_free(x,y),(venue,x,y))
                self.assertTrue(city.legal_parking(x,y))
                for road in city.ROADS:
                    if road['kind']!='street':continue
                    inside=(road['x1']-road['half']<x<road['x1']+road['half'] and road['y1']<y<road['y2']) if road['x1']==road['x2'] else (road['x1']<x<road['x2'] and road['y1']-road['half']<y<road['y1']+road['half'])
                    self.assertFalse(inside,(venue,road))
        self.assertTrue(all(r['half']>=42 for r in city.ROADS if r['kind']=='street'))
        self.assertTrue(any(r['y1']==r['y2']==1990 and r['x1']<=1190 and r['x2']>=2350 for r in city.ROADS),'wide boulevard must remain connected under the park')

    def test_all_three_pumps_accept_litres_only_in_the_service_bay(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101)
        for i,pump in enumerate(city.FUEL_PUMPS):
            self.position(1,pump['service'][0],1505,moved=101+i)
            arrived=city.operate(1,{'action':'move','x':pump['service'][0],'y':pump['service'][1],'angle':-1.57,'path':[[pump['service'][0],1460],[pump['service'][0],1420],[*pump['service']]]},102+i)
            self.assertEqual(arrived['self']['y'],pump['service'][1])
            self.assertTrue(city.city_free(*pump['service']))
            with self.session() as db:
                row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['fuel']={'compact':50};row.state=city.encode(state);db.commit()
            result=city.operate(1,self.request('refuel',liters=5,expected_amount=50),102+i)
            self.assertEqual(result['fuel'],55)
        self.position(1,2620,1455)
        with self.assertRaises(ValueError):city.operate(1,self.request('refuel',liters=5,expected_amount=50),110)
        for solid in city.FUEL_STATION['solids']:self.assertFalse(city.city_free(solid['x']+solid['w']/2,solid['y']+solid['h']/2))

    def test_hospital_has_separate_parking_and_access_lane(self):
        hospital=next(b for b in city.LANDMARKS if b['kind']=='hospital')
        bays=[b for b in city.PARKING if 1500<b['y']<1650]
        self.assertEqual(len(bays),2)
        drive=next(r for r in city.ROADS if r['kind']=='driveway')
        self.assertGreater(drive['y1']-drive['half'],hospital['y']+hospital['h'])
        self.assertTrue(city.city_free(*hospital['door']))
        for bay in bays:
            self.assertLessEqual(bay['y']+bay['h'],drive['y1']-drive['half'])
            self.assertTrue(city.legal_parking(bay['x']+bay['w']/2,bay['y']+bay['h']/2))

    def test_loft_entry_is_a_home_and_preserves_owned_inventory(self):
        self.buy('loft');self.buy('chair')
        self.position(1,*city.ITEMS['loft']['door'])
        result=city.operate(1,self.request('enter',item='loft'),101)
        self.assertEqual(result['home']['item'],'loft')
        self.assertEqual(result['self']['scene'],'home:1:loft')
        self.assertEqual(len(result['state']['furniture']),1)
        self.assertEqual(city.operate(1,self.request('exit'),102)['self']['y'],city.ITEMS['loft']['door'][1])

    def fire_weapon(self,weapon,kind='air',count=1,**target):
        self.buy(weapon);city.operate(1,self.request('combat_mode',item=weapon),101)
        now=102.;result=None
        for _ in range(count):
            current=city.operate(1,now=now)
            now=max(now,current['state'].get('reload_until',{}).get(weapon,0)+.001)
            result=city.operate(1,self.request('attack',target_kind=kind,**target),now)
            now+=.56 if weapon=='pistol' else .21
        return result,now

    def test_real_catalog_contains_roads_signals_and_population(self):
        import asyncio
        with patch.object(city,'principal',return_value=1):response=asyncio.run(city.catalog_api(None))
        catalog=json.loads(response.body)
        self.assertEqual(catalog['map']['roads'],city.ROADS)
        self.assertEqual(len(catalog['map']['signals']),8)
        self.assertGreaterEqual(len(catalog['map']['pedestrians']),6)
        self.assertIn('stops',catalog['map']['traffic'][0])

    def test_pistol_seven_round_magazine_and_two_second_automatic_reload(self):
        self.position(1,1000,2500);self.buy('pistol');city.operate(1,self.request('combat_mode',item='pistol'),100)
        for i in range(7):result=city.operate(1,self.request('attack',target_kind='air',angle=3.14),101+i*.56)
        end=101+6*.56;self.assertEqual(result['state']['magazines']['pistol'],0);self.assertEqual(result['state']['ammo']['pistol'],23)
        self.assertAlmostEqual(result['state']['reload_until']['pistol'],end+2)
        with self.assertRaisesRegex(ValueError,'перезарядка'):city.operate(1,self.request('attack',target_kind='air',angle=3.14),end+1.99)
        result=city.operate(1,self.request('attack',target_kind='air',angle=3.14),end+2.01)
        self.assertEqual(result['state']['magazines']['pistol'],6);self.assertEqual(result['state']['ammo']['pistol'],22)

    def test_rifle_thirty_round_magazine_and_six_second_reload(self):
        self.position(1,1000,2500);self.buy('rifle');city.operate(1,self.request('combat_mode',item='rifle'),100)
        for i in range(30):result=city.operate(1,self.request('attack',target_kind='air',angle=3.14),101+i*.21)
        end=101+29*.21;self.assertEqual(result['state']['magazines']['rifle'],0)
        self.assertEqual(result['state']['ammo']['rifle'],60);self.assertAlmostEqual(result['state']['reload_until']['rifle'],end+6)
        with self.assertRaisesRegex(ValueError,'перезарядка'):city.operate(1,self.request('attack',target_kind='air',angle=3.14),end+5.99)
        result=city.operate(1,self.request('attack',target_kind='air',angle=3.14),end+6.01)
        self.assertEqual(result['state']['magazines']['rifle'],29)

    def test_shot_without_target_consumes_one_round_and_retry_is_safe(self):
        self.position(1,1000,2500);self.buy('pistol');city.operate(1,self.request('combat_mode',item='pistol'),100)
        req=self.request('attack',target_kind='air',angle=3.14)
        a=city.operate(1,req,101);b=city.operate(1,req,102)
        self.assertEqual(a['state']['ammo']['pistol'],29);self.assertEqual(b['state']['ammo']['pistol'],29)
        self.assertEqual(a['state']['combat_event']['target_kind'],'air')
        self.assertEqual(a['state']['combat_event']['damage'],0)

    @patch.object(city.world,'crime')
    def test_bot_car_requires_exactly_100_rifle_or_150_pistol_hits(self,_crime):
        for weapon,count in [('rifle',100),('pistol',150)]:
            item='npc_1' if weapon=='rifle' else 'npc_2';car=next(v for v in city.SCENERY_CARS if v['item']==item)
            self.position(1,car['x']-60,car['y']);self.buy(weapon);self.buy(weapon+'_ammo');self.buy(weapon+'_ammo');self.buy(weapon+'_ammo');self.buy(weapon+'_ammo')
            city.operate(1,self.request('combat_mode',item=weapon),101);now=300 if weapon=='pistol' else 102
            for shot in range(count):
                current=city.operate(1,now=now);now=max(now,current['state'].get('reload_until',{}).get(weapon,0)+.001)
                req=self.request('attack',target_kind='vehicle',target_owner=0,item=item)
                result=city.operate(1,req,now)
                self.assertEqual(result['state']['combat_event']['defeated'],shot==count-1)
                now+=.56 if weapon=='pistol' else .21
            with self.session() as db:self.assertEqual(db.get(city.world.WorldVehicle,(0,item)).hp,0)
            retry=city.operate(1,req,now);self.assertEqual(retry['state']['ammo'][weapon],result['state']['ammo'][weapon])
            self.assertTrue(any(v['item']==item for v in result['world']['wrecks']))
            self.assertFalse(any(v['item']==item for v in city.operate(1,now=now+11)['world']['wrecks']))

    def test_fists_cannot_damage_a_vehicle(self):
        city.operate(1,self.request('combat_mode',item='fists'),100)
        self.position(1,715,1210)
        with self.assertRaisesRegex(ValueError,'Кулаками'):city.operate(1,self.request('attack',target_kind='vehicle',target_owner=0,item='npc_1'),101)
        with self.session() as db:self.assertIsNone(db.get(city.world.WorldVehicle,(0,'npc_1')))

    def test_npc_death_body_ten_seconds_and_respawn_sixty(self):
        self.buy('rifle');city.operate(1,self.request('combat_mode',item='rifle'),100)
        for shot in range(5):
            now=101+shot*.21
            with self.session() as db:target=next(n for n in city.world.npc_view(db,now) if n['id']=='walker_1')
            x,y=next((target['x']+dx,target['y']+dy) for dx,dy in [(0,-40),(0,40),(40,0),(-40,0)] if city.city_free(target['x']+dx,target['y']+dy) and city.world.clear_line((target['x']+dx,target['y']+dy),(target['x'],target['y'])))
            self.position(1,x,y,moved=now)
            result=city.operate(1,self.request('attack',target_kind='npc',npc='walker_1'),now)
        dead=next(n for n in result['world']['npcs'] if n['id']=='walker_1');self.assertTrue(dead['dead'])
        self.assertFalse(any(n['id']=='walker_1' for n in city.operate(1,now=now+11)['world']['npcs']))
        respawn=next(n for n in city.operate(1,now=now+61)['world']['npcs'] if n['id']=='walker_1');self.assertFalse(respawn.get('dead',False));self.assertEqual(respawn['health'],100)

    def test_money_drop_is_collected_once_and_cannot_be_claimed_remotely(self):
        self.position(1,900,1080);self.position(2,900,1080)
        with self.session() as db:db.add(city.world.WorldDrop(x=900,y=1080,amount=20,expires=500));db.commit()
        a=city.operate(1,now=101);b=city.operate(2,now=101);again=city.operate(1,now=102)
        self.assertEqual(a['balance'],100020);self.assertEqual(b['balance'],100000);self.assertEqual(again['balance'],100020)
        with self.session() as db:self.assertEqual(db.query(models.PlusPoint).filter_by(reason='city_npc_pickup').count(),1)

    def test_police_arrest_fine_1500_and_reconnect_clears_wanted(self):
        self.position(1,900,1080);self.change_state(1,wanted={'level':1,'expires':500},police=[{'x':925,'y':1080,'angle':0,'last_shot':100}],_police_at=100)
        a=city.operate(1,now=101);self.assertEqual(a['balance'],98500);self.assertNotIn('wanted',a['state'])
        self.assertEqual(city.operate(1,now=102)['balance'],98500)
        self.change_state(1,wanted={'level':5,'expires':1000},police=[])
        self.assertNotIn('wanted',city.operate(1,self.request('arrive'),103)['state'])

    def test_police_tenth_hit_respawns_at_hospital_without_looting(self):
        self.position(1,900,1080);self.change_state(1,wanted={'level':2,'expires':500},police=[{'x':1050,'y':1080,'angle':3.14,'last_shot':100}],_police_at=100)
        for i in range(9):result=city.operate(1,now=101+i*.6)
        self.assertEqual(result['self']['health'],10)
        result=city.operate(1,now=106.4);self.assertEqual(result['self']['health'],100);self.assertEqual(result['self']['life'],1)
        self.assertEqual([result['self']['x'],result['self']['y']],next(b['door'] for b in city.LANDMARKS if b['kind']=='hospital'))
        self.assertEqual(result['balance'],100000)

    def test_hidden_wanted_expires_in_thirty_seconds_or_five_minutes(self):
        self.position(1,900,925)
        for level,duration in [(1,30),(5,300)]:
            start=1000+level*500
            self.change_state(1,wanted={'level':level,'expires':start+duration},police=[{'x':900,'y':390,'angle':0,'last_shot':start}],_world_at=0,_police_at=start)
            before=city.operate(1,now=start+duration-.1);self.assertEqual(before['state']['wanted']['level'],level)
            after=city.operate(1,now=start+duration+.3);self.assertNotIn('wanted',after['state'])

    def test_traffic_yields_to_blocked_lane_and_resumes_from_same_position(self):
        entity={'item':'traffic_queue_test','route':[[0,0],[1000,0],[1000,100],[0,100]],
                'speed':40,'phase':0,'stops':[]}
        start=10.0
        with patch.object(city,'TRAFFIC',[entity]),self.session() as db:
            initial=city.traffic_at(start,db)[0]
            blocker={'x':initial['x']+115,'y':0}
            city.world.update_traffic_queues(db,start,[{**blocker,'y':42}])
            self.assertEqual(city.world.traffic_anchors(db),{})
            city.world.update_traffic_queues(db,start,[blocker])
            braking=city.traffic_at(start+.35,db)[0]
            self.assertGreater(braking['x'],initial['x'])
            self.assertLess(braking['walking'],initial['walking'])
            self.assertTrue(braking['braking'])
            standing=city.traffic_at(start+1.4,db)[0]
            self.assertTrue(standing['stopped'])
            self.assertGreaterEqual(blocker['x']-standing['x'],72)
            city.world.update_traffic_queues(db,start+1.9,[blocker])
            held=city.traffic_at(start+3.4,db)[0]
            self.assertEqual(held['x'],standing['x'])
            resumed=city.traffic_at(start+4.8,db)[0]
            self.assertGreater(resumed['x'],held['x'])
            self.assertLess(resumed['x']-held['x'],1)


    def test_traffic_queue_propagates_to_followers_but_not_opposing_lane(self):
        route=[[0,0],[1000,0],[1000,100],[0,100]]
        spec={'route':route,'speed':40,'stops':[]}
        lead={**spec,'item':'traffic_queue_lead','phase':100}
        follower={**spec,'item':'traffic_queue_follower','phase':0}
        opposite={**spec,'item':'traffic_queue_opposite','phase':54,
                  'route':[[1000,15],[0,15],[0,-100],[1000,-100]]}
        start=10.
        with patch.object(city,'TRAFFIC',[follower,opposite,lead]),self.session() as db:
            city.world.update_traffic_queues(db,start,[{'x':616,'y':0}])
            queued=city.world.traffic_anchors(db)
            self.assertEqual(set(queued),{lead['item'],follower['item']})
            cars={v['item']:v for v in city.traffic_at(start+1.5,db)}
            self.assertTrue(cars[lead['item']]['stopped'])
            self.assertTrue(cars[follower['item']]['stopped'])
            self.assertGreaterEqual(cars[lead['item']]['x']-cars[follower['item']]['x'],72)
            self.assertFalse(cars[opposite['item']]['stopped'])
            city.world.update_traffic_queues(db,start+2,[])
            released={v['item']:v for v in city.traffic_at(start+4.1,db)}
            self.assertGreater(released[lead['item']]['walking'],0)
            self.assertTrue(released[follower['item']]['stopped'])
            follow=next(v for v in city.traffic_at(start+4.9,db) if v['item']==follower['item'])
            self.assertGreater(follow['walking'],0)
            self.assertLess(follow['x']-cars[follower['item']]['x'],1)


    def test_traffic_brakes_before_red_and_accelerates_after_green(self):
        entity=city.TRAFFIC[0]
        motion=lambda t:city.world.motion(entity,t)
        braking_at=next(t/20 for t in range(600,6000)
                        if motion(t/20)['braking'] and motion(t/20)['walking']>2)
        braking=motion(braking_at)
        slower=motion(braking_at+.05)
        self.assertGreater(braking['walking'],slower['walking'])
        self.assertGreater(slower['progress'],braking['progress'])
        stopped_at=next(braking_at+n/20 for n in range(1,600)
                        if motion(braking_at+n/20)['stopped'])
        resumed_at=next(stopped_at+n/20 for n in range(1,720)
                        if motion(stopped_at+n/20)['walking']>0)
        self.assertLess(motion(resumed_at)['walking'],entity['speed'])
        self.assertGreater(motion(resumed_at+.08)['walking'],motion(resumed_at)['walking'])

        frames=city.world.traffic_preview(entity,braking_at,None)
        future=motion(braking_at+.25)
        self.assertAlmostEqual(frames[0][0],future['progress'],places=4)
        self.assertAlmostEqual(frames[0][1],future['walking'],places=3)


    def test_traffic_stops_for_red_and_people_wait_for_crossing(self):
        stopped=0;walk_wait=0
        flow=city.TRAFFIC[0]
        for t in range(30,300):
            pose=city.world.motion(flow,t)
            if pose['stopped']:
                next_pose=city.world.motion(flow,t+.1)
                if next_pose['stopped']:
                    self.assertAlmostEqual(pose['x'],next_pose['x']);self.assertAlmostEqual(pose['y'],next_pose['y']);stopped+=1
            person=city.world.motion(city.world.PEDESTRIANS[0],t)
            if person['stopped']:walk_wait+=1
        self.assertGreater(stopped,20);self.assertGreater(walk_wait,20)
        self.assertTrue(city.world.green(25,'ped'));self.assertFalse(city.world.green(25,'ns'));self.assertFalse(city.world.green(25,'ew'))


    def test_chase_police_are_visible_and_targetable_by_other_nearby_players(self):
        self.position(1,900,1080);self.position(2,1110,1080)
        self.change_state(1,wanted={'level':2,'expires':500},police=[{'x':1050,'y':1080,'angle':3.14,'last_shot':100}],_police_at=100)
        self.buy('rifle',2);city.operate(2,self.request('combat_mode',item='rifle'),100)
        view=city.operate(2,now=100.5)
        self.assertTrue(any(p['id']=='chase_1_0' for p in view['world']['police']))
        city.operate(2,self.request('attack',target_kind='npc',npc='chase_1_0'),101)
        with self.session() as db:self.assertEqual(json.loads(db.get(city.CityPlayer,1).state)['police'][0]['hp'],240)

    def test_two_players_cannot_duplicate_the_same_drop(self):
        self.position(1,900,1080);self.position(2,900,1080)
        with self.session() as db:db.add(city.world.WorldDrop(x=900,y=1080,amount=10,expires=500));db.commit()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda uid:city.operate(uid,now=101),(1,2)))
        self.assertEqual(sum(r['balance'] for r in results),200010)
        with self.session() as db:self.assertEqual(db.query(models.PlusPoint).filter_by(reason='city_npc_pickup').count(),1)

    def test_ammo_replenishment_starts_reload_without_a_failed_shot(self):
        self.position(1,1000,2500);self.buy('pistol')
        self.change_state(1,ammo={'pistol':0},magazines={'pistol':0},reload_until={})
        result=city.operate(1,self.request('buy',item='pistol_ammo'),101)
        self.assertEqual(result['state']['reload_until']['pistol'],103)
        city.operate(1,self.request('combat_mode',item='pistol'),101.1)
        with self.assertRaisesRegex(ValueError,'перезарядка'):city.operate(1,self.request('attack',target_kind='air',angle=3.14),102.9)
        result=city.operate(1,self.request('attack',target_kind='air',angle=3.14),103.1)
        self.assertEqual(result['state']['ammo']['pistol'],29)

    def test_lightweight_ring_bypasses_world_and_wallet(self):
        active=self.join_boxers()
        with patch.object(city.world,'snapshot',side_effect=AssertionError('world simulation')), patch.object(city,'_wallet_read',side_effect=AssertionError('wallet read')):
            result=city.operate_boxing(1,now=106)
        self.assertEqual(result['boxing']['id'],active['boxing']['id'])
        self.assertNotIn('world',result)

    def test_lightweight_ring_command_retry_is_idempotent(self):
        active=self.join_boxers()
        request=self.request('boxing_jab',bout_id=active['boxing']['id'],sent_ms=106000)
        city.operate_boxing(1,request,106)
        city.operate_boxing(1,request,106.1)
        result=city.operate_boxing(1,now=106.2)
        self.assertEqual(result['boxing']['fighters'][1]['health'],92)
        self.assertEqual(result['boxing']['fighters'][0]['stats']['thrown'],1)

    def test_lightweight_ring_drops_stale_punch(self):
        active=self.join_boxers()
        request=self.request('boxing_jab',bout_id=active['boxing']['id'],sent_ms=106000)
        result=city.operate_boxing(1,request,108)
        self.assertEqual(result['rejected'],'Команда устарела')
        self.assertEqual(result['boxing']['fighters'][1]['health'],100)

    def test_lightweight_ring_rejects_other_bout_and_world_actions(self):
        active=self.join_boxers()
        with self.assertRaises(city.Conflict):city.operate_boxing(1,self.request('boxing_jab',bout_id=9999),106)
        with self.assertRaises(ValueError):city.operate_boxing(1,self.request('buy',bout_id=active['boxing']['id'],item='pistol'),106)
        with self.assertRaises(ValueError):city.operate_boxing(1,{'action':'boxing_jab','bout_id':active['boxing']['id'],'request_key':'bad'},106)

    def test_lightweight_ring_finished_result_persists(self):
        self.join_boxers()
        result=city.operate_boxing(1,now=300)
        self.assertEqual(result['boxing']['status'],'finished')
        self.assertEqual(result['boxing']['reason'],'decision')
        with self.session() as db:self.assertEqual(city.latest_bout(db,1).status,'finished')

    def test_gesture_body_punch_preserves_hand_and_damage(self):
        active=self.join_boxers()
        city.operate_boxing(1,self.request('boxing_step',bout_id=active['boxing']['id'],direction=1),105.5)
        result=city.operate_boxing(1,self.request('boxing_body',bout_id=active['boxing']['id'],hand='right'),106)
        self.assertEqual(result['boxing']['events'][-1]['hand'],'right')
        result=city.operate_boxing(1,now=106.3)
        impact=result['boxing']['events'][-1]
        self.assertEqual(impact['action'],'boxing_body')
        self.assertEqual(impact['hand'],'right')
        self.assertEqual(result['boxing']['fighters'][1]['health'],90)

    def test_gesture_rejects_invalid_hand(self):
        active=self.join_boxers()
        result=city.operate_boxing(1,self.request('boxing_jab',bout_id=active['boxing']['id'],hand='third'),106)
        self.assertEqual(result['boxing']['fighters'][1]['health'],100)
        self.assertIn('руку',result['rejected'])

    def test_city_pond_bridge_is_passable_but_water_remains_blocked(self):
        pond=city.POND;bridge=pond['bridge'];cy=bridge['y']+bridge['h']/2
        for x in range(int(bridge['x']),int(bridge['x']+bridge['w'])+1,12):
            self.assertTrue(city.city_free(x,cy),(x,cy))
        self.assertFalse(city.city_free(pond['x']+pond['w']/2,cy-30))
        self.assertFalse(city.city_free(pond['x']+pond['w']/2,cy+30))
        self.assertTrue(city.city_free(pond['x']+pond['w']/2,bridge['y']+7))
        self.assertFalse(city.city_free(pond['x']+pond['w']/2,bridge['y']+6.9))



    def test_all_parking_bays_and_access_corridors_clear_solids(self):
        ids=set()
        for bay in city.PARKING:
            self.assertNotIn(bay['id'],ids);ids.add(bay['id'])
            for x in [bay['x']+1,bay['x']+bay['w']/2,bay['x']+bay['w']-1]:
                for y in [bay['y']+1,bay['y']+bay['h']/2,bay['y']+bay['h']-1]:self.assertTrue(city.city_free(x,y),(bay['id'],x,y))
        for area in city.PARKING_AREAS:
            self.assertTrue(area['access']);self.assertTrue(set(area['bays'])<=ids)
            for road in area['access']:
                for i in range(21):
                    x=road['x1']+(road['x2']-road['x1'])*i/20;y=road['y1']+(road['y2']-road['y1'])*i/20
                    for d in [-18,0,18]:self.assertTrue(city.city_free(x+(d if road['x1']==road['x2'] else 0),y+(d if road['y1']==road['y2'] else 0)),(area['id'],x,y,d))

    def test_venue_entry_requires_nearby_player_on_foot(self):
        for item in ['casino','ebank','unknown']:
            with self.assertRaises(ValueError):city.operate(1,self.request('venue_enter',item=item),101)
        self.buy('compact');self.position(1,2620,405)
        city.operate(1,self.request('drive',item='compact'),101)
        with self.assertRaises(ValueError):city.operate(1,self.request('venue_enter',item='ebank'),102)

    def test_atm_slots_and_poker_launch_resume_and_return_to_street(self):
        for item,point in [('ebank',[2620,405]),('casino',[610,2385])]:
            self.position(1,*point)
            enter=self.request('venue_enter',item=item)
            result=city.operate(1,enter,101)
            self.assertEqual(result['space']['venue'],item)
            expected = ({f'atm-{i}': ('atm', '/bank') for i in range(1, 4)}
                        if item == 'ebank' else {
                            **{f'slots-{i}': ('slots', '/slots') for i in range(1, 4)},
                            'poker': ('poker', '/poker'),
                            'roulette-1': ('roulette', '/casino'),
                            'roulette-2': ('roulette', '/casino'),
                            'lobby': ('lobby', '/casino'),
                        })
            machines = result['space']['machines']
            self.assertEqual(len(machines), len(expected))
            self.assertEqual({m['id']: (m['kind'], m['path']) for m in machines}, expected)
            for machine in machines:
                self.assertTrue(city.venues.free('venue:'+item, machine['x'], machine['y']))
            replay=city.operate(1,enter,102);self.assertEqual(replay['self']['scene'],'venue:'+item)
            with self.assertRaises(ValueError):city.operate(1,self.request('venue_app',item=result['space']['machines'][0]['id']),103)
            for machine in result['space']['machines']:
                self.position(1,machine['x'],machine['y'],scene='venue:'+item)
                launched=city.operate(1,self.request('venue_app',item=machine['id']),104)
                self.assertEqual(launched['state']['_venue_app']['path'],machine['path'])
                resumed=city.operate(1,self.request('resume'),105)
                self.assertEqual(resumed['self']['scene'],'venue:'+item)
                self.assertEqual([resumed['self']['x'],resumed['self']['y']],[machine['x'],machine['y']])
                self.assertEqual(resumed['balance'],100000)
            self.position(1,*result['space']['exit'],scene='venue:'+item)
            out=city.operate(1,self.request('exit'),106)
            self.assertEqual(out['self']['scene'],'city');self.assertEqual([out['self']['x'],out['self']['y']],point)

    def test_venue_movement_uses_room_walls_and_fixtures(self):
        self.position(1,2620,405);city.operate(1,self.request('venue_enter',item='ebank'),101)
        self.position(1,12,6,scene='venue:ebank',moved=101)
        moved=city.operate(1,{'action':'move','x':12,'y':3,'angle':0},102)
        self.assertGreater(moved['self']['y'],4)
        self.assertTrue(city.venues.free('venue:ebank',moved['self']['x'],moved['self']['y']))
        self.assertFalse(city.venues.free('venue:ebank',0,0))
        with self.assertRaises(ValueError):city.operate(1,self.request('exit'),103)


    def test_camera_aim_head_body_legs_and_miss_are_server_resolved(self):
        import math
        for label,pitch,damage in [('head',0,20),('body',math.atan2(9,40),10),('legs',math.atan2(22,40),7.5),('miss',-.6,0)]:
            with self.subTest(label=label):
                self.prepare_weapon('pistol')
                with self.session() as db:
                    row=db.get(city.CityPlayer,2);state=json.loads(row.state);state['health']=100;row.state=city.encode(state)
                    row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['last_attack']=0;state['ammo']['pistol']=30;state['magazines']['pistol']=7;state['reload_until']={};row.state=city.encode(state);db.commit()
                req=self.request('attack',target_kind='air',aim={'yaw':0,'pitch':pitch},hit_zone='head',damage=99999)
                result=city.operate(1,req,101)
                self.assertAlmostEqual(city.operate(2,now=101.01)['self']['health'],100-damage)
                self.assertEqual(result['state']['ammo']['pistol'],29)
                self.assertEqual(result['state']['combat_event']['hit_zone'],label)
                city.operate(1,req,101.02)
                self.assertAlmostEqual(city.operate(2,now=101.03)['self']['health'],100-damage)
                # Reset ownership for the next subcase, retaining the same isolated DB.
                with self.session() as db:
                    row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['weapons']=[];row.state=city.encode(state);db.commit()

    def test_legacy_hit_zone_field_cannot_claim_a_headshot(self):
        self.prepare_weapon('pistol')
        result=city.operate(1,self.request('attack',target=2,hit_zone='head',_hit_zone='head',damage=99999),101)
        self.assertEqual(result['state']['combat_event']['hit_zone'],'body')
        self.assertEqual(city.operate(2,now=101.1)['self']['health'],90)

    def test_invalid_camera_aim_rolls_back_ammo_including_batches(self):
        self.prepare_weapon('rifle')
        for aim in [None,{}, {'yaw':True,'pitch':0},{'yaw':float('nan'),'pitch':0},{'yaw':0,'pitch':2}, {'yaw':0,'pitch':float('inf')}]:
            with self.subTest(aim=aim):
                for action in ['attack','fire_batch']:
                    data={'target_kind':'air','aim':aim} if action=='attack' else {'weapon':'rifle','shots':[{'target_kind':'air','aim':aim}]}
                    with self.assertRaises(ValueError):city.operate(1,self.request(action,**data),101)
                    self.assertEqual(city.operate(1,now=101)['state']['ammo']['rifle'],90)

    def test_camera_aim_batch_keeps_each_confirmed_hit_and_ammo(self):
        import math
        self.prepare_weapon('rifle')
        with self.session() as db:
            row=db.get(city.CityPlayer,1);state=json.loads(row.state);state['last_attack']=100.5;row.state=city.encode(state);db.commit()
        shots=[{'target_kind':'air','aim':{'yaw':0,'pitch':p}} for p in [0,math.atan2(9,40),-.6]]
        req=self.request('fire_batch',weapon='rifle',shots=shots)
        result=city.operate(1,req,102)
        self.assertEqual(result['state']['fire_result']['accepted'],3)
        self.assertEqual([e['hit_zone'] for e in result['state']['fire_events']],['head','body','miss'])
        self.assertEqual(city.operate(2,now=102.1)['self']['health'],40)
        self.assertEqual(result['state']['ammo']['rifle'],87)
        repeated=city.operate(1,req,102.2)
        self.assertEqual(repeated['state']['ammo']['rifle'],87)

    def test_camera_aim_cannot_hit_through_a_building(self):
        self.prepare_weapon('pistol');self.position(1,500,390);self.position(2,500,100)
        result=city.operate(1,self.request('attack',target_kind='air',aim={'yaw':-1.5707963267948966,'pitch':0}),101)
        self.assertEqual(result['state']['combat_event']['damage'],0)
        self.assertEqual(city.operate(2,now=101.1)['self']['health'],100)

    def test_npc_headshot_uses_same_authoritative_volume(self):
        self.prepare_weapon('pistol');self.position(2,1000,2500)
        npc={'id':'aim-test-npc','x':940,'y':1080,'angle':0,'health':100,'appearance':{'gender':'male'},'name':'Test'}
        with patch.object(city.world,'npc_view',return_value=[npc]):
            result=city.operate(1,self.request('attack',target_kind='air',aim={'yaw':0,'pitch':0}),101)
        self.assertEqual(result['state']['combat_event']['hit_zone'],'head')
        self.assertEqual(result['state']['combat_event']['damage'],20)
        with self.session() as db:self.assertEqual(json.loads(db.get(city.world.WorldNpc,'aim-test-npc').state)['hp'],240)

    def test_all_shop_rooms_have_validated_counter_and_return(self):
        for kind in city.venues.SHOP_TITLES:
            b=city.venues.building(kind,city.BUILDINGS);point=b.get('door',[b['x']+b['w']/2,b['y']+b['h']+45]);self.position(1,*point)
            entered=city.operate(1,self.request('venue_enter',item=kind),101)
            self.assertEqual(entered['space']['shop'],kind)
            with self.assertRaises(ValueError):city.operate(1,self.request('venue_shop',item='counter'),101.1)
            self.position(1,12,5,scene='venue:'+kind)
            opened=city.operate(1,self.request('venue_shop',item='counter'),102)
            self.assertEqual(opened['state']['interior'],kind)
            with self.assertRaises(ValueError):city.operate(1,self.request('venue_app',item='counter'),102.1)
            closed=city.operate(1,self.request('shop_exit'),103)
            self.assertEqual(closed['self']['scene'],'venue:'+kind);self.assertNotIn('interior',closed['state'])
            self.position(1,*entered['space']['exit'],scene='venue:'+kind)
            left=city.operate(1,self.request('exit'),104)
            self.assertEqual(left['self']['scene'],'city');self.assertEqual([left['self']['x'],left['self']['y']],point)
            self.assertEqual(left['balance'],100000)

    def test_public_building_rooms_validate_entry_and_return(self):
        for kind in city.venues.VISIT_TITLES:
            b=city.venues.building(kind,city.BUILDINGS)
            point=b.get('door',[b['x']+b['w']/2,b['y']+b['h']+45])
            self.position(1,1000,2500)
            with self.assertRaises(ValueError):city.operate(1,self.request('venue_enter',item=kind),100)
            self.position(1,*point)
            entered=city.operate(1,self.request('venue_enter',item=kind),101)
            self.assertEqual(entered['space']['venue'],kind)
            with self.assertRaises(ValueError):city.operate(1,self.request('venue_app',item='reception'),102)
            self.position(1,*entered['space']['exit'],scene='venue:'+kind)
            left=city.operate(1,self.request('exit'),103)
            self.assertEqual(left['self']['scene'],'city')
            self.assertEqual([left['self']['x'],left['self']['y']],point)

    def test_camera_shot_reports_real_ground_contact_without_damage(self):
        self.prepare_weapon('pistol');self.position(2,1000,2500)
        with patch.object(city.world,'npc_view',return_value=[]):
            result=city.operate(1,self.request('attack',target_kind='air',aim={'yaw':0,'pitch':.5}),101)
        event=result['state']['combat_event']
        self.assertEqual(event['damage'],0);self.assertEqual(event['surface'],'ground')
        self.assertAlmostEqual(event['tz'],0,places=6)
        self.assertEqual(event['normal'],[0,0,1])
        self.assertEqual(city.operate(2,now=101.1)['self']['health'],100)

    def test_ballistic_surface_selects_nearest_wall_roof_or_ground(self):
        import city_ballistics as b
        boxes=[{'kind':'housing','x':20,'y':-10,'w':10,'h':20}]
        wall=b.surface((0,0,27),(1,0,0),boxes,100)
        self.assertEqual(wall,(20,'wall',(-1,0,0)))
        roof=b.surface((25,0,400),(0,0,-1),boxes,500)
        self.assertEqual(roof,(165,'wall',(0,0,1)))
        self.assertEqual(b.surface((0,0,27),(0,0,-1),[],100),(27,'ground',(0,0,1)))
        self.assertIsNone(b.surface((0,0,27),(0,0,1),[],100))
        self.assertIsNone(b.surface((0,30,27),(1,0,0),boxes,100))
        self.assertIsNone(b.surface((0,0,100),(1,0,0),[{**boxes[0],'kind':'repair'}],100))

    def test_vehicle_exit_prefers_the_driver_side(self):
        self.buy('compact');city.operate(1,self.request('drive',item='compact'),101);self.position(1,1000,2500)
        before=city.operate(1,now=102)['self'];left=city.operate(1,self.request('drive',item='',confirm_fine=True),103)['self']
        import math
        dx,dy=left['x']-before['x'],left['y']-before['y']
        self.assertAlmostEqual(dx,math.sin(before['angle'])*31);self.assertAlmostEqual(dy,-math.cos(before['angle'])*31)


if __name__=='__main__':unittest.main()



