"""Internal manual-review ledger. It cannot issue sessions or grant access.

Only a caller that has authenticated the account, proved possession of the
installation key and independently determined that attestation is unavailable
may create a request. Failed signatures never qualify for fallback.
"""
import re
import secrets
from sqlalchemy import BigInteger, Column, Float, String, Table, func, insert, select, update
from party_android_store import PENDING

TTL=24*3600
MAX_PENDING=1000
REQUESTS=Table('party_android_app_review_requests',PENDING.metadata,
    Column('request_id',String(32),primary_key=True),
    Column('user_id',BigInteger,nullable=False,index=True),
    Column('generation',String(64),nullable=False),
    Column('key_fingerprint',String(64),nullable=False),
    Column('device_label',String(100),nullable=False),
    Column('status',String(16),nullable=False),
    Column('created_at',Float,nullable=False),
    Column('expires_at',Float,nullable=False,index=True),
    Column('reviewed_at',Float,nullable=True),
    Column('reviewer_id',BigInteger,nullable=True),
    Column('review_reason',String(500),nullable=False))

class AppReviewError(ValueError):
    pass

class AppReviewStore:
    def __init__(self,store,is_superadmin=None,account_state=None):
        self.store=store
        if is_superadmin is None:
            from utils import is_super_admin
            is_superadmin=is_super_admin
        self.is_superadmin=is_superadmin
        self.account_state=account_state or self._account_state

    @staticmethod
    def _account_state(conn,uid):
        from sqlalchemy.orm import Session
        from account_access import native_account_state
        with Session(bind=conn) as session:
            return native_account_state(session,uid)

    def _check_actor(self,conn,actor):
        if type(actor) is not int or actor<=0 or not self.is_superadmin(actor):
            raise AppReviewError('forbidden')
        reason,_=self.account_state(conn,actor)
        if reason: raise AppReviewError('forbidden')

    def open_verified(self,uid,generation,fingerprint,label,*,attestation_result):
        if type(uid) is not int or not 0<uid<2**63: raise AppReviewError('invalid_identity')
        if not isinstance(generation,str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,64}',generation): raise AppReviewError('invalid_generation')
        if not isinstance(fingerprint,str) or not re.fullmatch(r'[0-9a-f]{64}',fingerprint): raise AppReviewError('invalid_device')
        if not isinstance(label,str) or not 1<=len(label.strip())<=100 or any(ord(c)<32 for c in label): raise AppReviewError('invalid_label')
        if attestation_result!='unsupported': raise AppReviewError('fallback_not_allowed')
        with self.store._write() as conn:
            reason,current=self.account_state(conn,uid)
            if reason or current!=generation: raise AppReviewError('account_unavailable')
            now=self.store.clock()
            existing=conn.execute(select(REQUESTS).where(REQUESTS.c.user_id==uid,
                REQUESTS.c.generation==generation,REQUESTS.c.key_fingerprint==fingerprint,
                REQUESTS.c.status=='waiting',REQUESTS.c.expires_at>now)).mappings().first()
            if existing: return {'request_id':existing['request_id'],'status':'waiting','expires_at':existing['expires_at']}
            count=conn.scalar(select(func.count()).select_from(REQUESTS).where(REQUESTS.c.status=='waiting',REQUESTS.c.expires_at>now))
            if count>=MAX_PENDING: raise AppReviewError('busy')
            request_id=secrets.token_hex(16)
            conn.execute(insert(REQUESTS).values(request_id=request_id,user_id=uid,generation=generation,
                key_fingerprint=fingerprint,device_label=label.strip(),status='waiting',created_at=now,
                expires_at=now+TTL,review_reason=''))
            return {'request_id':request_id,'status':'waiting','expires_at':now+TTL}

    def pending(self,actor):
        with self.store._write() as conn:
            self._check_actor(conn,actor)
            rows=conn.execute(select(REQUESTS).where(REQUESTS.c.status=='waiting',
                REQUESTS.c.expires_at>self.store.clock()).order_by(REQUESTS.c.created_at).limit(100)).mappings().all()
            return [dict(request_id=r['request_id'],user_id=r['user_id'],device_label=r['device_label'],
                key_fingerprint=r['key_fingerprint'],created_at=r['created_at'],expires_at=r['expires_at']) for r in rows]

    def decide(self,actor,request_id,decision,reason):
        return self._decide(actor,request_id,decision,reason,allow_self=False)

    def decide_from_authenticated_telegram(self,actor,request_id,decision,reason):
        """Only a trusted Telegram update handler may supply its verified sender.

        This must never be exposed as an Android/API-controlled flag. It lets
        a sole superadmin review their own device from the independent bot.
        The decision still grants no login or trusted-device status.
        """
        return self._decide(actor,request_id,decision,reason,allow_self=True)

    def _decide(self,actor,request_id,decision,reason,*,allow_self):
        if not isinstance(request_id,str) or not re.fullmatch(r'[0-9a-f]{32}',request_id): raise AppReviewError('invalid_request')
        if decision not in ('approve','reject') or not isinstance(reason,str) or not 1<=len(reason.strip())<=500: raise AppReviewError('invalid_decision')
        with self.store._write() as conn:
            self._check_actor(conn,actor)
            now=self.store.clock()
            row=conn.execute(select(REQUESTS).where(REQUESTS.c.request_id==request_id,
                REQUESTS.c.status=='waiting',REQUESTS.c.expires_at>now)).mappings().first()
            if not row: raise AppReviewError('request_inactive')
            if row['user_id']==actor and not allow_self: raise AppReviewError('self_decision')
            unavailable,generation=self.account_state(conn,row['user_id'])
            if unavailable or generation!=row['generation']: raise AppReviewError('account_unavailable')
            status='approved' if decision=='approve' else 'rejected'
            changed=conn.execute(update(REQUESTS).where(REQUESTS.c.request_id==request_id,
                REQUESTS.c.status=='waiting',REQUESTS.c.expires_at>now).values(
                    status=status,reviewed_at=now,reviewer_id=actor,review_reason=reason.strip())).rowcount
            if changed!=1: raise AppReviewError('request_inactive')
            return {'request_id':request_id,'status':status,'access_granted':False}
