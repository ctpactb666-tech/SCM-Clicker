"""Public donation projection; payment ledgers remain authoritative and private."""
from sqlalchemy import Table, Column, String, Boolean, select, insert, func

def install(md):
    Table('party_android_donation_visibility',md,
          Column('kind',String(8),primary_key=True),
          Column('payment',String(64),primary_key=True),
          Column('anonymous',Boolean,nullable=False),
          Column('nickname',String(100),nullable=False))

def table():
    from party_android_chat import ROOM
    return ROOM.metadata.tables['party_android_donation_visibility']

def root_ids():
    from config import config
    return set(config.ADMIN_IDS)

def remember(conn,kind,payment,uid,nickname,role,data):
    # Older Stars clients did not ask for publication consent. Fail closed.
    anonymous=(role=='superadmin' or uid in root_ids() or data.get('anonymous') is not False)
    conn.execute(insert(table()).values(kind=kind,payment=payment,anonymous=anonymous,
                                       nickname='' if anonymous else nickname[:100]))

def feed(conn,limit=100):
    from party_android_stars import table as stars_table
    from party_android_ton import table as ton_table
    visibility=table();roots=root_ids()
    st=stars_table();ton=ton_table()
    rows=[]
    for r in conn.execute(select(st.c.uid,st.c.amount,st.c.paid,visibility.c.anonymous,visibility.c.nickname)
        .select_from(st.outerjoin(visibility,(visibility.c.kind=='stars')&(visibility.c.payment==st.c.payload)))
        .where(st.c.status=='paid',st.c.paid.is_not(None)).order_by(st.c.paid.desc(),st.c.payload.desc()).limit(limit)).mappings():
        anonymous=r['uid'] in roots or r['anonymous'] is not False or not r['nickname']
        rows.append(dict(currency='XTR',amount=int(r['amount']),created=r['paid'],
                         nickname='' if anonymous else r['nickname'],anonymous=anonymous))
    for r in conn.execute(select(ton.c.uid,ton.c.nickname.label('legacy_name'),ton.c.received,ton.c.paid,ton.c.comment,visibility.c.anonymous,visibility.c.nickname)
        .select_from(ton.outerjoin(visibility,(visibility.c.kind=='ton')&(visibility.c.payment==ton.c.memo)))
        .where(ton.c.paid.is_not(None),ton.c.received>0).order_by(ton.c.paid.desc(),ton.c.memo.desc()).limit(limit)).mappings():
        # Legacy TON invoices explicitly required consent to public identity.
        name=r['legacy_name'] if r['anonymous'] is None else r['nickname']
        anonymous=r['uid'] in roots or r['anonymous'] is True or not name
        rows.append(dict(currency='TON',amount_nano=int(r['received']),created=r['paid'],
                         nickname='' if anonymous else name,anonymous=anonymous,
                         comment='' if anonymous else r['comment']))
    return sorted(rows,key=lambda r:r['created'],reverse=True)[:limit]

def totals(conn):
    from party_android_stars import table as stars_table
    from party_android_ton import table as ton_table
    st=stars_table();ton=ton_table()
    s=conn.execute(select(func.coalesce(func.sum(st.c.amount),0),func.count()).where(st.c.status=='paid',st.c.paid.is_not(None))).one()
    t=conn.execute(select(func.coalesce(func.sum(ton.c.received),0),func.count()).where(ton.c.paid.is_not(None),ton.c.received>0)).one()
    return dict(stars=int(s[0]),ton_nano=int(t[0]),count=int(s[1])+int(t[1]))
