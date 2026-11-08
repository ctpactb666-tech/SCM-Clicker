"""Isolated real SQLite/PostgreSQL bank integration: no production data."""
import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import TCPConnector
from sqlalchemy import select, func
from models import Base, engine, SessionLocal, Settings, NicknameRegistry, Participant, PlusPoint, BankTotals, BankLedger
from clicker_api import make_app, BOT_TOKEN, core_chat_id
import bank
import bank_finance as finance


def signed(uid):
    fields = {'auth_date': str(int(time.time())), 'user': json.dumps({'id': uid, 'first_name': 'Bank test'})}
    secret = hmac.new(b'WebAppData', BOT_TOKEN.encode(), hashlib.sha256).digest()
    fields['hash'] = hmac.new(secret, '\n'.join(k + '=' + fields[k] for k in sorted(fields)).encode(), hashlib.sha256).hexdigest()
    return {'X-Telegram-Init-Data': urlencode(fields)}


def money():
    with SessionLocal() as db:
        bank_total = db.execute(select(BankTotals.c.cents).where(BankTotals.c.id == 1)).scalar() or 0
        people = db.query(func.coalesce(func.sum(PlusPoint.amount), 0)).scalar()
        return bank_total + people * 100


async def main():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        db.add_all([Settings(key='welcome_chat_id', value='-1001234'), Settings(key='dynamic_admin_ids', value='2')])
        for uid in (1, 2, 3, 4, 5, 6):
            db.add(NicknameRegistry(user_id=uid, game_nickname='Банк ' + str(uid), game_tag='tag' + str(uid)))
            db.add(PlusPoint(chat_id=-1001234, giver_id=1, receiver_id=uid, amount=10000, reason='test_seed'))
        # Incomplete records, alternate valid registration, and a manually
        # entered external member must not create false bank customers.
        db.add_all([
            NicknameRegistry(user_id=7, game_nickname='Без тега', game_tag=''),
            NicknameRegistry(user_id=8, game_nickname='Старый профиль', game_tag=''),
            Participant(user_id=8, name='Имя SCM', game_nickname='Правильный ник', game_tag='real8', external_member=False),
            Participant(user_id=9, name='Внешний гость', game_nickname='Гость', game_tag='guest9', external_member=True),
            NicknameRegistry(user_id=10, game_nickname='Пробелы', game_tag='   '),
            NicknameRegistry(user_id=11, game_nickname='Заполнитель', game_tag='Не указан'),
            NicknameRegistry(user_id=12, game_nickname='Старый профиль', game_tag='-'),
            Participant(user_id=12, name='Имя SCM 12', game_nickname='Настоящий ник 12', game_tag='real12', external_member=False),
        ])
        for extra in range(13, 73):
            db.add(NicknameRegistry(user_id=extra, game_nickname='Клиент '+str(extra),
                                    game_tag='reg'+str(extra)))
            db.add(PlusPoint(chat_id=-1001234, giver_id=1, receiver_id=extra,
                             amount=100, reason='test_seed'))
        db.commit()
    application = make_app()
    # Independent HTTP connections match real Telegram Mini App clients.
    # One shared keepalive client across overlapping reviewer decisions can
    # strand a reused test socket after a concurrent 409 response.
    client = TestClient(TestServer(application), connector=TCPConnector(force_close=True))
    await client.start_server()
    async def read_response(response):
        status = response.status
        body = await response.json() if response.content_type == 'application/json' else {'error': await response.text()}
        return status, body
    async def get(uid, path='state'):
        return await read_response(await client.get('/api/bank/' + path, headers=signed(uid)))
    async def post(uid, path, data):
        return await read_response(await client.post('/api/bank/' + path, headers=signed(uid), json=data))
    async def admin(action, **extra):
        status, state = await get(1); assert status == 200, state
        return await post(1, 'admin', {'action': action, 'version': state['version'], 'request_key': 'admin_' + os.urandom(12).hex(), **extra})
    async def operation(uid, action, **extra):
        return await post(uid, 'finance', {'action': action, 'request_key': 'finance_' + os.urandom(12).hex(), **extra})
    try:
        page = await client.get('/bank')
        assert page.status == 200
        assert page.headers.get('X-SCM-Bank-UI') == bank.BANK_UI_REVISION
        assert 'no-store' in page.headers.get('Cache-Control', '')
        assert (await client.get('/api/bank/state')).status == 401
        # Reading a bank snapshot must work while this user's clicker write
        # stripe is occupied. Bank POSTs must remain serialised by that stripe.
        from clicker_api import _USER_LOCKS
        held = _USER_LOCKS[1 % len(_USER_LOCKS)]
        async with held:
            status, _ = await asyncio.wait_for(get(1, 'wallet'), timeout=6)
            assert status == 200, status
        assert (await get(3))[0] == 403
        employee = (await get(2))[1]
        assert employee['role'] == 'employee'
        assert not ({'budget', 'analytics', 'ledger', 'loan_total', 'staff', 'payroll_summary', 'public_enabled'} & set(employee))
        assert (await get(1))[1]['role'] == 'director'
        assert (await get(1))[1]['analytics']['deposits']['count'] == 0
        assert (await get(2, 'ledger'))[0] == 403
        director_cards=await get(1,'clients')
        assert director_cards[0]==200 and director_cards[1]['auto_registered']
        assert {p['id'] for p in director_cards[1]['people']} >= {1,2,3,4,5,6}
        assert next(p for p in director_cards[1]['people'] if p['id']==3)['balance']==10000
        assert next(p for p in director_cards[1]['people'] if p['id']==3)['tag']=='tag3'
        ids={p['id'] for p in director_cards[1]['people']}
        assert {8,12} <= ids and not ({7,9,10,11} & ids), ids
        valid_fallback=next(p for p in director_cards[1]['people'] if p['id']==8)
        assert valid_fallback['name']=='Правильный ник' and valid_fallback['tag']=='real8'
        placeholder_fallback=next(p for p in director_cards[1]['people'] if p['id']==12)
        assert placeholder_fallback['name']=='Настоящий ник 12' and placeholder_fallback['tag']=='real12'
        assert (await get(1,'clients?q=real8'))[1]['people'][0]['id']==8
        assert (await get(1,'clients?q=real12'))[1]['people'][0]['id']==12
        assert (await get(1))[1]['ui_revision'] == bank.BANK_UI_REVISION
        # A large directory must be paginated without a wallet/credit-score
        # SQL round-trip for every client on remote PostgreSQL.
        from sqlalchemy import event
        calls = []
        def count_statement(conn, cursor, statement, params, context, many):
            calls.append(statement)
        event.listen(engine, 'before_cursor_execute', count_statement)
        try:
            first_page = await get(1, 'clients')
        finally:
            event.remove(engine, 'before_cursor_execute', count_statement)
        assert first_page[0] == 200 and len(first_page[1]['people']) == 30, first_page
        assert len(calls) <= 45, len(calls)
        second_page = await get(1, 'clients?after='+str(first_page[1]['next']))
        assert second_page[0] == 200 and second_page[1]['people']
        assert {p['id'] for p in second_page[1]['people']}.isdisjoint(
            {p['id'] for p in first_page[1]['people']})
        staff_cards=await get(2,'clients')
        assert staff_cards[0]==200 and {p['id'] for p in staff_cards[1]['people']} >= {3,4,5,6}
        assert all('balance' not in p and 'credit_score' not in p for p in staff_cards[1]['people'])
        assert not ({1,2}&{p['id'] for p in staff_cards[1]['people']})
        assert (await get(1,'clients?q=tag3'))[1]['people'][0]['id']==3
        assert (await get(2,'clients?q=tag3'))[1]['people'][0]['id']==3
        assert (await get(3,'clients'))[0] == 403
        assert (await get(2, 'audit'))[0] == 403
        assert (await get(2, 'client?user_id=3'))[0] == 403
        assert (await get(2, 'client?user_id=1'))[0] == 403
        assert (await get(3, 'clients?q=Bank'))[0] == 403
        assert (await post(2, 'access', {'action':'request','user_id':1,'scope':'manage',
                        'reason':'Попытка доступа к главному счёту',
                        'request_key':'restricted_root_account_01'}))[0] == 403
        for unregistered in (7,9,10,11,999):
            # Neither a staff access request nor a director balance correction
            # may create a bank account for an unregistered Telegram ID.
            request=await post(2,'access', {'action':'request','user_id':unregistered,
                'scope':'manage','reason':'Проверка регистрации клиента банка',
                'request_key':f'unregistered_access_{unregistered:05}'})
            assert request[0]==400, request
            correction=await post(1,'access', {'action':'adjust','user_id':unregistered,
                'amount':100,'reason':'Проверка защиты от фиктивного счёта',
                'request_key':f'unregistered_credit_{unregistered:05}'})
            assert correction[0]==400, correction
        assert (await post(2, 'admin', {'action': 'visibility'}))[0] == 403
        assert (await admin('capital', amount=1000000))[0] == 200
        assert (await admin('capital', amount=100, direction='withdraw'))[0] == 200
        assert (await admin('capital', amount=100, direction='deposit'))[0] == 200
        assert (await admin('capital', amount=1000001, direction='withdraw'))[0] == 400
        baseline = money(); assert baseline == 100000000, baseline
        assert (await admin('hire', user_id=4))[0] == 200
        assert (await get(4))[1]['role'] == 'employee'
        from utils import is_admin
        with SessionLocal() as _inspect_db:
            assert is_admin(4), {'dynamic_staff_setting': _inspect_db.query(Settings.value).filter_by(key='dynamic_admin_ids').scalar(), 'bank_role': bank.role(_inspect_db, 4)}
        assert (await admin('dismiss', user_id=1))[0] == 400
        assert (await admin('salary', user_id=4, amount=25000))[0] == 200
        tax_setting=await admin('salary_tax', bps=1300)
        assert tax_setting[0]==200 and tax_setting[1]['details']['bps']==1300
        assert (await get(1))[1]['payroll_summary']['tax_bps']==1300
        assert (await get(4))[1]['payroll']['monthly_salary'] == 25000
        assert (await admin('manager', user_id=4, enabled=True))[0] == 200
        manager_state = (await get(4))[1]
        assert manager_state['role'] == 'manager'
        assert not ({'budget','analytics','ledger','loan_total','payroll_summary','staff'} & set(manager_state))
        assert (await get(4, 'ledger'))[0] == 403
        assert (await post(4, 'admin', {'action': 'capital', 'amount': 500, 'version': 'invalid', 'request_key': 'manager_capital_0000001'}))[0] == 403
        assert (await admin('visibility', enabled=True))[0] == 200
        customer = (await get(3))[1]
        assert customer['role'] == 'customer' and 'staff' not in customer and 'budget' not in customer
        assert customer['credit_rating']['score'] == 100
        assert customer['credit_rating']['initial_score'] == 100
        # Current SCM E Bank is E-only. Configuring the future exchange
        # MUST NOT deduct E or mint an unusable local SCM balance while the
        # separate SCM Bank and clearing service are disconnected.
        import bank_exchange as fx
        state_fx = customer['exchange']
        assert state_fx['rate_e'] == 10000 and not state_fx['enabled']
        assert state_fx['buy_fee_bps'] == 500 and state_fx['sell_fee_bps'] == 500
        assert not state_fx['trade_enabled'] and not state_fx['external_connected']
        assert state_fx['balance_scm'] == '0' and not state_fx['legacy_redeemable']
        base_quote = {'side':'buy','scm':'0.5','rate_version':state_fx['rate_version'],
                      'request_key':'scm_fx_closed_000001'}
        assert (await post(3,'exchange',base_quote))[0] == 403
        invalid_cfg={**fx.DEFAULT,'enabled':True,'buy_fee_bps':499}
        assert (await admin('exchange_config',config=invalid_cfg))[0] == 400
        assert (await post(4,'admin',{'action':'exchange_config','config':fx.DEFAULT,
            'version':manager_state['version'],'request_key':'scm_fx_not_director_01'}))[0] == 403
        enabled_fx={**fx.DEFAULT,'enabled':True}
        assert (await admin('exchange_config',config=enabled_fx))[0] == 200
        state_fx=(await get(3))[1]['exchange']
        assert not state_fx['enabled'] and state_fx['configured_enabled']
        req={**base_quote,'rate_version':state_fx['rate_version'],
             'request_key':'scm_fx_buy_must_fail_001'}
        failed=await post(3,'exchange',req)
        assert failed[0]==403 and ('подключ' in failed[1].get('error','').lower()),failed
        assert (await get(3))[1]['balance']==10000
        assert (await get(1))[1]['budget']['scm_reserve']==0
        assert money()==baseline
        # Legacy SCM issued by an older release is not deleted or silently
        # moved. Customers can redeem it against E even while new purchases
        # are blocked. Redemption is idempotent and the E ledger conserves.
        with SessionLocal() as db:
            db.add(fx.SCMBalance(user_id=3,micro=500_000))
            db.commit()
        legacy=(await get(3))[1]['exchange']
        assert legacy['legacy_redeemable'] and legacy['balance_scm']=='0.5'
        assert not legacy['external_connected']
        assert (await get(1))[1]['budget']['scm_reserve']==500000
        sell={'side':'sell','scm':'0.5','rate_version':legacy['rate_version'],
              'request_key':'legacy_scm_sell_00001'}
        status,receipt=await post(3,'exchange',sell)
        assert status==200 and receipt['e_total']==4750 and receipt['fee_e']==250,receipt
        assert (await get(3))[1]['balance']==14750
        assert (await get(3))[1]['exchange']['balance_scm']=='0'
        assert (await get(1))[1]['budget']['scm_reserve']==0
        assert money()==baseline
        replay=await post(3,'exchange',sell)
        assert replay[0]==200 and replay[1]['replayed'] and replay[1]['trade_id']==receipt['trade_id']
        assert (await post(3,'exchange',{**sell,'scm':'0.25'}))[0]==409
        assert money()==baseline

        changed={**enabled_fx,'rate_e':9000}
        assert (await admin('exchange_config',config=changed))[0]==200
        state_fx=(await get(3))[1]['exchange']
        assert [p['rate_e'] for p in state_fx['chart']][-2:]==[10000,9000]
        assert (await post(3,'exchange',{**sell,'rate_version':fx.version(enabled_fx),
            'request_key':'scm_fx_stale_quote_01'}))[0]==409
        # The exchange can be disabled and the bank hidden without
        # confiscating coins from the old internal implementation.
        with SessionLocal() as db:
            old=db.get(fx.SCMBalance,3)
            old.micro=500_000
            db.commit()
        disabled={**changed,'enabled':False}
        assert (await admin('exchange_config',config=disabled))[0]==200
        assert (await admin('visibility',enabled=False))[0]==200
        disabled_state=(await get(3))[1]
        assert disabled_state['exchange']['legacy_redeemable']
        assert not disabled_state['exchange']['enabled']
        assert (await post(3,'exchange',{**req,'request_key':'scm_fx_closed_buy_01',
            'rate_version':disabled_state['exchange']['rate_version']}))[0]==403
        status,receipt=await post(3,'exchange',{'side':'sell','scm':'0.5',
            'rate_version':disabled_state['exchange']['rate_version'],
            'request_key':'scm_fx_closed_sell_01'})
        assert status==200 and receipt['e_total']==4275,receipt
        assert (await get(3))[0]==403  # no coins or active loan/deposit remain
        assert (await get(1))[1]['budget']['scm_reserve']==0
        assert money()==baseline
        assert (await admin('exchange_config',config=enabled_fx))[0]==200
        assert (await admin('visibility',enabled=True))[0]==200
        final_fx=(await get(3))[1]['exchange']
        assert len(final_fx['chart'])>=4 and final_fx['balance_scm']=='0'
        assert not final_fx['enabled'] and len(final_fx['trades'])==2
        cfg = json.loads(json.dumps(finance.DEFAULT)); cfg.update(loans_enabled=True, deposits_enabled=True, loan_customer_bps=1000, loan_employee_bps=500, deposit_bps=100)
        cfg['deposit_products'][0]['bps'] = 100
        cfg['loan_months'] = 0  # Preserve the original short-term contracts in existing legacy regression tests.
        cfg['games']['slots']['win']['bps'] = 1000
        cfg['games']['slots']['jackpot']['bps'] = 1000
        cfg['games']['slots']['jackpot']['minimum'] = 9999999  # legacy threshold ignored
        cfg['games']['roulette']['win']['bps'] = 1000
        cfg['games']['poker']['win']['bps'] = 1000
        assert (await admin('finance_config', config=cfg))[0] == 200
        from bank_commission import rule, fee
        with SessionLocal() as _db:
            assert rule(_db, 'slots', 'jackpot', Settings)['minimum'] == 0
            assert fee(_db, 'slots', 'jackpot', 101, Settings) == 10
        assert (await get(1))[1]['terms']['games']['slots']['jackpot']['minimum'] == 0
        cfg['deposit_products'].append({'id': 'flexible', 'name': 'Вклад на неделю', 'enabled': True,
                                        'days': 7, 'bps': 250, 'minimum': 100, 'maximum': 5000})
        manager_state = (await get(4))[1]
        status, response = await post(4, 'admin', {'action': 'deposit_products', 'products': cfg['deposit_products'],
                                                  'version': manager_state['version'], 'request_key': 'manager_offers_00000001'})
        assert status == 200, response
        cfg = (await get(1))[1]['terms']
        # Separate policy endpoints must never overwrite another set of bank
        # terms, even when a director and a deposit manager edit concurrently.
        credit_keys = ('loans_enabled','loan_days','loan_months','loan_customer_bps',
                       'loan_employee_bps','loan_customer_max','loan_employee_max')
        original_deposits = json.loads(json.dumps(cfg['deposit_products']))
        original_games = json.loads(json.dumps(cfg['games']))
        credit_changes = {k: cfg[k] for k in credit_keys}
        credit_changes['loan_days'] = 21
        assert (await admin('finance_section', section='loans', changes=credit_changes))[0] == 200
        saved = (await get(1))[1]['terms']
        assert saved['loan_days'] == 21
        assert saved['deposit_products'] == original_deposits
        assert saved['games'] == original_games
        assert (await admin('finance_section', section='loans',
                            changes={'loan_days': 5}))[0] == 400
        assert (await post(4, 'admin', {
            'action':'finance_section', 'section':'loans',
            'changes': credit_changes, 'version': (await get(4))[1]['version'],
            'request_key':'manager_must_not_change_credit_01'}))[0] == 403
        assert (await admin('finance_section', section='deposits',
                            changes={'deposits_enabled':False}))[0] == 200
        assert (await get(1))[1]['terms']['deposit_products'] == original_deposits
        assert (await admin('finance_section', section='deposits',
                            changes={'deposits_enabled':True}))[0] == 200
        assert (await admin('finance_section', section='games',
                            changes={'games':original_games}))[0] == 200
        updated = (await get(1))[1]['terms']
        assert updated['loan_days'] == 21 and updated['deposit_products'] == original_deposits
        assert updated['games'] == original_games
        cfg = updated
        # Every credit application is private until an individual, time-limited
        # grant is accepted by a superadmin. Managers never see treasury values.
        assert (await get(2, 'client?user_id=3'))[0] == 403
        assert not (await get(2))[1]['applications']
        for worker in (2, 4):
            reply = await post(worker, 'access', {'action':'request','user_id':3,
                'scope':'manage','reason':'Проверка кредитной заявки №3',
                'request_key':f'staff_client_req_{worker:04d}'})
            assert reply[0] == 200, reply
            access_id=reply[1]['access_id']
            verdict=await post(1, 'access', {'action':'approve','access_id':access_id,
                'minutes':60, 'request_key':f'director_client_grant_{worker:04d}'})
            assert verdict[0] == 200, verdict
            profile=await get(worker,'client?user_id=3')
            assert profile[0] == 200 and profile[1]['can_adjust'], profile
        assert (await get(2, 'client?user_id=1'))[0] == 403
        assert (await get(2, 'clients?q=1'))[1]['people'] == []
        state = (await get(3))[1]
        loan_data = {'action': 'loan_apply', 'amount': 1000, 'terms_version': state['terms_version'], 'request_key': 'loan_apply_fixed_00001'}
        status, result = await post(3, 'finance', loan_data); assert status == 200, result
        cid = result['contract']['id']; assert result['contract']['interest'] == 100
        assert (await post(3, 'finance', loan_data))[1]['contract']['id'] == cid
        assert (await operation(3, 'loan_approve', contract_id=cid))[0] == 403
        assert (await operation(2, 'loan_approve', contract_id=cid))[0] == 403
        assert (await operation(1, 'loan_approve', contract_id=cid))[0] == 400
        review_by_staff = (await get(2))[1]['applications']
        assert any(x['id'] == cid and x['credit_rating']['score'] == 100 for x in review_by_staff)
        # Await both concurrent requests without cancelling them on timeout.
        # This allows stack inspection of live client *and server* coroutines.
        review_tasks = [
            asyncio.create_task(operation(2, 'loan_recommend_approve', contract_id=cid,
                explanation='Своевременные платежи и 100% рейтинг'), name='review_by_2'),
            asyncio.create_task(operation(4, 'loan_recommend_approve', contract_id=cid,
                explanation='Кредитоспособность подтверждена'), name='review_by_4')
        ]
        done, waiting = await asyncio.wait(review_tasks, timeout=15)
        if waiting:
            import faulthandler
            from clicker_api import _USER_LOCKS, _BANK_WRITE_LOCK
            print('BANK_LOCK_DIAGNOSTIC global=',_BANK_WRITE_LOCK.locked(),
                  'user2=',_USER_LOCKS[2 % len(_USER_LOCKS)].locked(),
                  'user4=',_USER_LOCKS[4 % len(_USER_LOCKS)].locked(),
                  'http_connector=',client.session.connector._conns,
                  'http_acquired=',len(client.session.connector._acquired),
                  file=sys.stderr,flush=True)
            for t in asyncio.all_tasks():
                print('BANK_TASK', t.get_name(), t.get_coro(), file=sys.stderr)
                t.print_stack(file=sys.stderr)
            faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            sys.stderr.flush()
            os._exit(92)
        replies = [task.result() for task in review_tasks]
        assert sorted(r[0] for r in replies) == [200, 409], replies
        # Recommendation changes no customer balance or loan status.
        # Historical internal SCM is redeemed twice (4750 + 4275 E);
        # no new SCM is minted before the external SCM Bank is connected.
        assert (await get(3))[1]['balance'] == 19025
        assert (await get(3))[1]['contracts'][0]['status'] == 'pending'
        boss_state=(await get(1))[1]
        recommendation=next(x['recommendation'] for x in boss_state['applications'] if x['id']==cid)
        assert recommendation['recommendation']=='approve'
        result=await operation(1, 'loan_approve', contract_id=cid)
        assert result[0] == 200 and result[1]['contract']['status']=='active', result
        assert (await operation(1, 'loan_approve', contract_id=cid))[0] == 409
        assert (await operation(3, 'loan_repay', contract_id=cid, amount=300))[0] == 200
        assert (await operation(3, 'loan_repay', contract_id=cid, amount=801))[0] == 400
        assert (await operation(3, 'loan_repay', contract_id=cid, amount=800))[1]['contract']['status'] == 'closed'
        assert (await get(3))[1]['credit_rating']['score'] == 100
        assert (await get(3))[1]['credit_rating']['completed_on_time'] == 1
        assert money() == baseline
        # A late loan reduces the score and its penalty survives repayment.
        from clicker_api import core_delta
        with SessionLocal() as db:
            overdue=finance.Contract(user_id=5,kind='loan',status='active',
                principal=100,interest=10,paid=0,terms=json.dumps({'bps':1000,'days':14}),
                due_at=datetime.utcnow()-timedelta(days=3))
            db.add(overdue)
            core_delta(None,5,100,giver=1,reason='bank_loan',bot_db=db)
            db.commit();overdue_id=overdue.id
        penalty_before=(await get(5))[1]['credit_rating']
        assert penalty_before['score']==95 and penalty_before['active_overdue']==1, penalty_before
        assert (await operation(5,'loan_repay',contract_id=overdue_id,amount=110))[0]==200
        penalty_after=(await get(5))[1]['credit_rating']
        assert penalty_after['score']==95 and penalty_after['late_repaid']==1 and penalty_after['active_overdue']==0,penalty_after
        finance.Base.metadata.create_all(engine, checkfirst=True)  # An upgrade cannot reset credit records.
        assert (await get(5))[1]['credit_rating']['score']==95
        # Directors may forgive an old late repayment with a written, auditable
        # decision. Staff cannot. Future overdue penalties still count.
        credit_update={'action':'credit_score','user_id':5,'score':100,
            'reason':'Разобраны обстоятельства позднего платежа',
            'request_key':'director_review_credit_0001'}
        assert (await post(2,'access',credit_update))[0] == 403
        fixed_rating=await post(1,'access',credit_update)
        assert fixed_rating[0]==200 and fixed_rating[1]['score']==100, fixed_rating
        assert (await post(1,'access',credit_update))[1].get('replayed')
        assert (await get(5))[1]['credit_rating']['score']==100
        assert (await get(5))[1]['credit_rating']['review']['reason']==credit_update['reason']
        with SessionLocal() as db:
            another=finance.Contract(user_id=5,kind='loan',status='active',
                principal=100,interest=10,paid=0,terms=json.dumps({'bps':1000,'days':14}),
                due_at=datetime.utcnow()-timedelta(days=3))
            db.add(another)
            core_delta(None,5,100,giver=1,reason='bank_loan',bot_db=db)
            db.commit();next_loan_id=another.id
        assert (await get(5))[1]['credit_rating']['score']==95
        assert (await operation(5,'loan_repay',contract_id=next_loan_id,amount=110))[0]==200
        assert (await get(5))[1]['credit_rating']['score']==95
        assert any(r['action']=='credit_review' and r['actor']['id']==1 for r in (await get(1,'audit'))[1]['entries'])
        assert money()==baseline
        state = (await get(2))[1]
        status, result = await operation(2, 'loan_apply', amount=1000, terms_version=state['terms_version']); assert status == 200, result
        assert result['contract']['interest'] == 50
        assert (await operation(2, 'loan_approve', contract_id=result['contract']['id']))[0] == 403
        state = (await get(3))[1]
        status, result = await operation(3, 'deposit_open', amount=5000, terms_version=state['terms_version']); assert status == 200, result
        deposit_id = result['contract']['id']; assert result['contract']['interest'] == 50
        status, second_result = await operation(3, 'deposit_open', amount=1000, product_id='flexible',
                                                terms_version=(await get(3))[1]['terms_version'])
        assert status == 200 and second_result['contract']['interest'] == 25, second_result
        flexible_id = second_result['contract']['id']
        assert second_result['contract']['terms']['days'] == 7
        assert (await operation(3, 'deposit_open', amount=99, product_id='flexible',
                                terms_version=(await get(3))[1]['terms_version']))[0] == 400
        assert (await operation(3, 'deposit_close', contract_id=flexible_id))[1]['contract']['paid'] == 1000
        cfg['deposit_bps'] = 200
        cfg['deposit_products'][0]['bps'] = 200
        assert (await admin('finance_config', config=cfg))[0] == 200
        assert (await get(3))[1]['contracts'][0]['interest'] == 50
        with SessionLocal() as db:
            db.get(finance.Contract, deposit_id).due_at = datetime.utcnow() - timedelta(seconds=1); db.commit()
        finance.settle_deposits(); finance.settle_deposits()
        assert (await get(3))[1]['contracts'][0]['status'] == 'closed'
        assert money() == baseline
        # Disabling public entry must never trap an existing deposit.
        state = (await get(3))[1]
        status, result = await operation(3, 'deposit_open', amount=1000, terms_version=state['terms_version']); assert status == 200, result
        second_deposit = result['contract']['id']
        assert (await admin('visibility', enabled=False))[0] == 200
        assert (await get(3))[0] == 200
        assert (await operation(3, 'deposit_close', contract_id=second_deposit))[1]['contract']['paid'] == 1000
        assert (await get(3))[0] == 403
        # Games: commissions are applied to deterministic monetary outcomes.
        import slots
        grid = [['🍋','🍒','🔔'], ['🔔','🔔','🔔'], ['🍋','🍒','🔔']]
        with patch.object(slots, 'draw_spin', return_value=grid):
            result = slots.play(1, {'request_key': 'bank_slot_fee_000001', 'stake': 100})
            assert result['gross_won'] == 1000 and result['bank_fee'] == 100 and result['won'] == 900, result
            replay = slots.play(1, {'request_key': 'bank_slot_fee_000001', 'stake': 100})
            assert replay['replayed'] and replay['bank_fee'] == 100
        assert money() == baseline
        import roulette
        prize = {'id': 'bank_test_money', 'title': '1000 Е', 'kind': 'e', 'amount': 1000}
        with patch.object(roulette, 'choose_spin_prize', return_value=prize):
            r = await client.post('/api/roulette/spin', headers=signed(1), json={'request_key': 'bank_roulette_fee_0001'})
            result = await r.json(); assert r.status == 200 and result['won_e'] == 900, result
        assert money() == baseline
        # Poker fee is on profit, not returned stakes or escrow.
        async def poker(uid, data):
            r = await client.post('/api/poker/action', headers=signed(uid), json=data); return r.status, await r.json()
        for uid, seat in ((1, 0), (2, 1)):
            status, result = await poker(uid, {'action': 'join', 'table_id': 1, 'seat': seat, 'amount': 1000, 'request_key': f'bank_poker_join_{uid:06}'})
            assert status == 200, result
        table = result['tables'][0]
        status, result = await poker(1, {'action': 'call', 'table_id': 1, 'hand_id': table['hand']['id'], 'version': table['version'], 'request_key': 'bank_poker_call_0001'})
        table = result['tables'][0]
        status, result = await poker(2, {'action': 'fold', 'table_id': 1, 'hand_id': table['hand']['id'], 'version': table['version'], 'request_key': 'bank_poker_fold_0001'})
        assert status == 200 and result['tables'][0]['last_result']['bank_fee'] == 5, result
        for uid in (1, 2):
            assert (await poker(uid, {'action': 'leave', 'table_id': 1, 'request_key': f'bank_poker_leave_{uid:05}'}))[0] == 200
        assert money() == baseline, (money(), baseline)
        from handlers import _pay_due_salaries, now_local
        paid = _pay_due_salaries(-1001234, now_local())
        assert paid == [(4, 25000)], paid
        assert _pay_due_salaries(-1001234, now_local()) == []
        assert money() == baseline
        from models import BankSalaryTaxRecord
        with SessionLocal() as db:
            receipt=db.query(BankSalaryTaxRecord).filter_by(user_id=4).one()
            assert (receipt.gross,receipt.tax,receipt.net,receipt.tax_bps)==(25000,3250,21750,1300), {'gross':receipt.gross,'tax':receipt.tax,'net':receipt.net,'bps':receipt.tax_bps,'setting':db.query(Settings.value).filter_by(key='scm_bank_salary_tax_bps').scalar()}
            withholding=db.query(PlusPoint).filter_by(receiver_id=4,reason='salary_tax').one()
            assert withholding.amount==-3250 and withholding.id==receipt.tax_plus_id
            assert db.query(PlusPoint).filter_by(receiver_id=4,reason='salary').count()==1
        payroll=(await get(4))[1]
        assert payroll['salary_payments'][0]['amount']==21750
        assert payroll['salary_payments'][0]['tax']==3250
        assert payroll['payroll']['estimated_net']==21750
        assert (await get(1))[1]['payroll_summary']['tax_withheld_this_month']==3250
        with SessionLocal() as db:
            db.add_all([
                PlusPoint(chat_id=-1001234,giver_id=1,receiver_id=3,
                          amount=17,reason='clicker_tap'),
                PlusPoint(chat_id=-1001234,giver_id=1,receiver_id=3,
                          amount=19,reason='clicker_auto_credit')])
            db.commit()
        assert money() == baseline
        # A public bank disabled by a director stays closed to a customer
        # without existing obligations, including the direct wallet route.
        assert (await get(3,'wallet'))[0]==403
        assert (await admin('visibility',enabled=True))[0]==200
        personal_wallet_status, personal_wallet_result=await get(3,'wallet')
        assert personal_wallet_status==200, personal_wallet_result
        assert all(x['source'] not in ('clicker_tap','clicker_auto_credit')
                   for x in personal_wallet_result['entries'])
        assert (await admin('visibility',enabled=False))[0]==200
        inspected=(await get(2,'client?user_id=3'))[1]['history']
        assert all(x['source'] not in ('clicker_tap','clicker_auto_credit')
                   for x in inspected)
        # A full 30-entry statement should use bounded SQL, not two extra
        # username/profile round-trips per row. This is especially important
        # for Bothost's remote PostgreSQL where N+1 caused multi-second waits.
        ledger_sql = []
        def ledger_statement_counter(conn, cursor, statement, params, context, many):
            ledger_sql.append(statement)
        event.listen(engine, 'before_cursor_execute', ledger_statement_counter)
        try:
            statement=await get(1,'ledger')
        finally:
            event.remove(engine, 'before_cursor_execute', ledger_statement_counter)
        assert statement[0] == 200 and statement[1]['entries']
        assert len(ledger_sql) <= 18, ('ledger SQL round-trips', len(ledger_sql))
        assert all(x['source'] not in ('clicker_tap','clicker_auto_credit')
                   for x in statement[1]['entries'])
        assert all(not x.get('user_id') or x['payer']['id']==x['user_id']
                   for x in statement[1]['entries'])
        personal=await get(1,'ledger?user_id=4')
        assert personal[0]==200 and personal[1]['entries'] and all(
          x['user_id']==4 for x in personal[1]['entries'])
        assert any(x['source']=='salary_tax' and x['cents']==325000
                   for x in personal[1]['entries'])
        assert (await get(1,'ledger?user_id=3'))[0]==200
        assert (await get(1,'ledger?source=clicker_auto_credit'))[0]==400
        assert (await get(2,'ledger?user_id=3'))[0]==403
        assert (await get(2,'ledger'))[0] == 403
        # Every staff balance correction changes the real wallet exactly once,
        # is auditable, and conserves total E across customer/bank ledgers.
        adjust = {'action':'adjust','user_id':3,'amount':30,
                  'reason':'Подтверждённая сверка тестового счёта',
                  'request_key':'staff_balance_fix_000003'}
        old_balance=(await get(2, 'client?user_id=3'))[1]['balance']
        fixed=await post(2,'access',adjust)
        assert fixed[0] == 200 and fixed[1]['balance_after'] == old_balance+30, fixed
        assert (await post(2,'access',adjust))[1].get('replayed')
        assert (await get(2, 'client?user_id=3'))[1]['balance'] == old_balance+30
        assert money() == baseline
        assert any(r['action']=='client_adjust' and r['actor']['id']==2 for r in (await get(1,'audit'))[1]['entries'])
        assert (await admin('dismiss', user_id=4))[0] == 200
        assert not is_admin(4)
        assert (await get(4))[0] == 403
        with SessionLocal() as db:
            before = db.execute(select(BankTotals.c.cents)).scalar()
            db.add(PlusPoint(chat_id=-1001234, giver_id=1, receiver_id=1, amount=-777, reason='clicker_upgrade')); db.flush(); db.rollback()
            assert db.execute(select(BankTotals.c.cents)).scalar() == before
            total = db.execute(select(func.sum(BankLedger.c.cents))).scalar()
            assert total == before, (total, before)
        # A monthly credit freezes the installment plan, draws from the same
        # SCM wallet, collects each due payment exactly once, and respects
        # insufficient E without producing a negative wallet.
        monthly_approved = datetime.utcnow()
        monthly_plan = finance.monthly_annuity(6000, 1200, 6)
        assert len(monthly_plan)==6
        assert sum(item['principal'] for item in monthly_plan)==6000
        assert sum(item['interest'] for item in monthly_plan)>0
        for i, installment in enumerate(monthly_plan, 1):
            installment['due_at'] = finance.advance_months(monthly_approved, i).isoformat()+'Z'
        with SessionLocal() as db:
            from clicker_api import core_delta
            contract = finance.Contract(user_id=6, kind='loan', status='active',
                principal=6000, interest=sum(p['interest'] for p in monthly_plan), paid=0,
                terms=bank.encode({'bps':1200,'days':30,'months':6,
                    'repayment_mode':'monthly_annuity','rate_type':'annual_fixed',
                    'schedule':monthly_plan,'automatic_debit':True}),
                due_at=finance.advance_months(monthly_approved, 6))
            db.add(contract)
            core_delta(None, 6, 6000, giver=1, reason='bank_loan', bot_db=db)
            db.commit(); monthly_id=contract.id
        assert money() == baseline
        first_due=finance.advance_months(monthly_approved,1)
        assert finance.settle_monthly_loans(now=first_due)==1
        with SessionLocal() as db:
            credit=db.get(finance.Contract,monthly_id)
            assert credit.paid==monthly_plan[0]['amount'], credit.paid
            assert finance.amount_due_now(credit,first_due)==0
            assert finance.serialize(credit)['next_payment_amount']==monthly_plan[1]['amount']
            assert db.query(finance.CreditDelinquency).filter_by(loan_id=monthly_id).count()==0
        assert finance.settle_monthly_loans(now=first_due)==0
        second_due=finance.advance_months(monthly_approved,2)
        with patch.object(finance,'wallet_balance',return_value=0):
            assert finance.settle_monthly_loans(now=second_due)==0
        with SessionLocal() as db:
            assert db.get(finance.Contract,monthly_id).paid==monthly_plan[0]['amount']
        assert finance.settle_monthly_loans(now=second_due)==1
        assert finance.settle_monthly_loans(now=second_due)==0
        with SessionLocal() as db:
            from bank import BankAudit
            auto_events=db.query(BankAudit).filter_by(target_id=6,action='loan_repay_auto').all()
            ours=[x for x in auto_events if 'monthly_loan_'+str(monthly_id).zfill(12) in x.request_key]
            assert len(ours)==2, [x.request_key for x in ours]
            assert len({x.request_key for x in ours})==2
            assert all('_paid_' in x.request_key for x in ours)
            credit=db.get(finance.Contract,monthly_id)
            assert credit.paid==monthly_plan[0]['amount']+monthly_plan[1]['amount']
            assert finance.serialize(credit)['next_payment_at'].startswith(
                finance.advance_months(monthly_approved,3).date().isoformat())
        assert money() == baseline
        print('BANK '+engine.dialect.name+': hidden access, live personnel, protected roots, common salary, role rates, one approval, fixed contracts, partial repayments, automatic maturity, monthly debits with idempotency, hidden-bank withdrawal, slot/roulette/poker fees, exact conservation and rollback passed')
    finally: await client.close()


asyncio.run(main())
