"""Independent native password login. Passwords never leave this service in clear text."""
import hashlib
import hmac
import re
import secrets
import threading
from sqlalchemy import select, update, insert, delete, func
from sqlalchemy.orm import Session
from party_android_store import PASSWORDS, SESSIONS, PENDING, SESSION_TTL, digest, frozen
from party_android_trusted_devices import CHALLENGES
from party_android_device_approval import APPROVALS
from party_android_recovery_proof import PROOFS
from party_android_recovery import RECOVERY, RecoveryStore, phase

ITERATIONS = 600_000
LOGIN = re.compile(r'scm-[0-9a-f]{24}\Z')
PERSONAL_LOGIN = re.compile(r'[a-z0-9_]{4,24}\Z')
HASH_SLOTS = threading.BoundedSemaphore(2)


class PasswordError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def _derive(password, salt):
    if not HASH_SLOTS.acquire(blocking=False):
        raise PasswordError('busy', 429)
    try:
        return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, ITERATIONS)
    finally:
        HASH_SLOTS.release()


def _password(value, *, new=False):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or (new and len(value) < 12):
        raise PasswordError('invalid_password')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise PasswordError('invalid_password')
    return value


def hash_password(password):
    salt = secrets.token_bytes(16)
    return salt.hex() + ':' + _derive(_password(password, new=True), salt).hex()


def verify_password(password, encoded):
    password = _password(password)
    try:
        salt, expected = (bytes.fromhex(x) for x in encoded.split(':'))
        if len(salt) != 16 or len(expected) != 32:
            return False
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(_derive(password, salt), expected)


