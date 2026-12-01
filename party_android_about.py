"""SCM credits and verified voluntary TON donations."""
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
        from party_android_ton import overview
        approved,own=overview(conn,uid,now)
        return dict(history=values.get('history',HISTORY),founded=values.get('founded',''),team=team,wallet=WALLET,donations=approved,own=own,pending=[],can_edit=owner,team_raw=raw if owner else '',automatic_ton=True)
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
    if action=='donation_invoice':
        from party_android_ton import create_invoice
        return create_invoice(conn,uid,nickname,now,data)
    if action=='donation_comment':
        from party_android_ton import add_comment
        return add_comment(conn,uid,data)
    if action in ('donation_submit','donation_review'):
        raise ChatError('blockchain_verification_required',409)
    raise ChatError('invalid_action')
