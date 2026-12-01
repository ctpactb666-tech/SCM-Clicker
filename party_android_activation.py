"""One owner, one activation, persistent grant; no signing private key here."""
import hashlib
import hmac
import os
import re
from sqlalchemy import select, insert


def owner_id():
    raw = os.getenv('SCM_RELEASE_OWNER_ID', '').strip()
    return int(raw) if re.fullmatch(r'[1-9][0-9]{0,18}', raw) and int(raw) < 2**63 else None


def configured_hash():
    raw = os.getenv('SCM_RELEASE_ACTIVATION_SHA256', '').strip().lower()
    return raw if re.fullmatch(r'[0-9a-f]{64}', raw) else None


def table():
    from party_android_chat import ROOM
    return ROOM.metadata.tables['party_android_release_activation']


def authorized_owner(uid, role):
    from party_android_chat import ChatError
    if role != 'superadmin' or uid != owner_id():
        raise ChatError('forbidden', 403)


def activated_uid(conn):
    t = table()
    return conn.scalar(select(t.c.uid).where(t.c.id == 1))


def require_activated(conn, uid, role):
    from party_android_chat import ChatError
    authorized_owner(uid, role)
    if activated_uid(conn) != uid:
        raise ChatError('release_activation_required', 403)


def handle_activation(conn, uid, role, now, action, data):
    # Caller holds the existing cross-process chat write lock for the whole transaction.
    from party_android_chat import ChatError
    authorized_owner(uid, role)
    existing = activated_uid(conn)
    if action == 'release_activation_status':
        return {'activated': existing == uid, 'configured': existing is None and bool(configured_hash())}
    if existing is not None:
        raise ChatError('activation_already_used', 409)
    expected = configured_hash()
    if expected is None:
        raise ChatError('activation_not_configured', 503)
    code = data.get('code')
    if not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', code):
        raise ChatError('invalid_activation_code', 403)
    if not hmac.compare_digest(hashlib.sha256(code.encode('ascii')).hexdigest(), expected):
        raise ChatError('invalid_activation_code', 403)
    conn.execute(insert(table()).values(id=1, uid=uid, activated=now))
    return {'activated': True, 'configured': False}
