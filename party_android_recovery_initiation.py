"""Recovery initiation without access to the old Telegram account.

The source password authorizes only a short-lived target Telegram proof.
A confirmed target private Telegram callback creates a 72-hour, audited
request; it never creates a session or transfers a profile by itself.
"""
from sqlalchemy import select
from party_android_store import AuthStore
from party_android_passwords import PasswordService,PasswordError
from party_android_recovery_proof import RecoveryProofs,PROOFS
from party_android_recovery import RecoveryStore,RecoveryError,RECOVERY

class RecoveryInitiation:
    def __init__(self,store=None,passwords=None,recovery=None):
        self.store=store or AuthStore()
        self.passwords=passwords or PasswordService(self.store)
        self.proofs=RecoveryProofs(self.store)
        self.recovery=recovery or RecoveryStore(self.store)

    def start(self,login,password):
        # Password verification, sanctions and proof insertion are atomic.
        return self.passwords._login_verified(login,password,
            lambda conn,uid,generation,credentials,now:
                self.proofs.begin_in_transaction(conn,uid,generation))

    def status(self,challenge,device_secret):
        # There is no session on the untrusted new phone yet. The separate
        # high-entropy polling secret must match the one-time proof.
        from party_android_store import digest
        import hmac
        from party_android_recovery_proof import SECRET
        if not isinstance(device_secret,str) or not SECRET.fullmatch(device_secret):
            raise RecoveryError('invalid_proof')
        with self.store.engine.connect() as conn:
            proof=self.proofs._get(conn,challenge)
            if not hmac.compare_digest(proof['proof_hash'],digest(device_secret)):
                raise RecoveryError('invalid_proof')
            return {'state':proof['state'],'expires_in':max(0,int(proof['expires_at']-self.store.clock())),
                    'target_confirmed':proof['state']=='confirmed'}

    def request_status(self, login, password):
        # Password-authenticated read of the caller's own request only. No
        # target identifiers, login token or proof secret are returned.
        def read(conn, uid, generation, credential, now):
            row=conn.execute(select(RECOVERY).where(
                RECOVERY.c.source_uid==uid)).mappings().first()
            if row is None:
                return {'state':'none'}
            if row['generation']!=generation:
                return {'state':'none'}
            return self.recovery._public(row, now)
        return self.passwords._login_verified(login,password,read)

    def submit_confirmed(self,challenge,device_secret):
        # The proof and creation of a recovery request commit or roll back
        # together. A valid target can never be substituted by user input.
        with self.store._write() as conn:
            proof=self.proofs._get(conn,challenge)
            uid,generation=proof['source_uid'],proof['generation']
            reason,current=self.passwords.state(conn,uid)
            if reason or current!=generation:
                raise RecoveryError('source_unavailable')
            target_uid=self.proofs.consume_in_transaction(
                conn,uid,generation,challenge,device_secret)
            result=self.recovery.begin_in_transaction(conn,uid,target_uid,generation)
            return result
