"""SCM credits and voluntary TON donations; no wallet keys or automated payment claims."""
import re
from decimal import Decimal
from sqlalchemy import Table, Column, String, Text, BigInteger, Integer, Float, Boolean, UniqueConstraint, select, insert, update, func
from party_android_profiles import upsert

WALLET = 'UQDfPEJUhKiUbAcbsuy-PpHwZgDRbd-3CEhW6JOC8cCQX5DV'
HISTORY = ('SCM Party создан по инициативе Марии (@Scm_maria). Разработчик — @Ivan_Amen. '
           'Сначала развивался Telegram-бот для организации сборов, затем появились дневной и вечерний сборы, '
           'учёт участников, чеки и инструменты администрации. Позже началась разработка отдельного Android-приложения '
           'с профилями, уведомлениями, чатами и игровым оверлеем. Игровые и банковские модули не входят в SCM Party Android.')
TEAM = 'Заказчик|@Scm_maria|Мария\nРазработчик|@Ivan_Amen|Создатель SCM\nТестер|@SCMKsyuta|\nТестер|@fabunass|\nТестер|@imass92|'
ROLES = ('Заказчик','Разработчик','Тестер','Модератор','Помощник')

def install(md):
    Table('party_android_about', md, Column('key', String(32), primary_key=True), Column('value', Text, nullable=False))
    Table('party_android_donations', md, Column('id', Integer, primary_key=True, autoincrement=True),
          Column('uid', BigInteger, nullable=False), Column('nickname', String(100), nullable=False),
          Column('amount_nano', BigInteger, nullable=False), Column('tx', String(64), nullable=False),
          Column('comment', String(300), nullable=False), Column('status', String(12), nullable=False),
          Column('created', Float, nullable=False), Column('reviewed', Float),
          UniqueConstraint('uid','tx',name='uq_party_android_donation_claim'))

def parse_team(raw):
    from party_android_chat import ChatError
    if not isinstance(raw,str) or len(raw)>12000: raise ChatError('invalid_text')
    rows=[]
    for line in raw.splitlines():
        if not line.strip(): continue
        parts=[p.strip() for p in line.split('|')]
        if len(parts)!=3: raise ChatError('invalid_team')
        role, contact, name=parts
        if role not in ROLES or not re.fullmatch(r'@[A-Za-z0-9_]{5,32}|[1-9][0-9]{0,18}',contact) or len(name)>100:
            raise ChatError('invalid_team')
        if contact.isdigit() and int(contact)>=2**63: raise ChatError('invalid_team')
        rows.append(dict(role=role,contact=contact,name=name))
    if len(rows)>100: raise ChatError('invalid_team')
    return rows

def handle(conn, uid, role, nickname, now, action, data, production=False):
    from party_android_chat import ROOM, ChatError, string, number
    from party_android_activation import owner_id
    settings=ROOM.metadata.tables['party_android_about']
    donations=ROOM.metadata.tables['party_android_donations']
    owner=role=='superadmin' and uid==owner_id()
    if action=='about_get':
        values=dict(conn.execute(select(settings.c.key,settings.c.value)).all())
        raw=values.get('team',TEAM)
        team=parse_team(raw)
        if production:
            from config import config
            from models import Settings
            from sqlalchemy.orm import Session
            with Session(bind=conn) as session:
                dynamic=session.query(Settings.value).filter_by(key='dynamic_admin_ids').scalar() or ''
            for target in sorted({int(x.strip()) for x in dynamic.split(',') if x.strip().isdigit() and 0<int(x.strip())<2**63}-set(config.ADMIN_IDS)):
                if not any(r['contact']==str(target) for r in team):
                    team.append(dict(role='Модератор',contact=str(target),name='Модератор SCM'))
        columns=[donations.c.id,donations.c.uid,donations.c.nickname,donations.c.amount_nano,donations.c.comment,donations.c.created]
        approved=[dict(r) for r in conn.execute(select(*columns).where(donations.c.status=='approved').order_by(donations.c.id.desc()).limit(30)).mappings()]
        own=[dict(r) for r in conn.execute(select(donations.c.id,donations.c.amount_nano,donations.c.status).where(donations.c.uid==uid).order_by(donations.c.id.desc()).limit(20)).mappings()]
        pending=[dict(r) for r in conn.execute(select(donations).where(donations.c.status=='pending').order_by(donations.c.id).limit(50)).mappings()] if owner else []
        return dict(history=values.get('history',HISTORY),founded=values.get('founded',''),team=team,wallet=WALLET,donations=approved,own=own,pending=pending,can_edit=owner,team_raw=raw if owner else '')
    if action=='about_save':
        if not owner: raise ChatError('forbidden',403)
        if data.get('confirm') is not True: raise ChatError('confirmation_required')
        history=string(data.get('history'),4000)
        founded=data.get('founded','')
        if not isinstance(founded,str) or len(founded)>100: raise ChatError('invalid_text')
        raw=data.get('team')
        parse_team(raw)
        for k,v in [('history',history),('founded',founded.strip()),('team',raw)]:
            upsert(conn,settings,{'key':k},{'value':v})
        return {'saved':True}
    if action=='donation_submit':
        if data.get('consent') is not True: raise ChatError('confirmation_required')
        tx=string(data.get('tx'),64).lower()
        if not re.fullmatch(r'[0-9a-f]{64}',tx): raise ChatError('invalid_transaction')
        amount=data.get('amount')
        if not isinstance(amount,str) or not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,9})?',amount): raise ChatError('invalid_amount')
        nano=int(Decimal(amount)*1000000000)
        if not 0<nano<=10**16: raise ChatError('invalid_amount')
        comment=data.get('comment','')
        if not isinstance(comment,str) or len(comment)>300 or '\x00' in comment: raise ChatError('invalid_text')
        if conn.scalar(select(donations.c.id).where(donations.c.tx==tx,donations.c.status=='approved')): raise ChatError('already_claimed',409)
        prior=conn.execute(select(donations.c.id,donations.c.status).where(donations.c.uid==uid,donations.c.tx==tx)).first()
        if prior: return {'id':prior.id,'status':prior.status}
        if (conn.scalar(select(func.count()).select_from(donations).where(donations.c.uid==uid,donations.c.status=='pending')) or 0)>=5: raise ChatError('rate_limited',429)
        result=conn.execute(insert(donations).values(uid=uid,nickname=nickname[:100],amount_nano=nano,tx=tx,comment=comment.strip(),status='pending',created=now))
        return {'id':result.inserted_primary_key[0],'status':'pending'}
    if action=='donation_review':
        if not owner: raise ChatError('forbidden',403)
        if data.get('confirm') is not True or type(data.get('approve')) is not bool: raise ChatError('confirmation_required')
        row=conn.execute(select(donations).where(donations.c.id==number(data.get('id')))).mappings().first()
        if not row or row['status']!='pending': raise ChatError('not_found',404)
        if data['approve']:
            if data.get('verified') is not True: raise ChatError('confirmation_required')
            if conn.scalar(select(donations.c.id).where(donations.c.tx==row['tx'],donations.c.status=='approved')): raise ChatError('already_claimed',409)
        status='approved' if data['approve'] else 'rejected'
        conn.execute(update(donations).where(donations.c.id==row['id']).values(status=status,reviewed=now))
        return {'status':status}
    raise ChatError('invalid_action')