class PasswordService:
    def __init__(self, store, state=None):
        self.store = store
        self.state = state or self._state

    @staticmethod
    def _state(conn, uid):
        from account_access import native_account_state
        with Session(bind=conn) as session:
            return native_account_state(session, uid)

    def _session(self, conn, token):
        row = conn.execute(select(SESSIONS).where(
            SESSIONS.c.token_hash == digest(token),
            SESSIONS.c.expires > self.store.clock())).mappings().first()
        if row is None:
            raise PasswordError('unauthorized', 401)
        reason, generation = self.state(conn, row['user_id'])
        if reason or frozen(conn, row['user_id']) or row['generation'] != generation:
            raise PasswordError('access_denied', 403)
        return row['user_id'], generation

    def status(self, token):
        with self.store.engine.connect() as conn:
            uid, generation = self._session(conn, token)
            row = conn.execute(select(PASSWORDS.c.login, PASSWORDS.c.generation)
                .where(PASSWORDS.c.user_id == uid)).mappings().first()
            return {'login': row['login'] if row else None,
                    'configured': bool(row and row['generation'] == generation), 'personal_login_ready': True}

    def configure(self, token, password, current=None, requested_login=None):
        if requested_login is not None:
            if not isinstance(requested_login, str):
                raise PasswordError('invalid_login')
            requested_login = requested_login.strip().lower()
            if not PERSONAL_LOGIN.fullmatch(requested_login):
                raise PasswordError('invalid_login')
        password = _password(password, new=True)
        with self.store.engine.connect() as conn:
            uid, generation = self._session(conn, token)
            row = conn.execute(select(PASSWORDS).where(PASSWORDS.c.user_id == uid)).mappings().first()
        if row and row['generation'] == generation:
            if row['locked_until'] > self.store.clock():
                raise PasswordError('try_later', 429)
            if not isinstance(current, str) or not current:
                raise PasswordError('current_password_required')
            if not verify_password(current, row['password_hash']):
                self._failure(row)
                raise PasswordError('invalid_credentials', 401)
        encoded = hash_password(password)
        with self.store._write() as conn:
            actual_uid, actual_generation = self._session(conn, token)
            if (actual_uid, actual_generation) != (uid, generation):
                raise PasswordError('access_denied', 403)
            latest = conn.execute(select(PASSWORDS).where(PASSWORDS.c.user_id == uid)).mappings().first()
            if (row is None) != (latest is None) or (row and (
                    row['password_hash'] != latest['password_hash'] or
                    row['generation'] != latest['generation'] or row['login'] != latest['login'])):
                raise PasswordError('credential_changed', 409)
            login = requested_login or (latest['login'] if latest else 'scm-' + secrets.token_hex(12))
            if conn.scalar(select(PASSWORDS.c.user_id).where(PASSWORDS.c.login == login, PASSWORDS.c.user_id != uid)) is not None:
                raise PasswordError('login_taken', 409)
            values = dict(password_hash=encoded, generation=generation, failures=0,
                          locked_until=0, changed_at=self.store.clock())
            if latest:
                conn.execute(update(PASSWORDS).where(PASSWORDS.c.user_id == uid).values(login=login, **values))
            else:
                conn.execute(insert(PASSWORDS).values(user_id=uid, login=login, **values))
            # Password rotation invalidates other devices and outstanding challenges.
            conn.execute(delete(SESSIONS).where(SESSIONS.c.user_id == uid,
                SESSIONS.c.token_hash != digest(token)))
            conn.execute(delete(PENDING).where(PENDING.c.user_id == uid))
            # A password rotation invalidates outstanding device enrollment,
            # signed approvals and Telegram recovery proof from the old secret.
            conn.execute(delete(CHALLENGES).where(CHALLENGES.c.user_id == uid))
            conn.execute(delete(APPROVALS).where(APPROVALS.c.user_id == uid))
            conn.execute(delete(PROOFS).where(PROOFS.c.source_uid == uid))
            recovery=conn.execute(select(RECOVERY).where(RECOVERY.c.source_uid == uid)).mappings().first()
            if recovery and phase(recovery,self.store.clock()) in ('waiting','ready'):
                conn.execute(update(RECOVERY).where(RECOVERY.c.source_uid == uid).values(state='cancelled'))
                # Preserve a durable record of who cancelled the request.
                RecoveryStore(self.store)._audit(conn,recovery,uid,'cancelled','password_rotated')
            return {'login': login, 'configured': True, 'personal_login_ready': True}

    def _failure(self, row):
        with self.store._write() as conn:
            latest = conn.execute(select(PASSWORDS).where(PASSWORDS.c.user_id == row['user_id'])).mappings().first()
            if frozen(conn, row['user_id']) or not latest or latest['password_hash'] != row['password_hash'] or latest['generation'] != row['generation']:
                return
            now = self.store.clock()
            if latest['locked_until'] > now:
                return
            failures = (0 if latest['locked_until'] else latest['failures']) + 1
            conn.execute(update(PASSWORDS).where(PASSWORDS.c.user_id == row['user_id'])
                .values(failures=failures, locked_until=now+300 if failures >= 5 else 0))

    def _login_verified(self, login, password, on_verified):
        """Verify password and live account state before a transactional continuation.
        Internal continuation may create a device challenge instead of a session.
        """
        password = _password(password)
        if not isinstance(login, str):
            raise PasswordError('invalid_credentials', 401)
        login = login.strip().lower()
        if not (LOGIN.fullmatch(login) or PERSONAL_LOGIN.fullmatch(login)):
            raise PasswordError('invalid_credentials', 401)
        with self.store.engine.connect() as conn:
            row = conn.execute(select(PASSWORDS).where(PASSWORDS.c.login == login)).mappings().first()
        if not row:
            # Same expensive primitive for unknown logins; bounded concurrency.
            _derive(password, bytes(16))
            raise PasswordError('invalid_credentials', 401)
        if row['locked_until'] > self.store.clock():
            raise PasswordError('try_later', 429)
        if not verify_password(password, row['password_hash']):
            self._failure(row)
            raise PasswordError('invalid_credentials', 401)
        with self.store._write() as conn:
            latest = conn.execute(select(PASSWORDS).where(PASSWORDS.c.user_id == row['user_id'])).mappings().first()
            if not latest or latest['password_hash'] != row['password_hash'] or latest['generation'] != row['generation'] or latest['login'] != login:
                raise PasswordError('invalid_credentials', 401)
            now = self.store.clock()
            if latest['locked_until'] > now:
                raise PasswordError('try_later', 429)
            uid = latest['user_id']
            reason, generation = self.state(conn, uid)
            if reason or frozen(conn, uid) or generation != latest['generation']:
                raise PasswordError('access_denied', 403)
            result = on_verified(conn, uid, generation, latest, now)
            conn.execute(update(PASSWORDS).where(PASSWORDS.c.user_id == uid).values(failures=0, locked_until=0))
            return result

    def _issue_legacy_session(self, conn, uid, generation, credential, now):
        self.store._prune(conn, now)
        if conn.scalar(select(func.count()).select_from(SESSIONS)) >= self.store.max_sessions:
            raise PasswordError('busy', 429)
        token = secrets.token_urlsafe(32)
        conn.execute(insert(SESSIONS).values(token_hash=digest(token), user_id=uid,
            generation=generation, expires=now+SESSION_TTL))
        return {'status':'approved','access_token':token,'token_type':'Bearer','expires_in':SESSION_TTL}

    def login(self, login, password):
        # Existing clients remain compatible until secure enrollment and recovery
        # are available. Do not enable a partial device-security rollout.
        return self._login_verified(login, password, self._issue_legacy_session)

    def begin_device_challenge(self, login, password, public_key, *, new_device):
        """Start a key proof only after password and live account validation.

        This internal step does not authorize enrollment or issue a session.
        A new device still needs independent approval or recovery before use.
        """
        if type(new_device) is not bool:
            raise PasswordError('invalid_device')
        from party_android_trusted_devices import TrustedDevices
        devices = TrustedDevices(self.store)
        purpose = 'enroll' if new_device else 'login'
        return self._login_verified(login, password,
            lambda conn, uid, generation, credential, now:
                devices.begin_in_transaction(conn, uid, generation, purpose, public_key))

