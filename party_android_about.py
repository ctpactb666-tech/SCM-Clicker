"""SCM credits and verified voluntary TON donations."""
import re
import os
from decimal import Decimal
from sqlalchemy import Table, Column, String, Text, BigInteger, Integer, Float, Boolean, UniqueConstraint, select, insert, update, func
from party_android_profiles import upsert

WALLET = 'UQDfPEJUhKiUbAcbsuy-PpHwZgDRbd-3CEhW6JOC8cCQX5DV'
LEGACY_HISTORY = ('SCM Party создан по инициативе Марии (@Scm_maria). Разработчик — @Ivan_Amen. '
           'Сначала развивался Telegram-бот для организации сборов, затем появились дневной и вечерний сборы, '
           'учёт участников, чеки и инструменты администрации. Позже началась разработка отдельного Android-приложения '
           'с профилями, уведомлениями, чатами и игровым оверлеем. Игровые и банковские модули не входят в SCM Party Android.')
FOUNDED = 'Август 2026'
WALLET_LINK = 'https://t.me/walt'
HISTORY = "В августе 2026 года началась история SCM Party — Sunday City Mafia. По инициативе Марии (@Scm_maria) и благодаря работе разработчика @Ivan_Amen появилась идея объединить участников сообщества, сделать организацию сборов удобнее, а общение — ближе.\n\nПервые шаги. Всё началось с Telegram-бота: записи на сборы, списков участников и управления заявками. Постепенно появились дневные и вечерние сборы, роли дилера, спонсора и гостя, билеты-пропуска, проверка чеков и инструменты администрации.\n\nНовый этап. SCM Party вырос в самостоятельное Android-приложение. Профили, уведомления, общий чат, отчёты и игровой оверлей объединяют важные возможности в одном месте. Мы совершенствуем интерфейс, исправляем ошибки и стремимся сделать каждое обновление удобнее предыдущего.\n\nЛюди — наша главная ценность. За каждым улучшением стоят идеи, предложения и помощь участников. Особая благодарность тестерам и всем, кто помогает находить ошибки, делится обратной связью и верит в развитие проекта.\n\nУверенно в будущее. Нас вдохновляет наше сообщество, желание создавать новое и делать привычные вещи лучше. Мы не останавливаемся на достигнутом: впереди новые возможности, более удобные инструменты и дальнейшее развитие SCM. Вместе мы строим пространство, в котором важен каждый участник.\n\nSCM Party — больше, чем приложение. Это команда, общие цели и движение вперёд. Спасибо, что вы с нами!"
TEAM = 'Заказчик|@Scm_maria|Мария\nРазработчик|@Ivan_Amen|Создатель SCM\nТестер|@SCMKsyuta|\nТестер|@fabunass|\nТестер|@imass92|'
ROLES = ('Заказчик','Разработчик','Тестер','Модератор','Помощник')

def install(md):
    from party_android_stars import install as install_stars
    install_stars(md)
    from party_android_donation_feed import install as install_feed
    install_feed(md)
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

def owner_id():
    # Keep existing deployments compatible without depending on APK release code.
    raw = os.getenv('SCM_ABOUT_OWNER_ID', os.getenv('SCM_RELEASE_OWNER_ID', '')).strip()
    return int(raw) if re.fullmatch(r'[1-9][0-9]{0,18}', raw) and int(raw) < 2**63 else None

def handle(conn, uid, role, nickname, now, action, data, production=False):
    from party_android_chat import ROOM, ChatError, string, number
    settings=ROOM.metadata.tables['party_android_about']
    donations=ROOM.metadata.tables['party_android_donations']
    owner=role=='superadmin' and uid==owner_id()
    if action=='about_get':
        values=dict(conn.execute(select(settings.c.key,settings.c.value)).all())
        team=[r for r in parse_team(values.get('team',TEAM)) if r['role']!='Модератор']
        raw='\n'.join('|'.join((r['role'],r['contact'],r['name'])) for r in team)
        history=values.get('history','')
        if not history.strip() or history==LEGACY_HISTORY: history=HISTORY
        from party_android_ton import overview
        approved,own=overview(conn,uid,now)
        from party_android_stars import overview as stars_overview,username as stars_username
        from party_android_donation_feed import feed, totals, root_ids
        # Older Android builds also receive a safe TON-only projection.
        roots=root_ids()
        # TON overview already redacts private rows; unified feed never exposes IDs.
        return dict(donation_feed=feed(conn),donation_totals=totals(conn),donation_feed_supported=True,donation_force_anonymous=role=='superadmin' or uid in roots,stars_available=bool(stars_username()),stars_own=stars_overview(conn,uid),history=history,founded=values.get('founded','').strip() or FOUNDED,team=team,wallet=WALLET,wallet_link=WALLET_LINK,donations=approved,own=own,pending=[],can_edit=owner,team_raw=raw if owner else '',automatic_ton=True)
    if action=='about_save':
        if not owner: raise ChatError('forbidden',403)
        if data.get('confirm') is not True: raise ChatError('confirmation_required')
        history=string(data.get('history'),4000)
        founded=data.get('founded','')
        if not isinstance(founded,str) or len(founded)>100: raise ChatError('invalid_text')
        raw=data.get('team')
        rows=[r for r in parse_team(raw) if r['role']!='Модератор']
        raw='\n'.join('|'.join((r['role'],r['contact'],r['name'])) for r in rows)
        for k,v in [('history',history),('founded',founded.strip()),('team',raw)]:
            upsert(conn,settings,{'key':k},{'value':v})
        return {'saved':True}
    if action=='stars_invoice':
        from party_android_stars import create
        result=create(conn,uid,now,data)
        from party_android_donation_feed import remember
        remember(conn,'stars',result['url'].split('start=',1)[1],uid,nickname,role,data)
        return result
    if action=='donation_invoice':
        from party_android_ton import create_invoice
        result=create_invoice(conn,uid,nickname,now,data)
        from party_android_donation_feed import remember
        remember(conn,'ton',result['memo'],uid,nickname,role,data)
        return result
    if action=='donation_comment':
        from party_android_ton import add_comment
        return add_comment(conn,uid,data)
    if action in ('donation_submit','donation_review'):
        raise ChatError('blockchain_verification_required',409)
    raise ChatError('invalid_action')
