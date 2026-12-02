"""Voluntary SCM donations in Telegram Stars, separate from collection payments."""
import os
import re
import time
import secrets
from sqlalchemy import Table, Column, String, BigInteger, Integer, Float, select, insert, update

PREFIX='scmstars_'
MIN_STARS=10
MAX_STARS=100000
def install(md):
    Table('party_android_stars',md,
        Column('payload',String(64),primary_key=True),
        Column('uid',BigInteger,nullable=False,index=True),
        Column('amount',Integer,nullable=False),
        Column('status',String(16),nullable=False),
        Column('created',Float,nullable=False),
        Column('checkout',String(128)),
        Column('charge',String(255),unique=True),
        Column('paid',Float))

def table():
    from party_android_chat import ROOM
    return ROOM.metadata.tables['party_android_stars']

def username():
    value=os.environ.get('BOT_USERNAME','').lstrip('@')
    return value if re.fullmatch(r'[A-Za-z0-9_]{5,32}',value) else ''

def overview(conn,uid):
    t=table()
    rows=conn.execute(select(t.c.amount,t.c.status,t.c.created,t.c.paid).where(t.c.uid==uid).order_by(t.c.created.desc()).limit(30)).mappings()
    return [dict(row) for row in rows]

def create(conn,uid,now,data):
    from party_android_chat import ChatError
    amount=data.get('amount')
    name=username()
    if type(amount) is not int or not MIN_STARS<=amount<=MAX_STARS or data.get('confirm') is not True:
        raise ChatError('invalid_amount')
    if not name: raise ChatError('stars_unavailable',503)
    t=table()
    payload=PREFIX+secrets.token_hex(16)
    conn.execute(insert(t).values(payload=payload,uid=uid,amount=amount,status='pending',created=now))
    return {'url':'https://t.me/'+name+'?start='+payload,'amount':amount}

def invoice_details(conn,payload,uid,now):
    t=table()
    row=conn.execute(select(t).where(t.c.payload==payload,t.c.uid==uid)).mappings().first()
    if not row or row['status']!='pending' or now-row['created']>86400:return None
    return row['amount']

def checkout(conn,payload,uid,amount,currency,query_id,now):
    if currency!='XTR':return False
    t=table()
    criteria=(t.c.payload==payload,t.c.uid==uid,t.c.amount==amount,t.c.created>=now-86400)
    if conn.execute(update(t).where(*criteria,t.c.status=='pending').values(status='checkout',checkout=query_id)).rowcount==1:return True
    return bool(conn.scalar(select(t.c.payload).where(*criteria,t.c.status=='checkout',t.c.checkout==query_id)))

def paid(conn,payload,uid,amount,currency,charge,now):
    if currency!='XTR' or not charge:return False
    t=table()
    criteria=(t.c.payload==payload,t.c.uid==uid,t.c.amount==amount)
    if conn.scalar(select(t.c.payload).where(*criteria,t.c.status=='paid',t.c.charge==charge)):return True
    return conn.execute(update(t).where(*criteria,t.c.status=='checkout').values(status='paid',charge=charge,paid=now)).rowcount==1

def refunded(conn,payload,uid,amount,currency,charge):
    if currency!='XTR':return False
    t=table()
    return conn.execute(update(t).where(t.c.payload==payload,t.c.uid==uid,t.c.amount==amount,t.c.charge==charge,t.c.status=='paid').values(status='refunded')).rowcount==1

def transact(fn,*args):
    from models import engine
    with engine.begin() as conn:return fn(conn,*args)

def make_router():
    from aiogram import Router,F
    from aiogram.types import LabeledPrice
    from db_offload import run_background_db
    router=Router(name='scm_stars')
    @router.message(F.chat.type=='private',F.text.regexp(r'^/start(?:@[A-Za-z0-9_]+)? scmstars_[0-9a-f]{32}$'))
    async def open_invoice(message):
        payload=message.text.split()[-1]
        amount=await run_background_db(transact,invoice_details,payload,message.from_user.id,time.time())
        if amount is None:
            await message.answer('Счёт недоступен. Создайте новый в SCM Android.')
            return
        await message.answer_invoice(title='Поддержка SCM Party',description='Добровольное пожертвование на развитие SCM. Не пополняет игровой баланс.',payload=payload,currency='XTR',prices=[LabeledPrice(label='Поддержка проекта',amount=amount)],provider_token='')
    @router.pre_checkout_query(F.invoice_payload.startswith(PREFIX))
    async def confirm_payment(query):
        try:ok=await run_background_db(transact,checkout,query.invoice_payload,query.from_user.id,query.total_amount,query.currency,query.id,time.time())
        except Exception:ok=False
        if ok:await query.answer(ok=True)
        else:await query.answer(ok=False,error_message='Счёт недоступен или уже используется. Создайте новый в SCM Android.')
    @router.message(F.successful_payment.invoice_payload.startswith(PREFIX))
    async def record_payment(message):
        p=message.successful_payment
        ok=await run_background_db(transact,paid,p.invoice_payload,message.from_user.id,p.total_amount,p.currency,p.telegram_payment_charge_id,time.time())
        if ok:await message.answer('Спасибо за поддержку SCM Party! Пожертвование подтверждено.')
        else:await message.answer('Платёж получен Telegram, но не удалось связать его со счётом SCM. Обратитесь в поддержку.')
    @router.message(F.refunded_payment.invoice_payload.startswith(PREFIX))
    async def record_refund(message):
        p=message.refunded_payment
        await run_background_db(transact,refunded,p.invoice_payload,message.from_user.id,p.total_amount,p.currency,p.telegram_payment_charge_id)
    @router.message(F.chat.type=='private',F.text.regexp(r'^/paysupport(?:@[A-Za-z0-9_]+)?$'))
    async def payment_support(message):
        await message.answer('По вопросам платежей откройте SCM Android → Настройки → О приложении → Поддержка. Сохраните чек Telegram.')
    return router
