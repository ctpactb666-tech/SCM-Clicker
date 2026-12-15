"""Opt-in native Android sign-in; persistent credentials.
Telegram deep-link challenge and device polling secret are intentionally distinct.
"""
import os
import re
import time
from party_android_store import AuthStore


def enabled():
    return os.getenv('SCM_PARTY_ANDROID_ENABLED', '0') == '1'


store = AuthStore()
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}\Z')
CHALLENGE = re.compile(r'[A-Za-z0-9_-]{32}\Z')


def access(uid):
    from account_access import native_access_reason
    from database import Database
    # Unlike legacy bot staff bypass, native login requires a real registration.
    with Database() as db:
        return native_access_reason(db.db, uid)


def account_state(uid):
    from account_access import native_account_state
    from database import Database
    with Database() as db:
        return native_account_state(db.db, uid)


def claim(challenge, uid):
    reason, generation = account_state(uid)
    return (reason, None) if reason else ('', store.claim(challenge, uid, generation))


def approve(challenge, uid):
    reason, generation = account_state(uid)
    return (reason, False) if reason else ('', store.approve(challenge, uid, generation))


def validate(token):
    record = store.identity_with_access(token)
    if record is None:
        return None, 'unauthorized', 0
    uid, generation, expiry, reason, current = record
    if reason or generation != current:
        from account_access import MIGRATION_FROZEN
        # Do not mutate credential rows after a migration snapshot is frozen.
        if reason != MIGRATION_FROZEN:
            store.revoke(token)
        return None, reason or 'session_revoked', 0
    return uid, '', max(0, int(expiry - time.time()))


def validate_session_notice(token):
    """Only an existing, unexpired bearer may receive its own sanction notice."""
    import json
    from account_access import BLOCKED, MIGRATION_FROZEN
    from database import Database
    from models import Settings
    record = store.identity_with_access(token)
    if record is None:
        return None, 'unauthorized', 0, ''
    uid, generation, expiry, reason, current = record
    detail = ''
    if reason == BLOCKED:
        with Database() as db:
            raw = db.db.query(Settings.value).filter_by(
                key=f'manual_bot_block_reason:{uid}').scalar()
            try:
                value = json.loads(raw or '{}')
                if isinstance(value, dict) and isinstance(value.get('reason'), str):
                    detail = value['reason'][:500]
            except (ValueError, TypeError):
                pass
    if reason or generation != current:
        if reason != MIGRATION_FROZEN:
            store.revoke(token)
        return None, reason or 'session_revoked', 0, detail
    return uid, '', max(0, int(expiry - time.time())), ''


def home(uid):
    from database import Database
    from party_android_snapshot import read_home
    with Database() as db:
        # read_home performs the live access check itself, including bans.
        return read_home(db, uid)


def install_health_route(app):
    """Public capability probe. No credentials, account data or database changes."""
    from aiohttp import web

    async def health(request):
        active = enabled()
        bot_ready = bool(re.fullmatch(r'[A-Za-z0-9_]{5,32}', os.getenv('BOT_USERNAME', '')))
        from party_android_push import configured as push_configured
        return web.json_response({
            # Legacy capability is explicitly disabled; Android APKs now ship from GitHub Releases.
            'release_ready': False,
            'push_configured': bool(active and push_configured()),
            'service': 'scm-party-android', 'api_version': 1,
            'enabled': active, 'auth_ready': active and bot_ready, 'password_auth_ready': active and os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')!='1' and os.getenv('SCM_DEVICE_SECURITY_REQUIRED','0')!='1', 'personal_login_ready': active and os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')!='1' and os.getenv('SCM_DEVICE_SECURITY_REQUIRED','0')!='1',
            'device_security_ready': active and bool(re.fullmatch(r'[0-9a-f]{64}',os.getenv('SCM_DEVICE_CODE_SECRET',''))),
            'device_security_required': active and os.getenv('SCM_DEVICE_SECURITY_REQUIRED','0')=='1',
            'trusted_device_login_ready': active and os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')=='1',
        }, status=200 if active and bot_ready else 503,
            headers={'Cache-Control': 'no-store'})

    app.router.add_get('/api/party/android/health', health)


def install_routes(app):
    from aiohttp import web
    from db_offload import run_background_db

    def reply(data, status=200):
        return web.json_response(data, status=status, headers={'Cache-Control':'no-store'})

    def bearer(request):
        value = request.headers.get('Authorization', '')
        token = value[7:] if value.startswith('Bearer ') else ''
        return token if TOKEN.fullmatch(token) else None

    async def begin(request):
        username = os.getenv('BOT_USERNAME', '')
        if not enabled() or not re.fullmatch(r'[A-Za-z0-9_]{5,32}', username):
            return reply({'error':'unavailable'}, 503)
        try:
            challenge, proof, code = await run_background_db(store.begin)
        except OverflowError:
            return reply({'error':'busy'}, 429)
        return reply({'challenge':challenge, 'device_secret':proof, 'verification_code':code,
                      'telegram_url':f'https://t.me/{username}?start=pa_{challenge}',
                      'expires_in':300, 'poll_seconds':3})

    async def exchange(request):
        if not enabled():
            return reply({'error':'unavailable'}, 503)
        if request.content_length is None or request.content_length > 2048:
            return reply({'error':'invalid_request'}, 400)
        try:
            data = await request.json()
            challenge, proof = data['challenge'], data['device_secret']
            if not isinstance(challenge,str) or not CHALLENGE.fullmatch(challenge) or not isinstance(proof,str) or not TOKEN.fullmatch(proof):
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            return reply({'error':'invalid_request'}, 400)
        try:
            state, token, uid = await run_background_db(store.exchange, challenge, proof)
        except OverflowError:
            return reply({'error':'busy'}, 429)
        if state == 'invalid':
            return reply({'error':'invalid_or_expired'}, 401)
        if state == 'pending':
            return reply({'status':'pending'}, 202)
        try:
            valid_uid, reason, expiry = await run_background_db(validate, token)
        except Exception:
            await run_background_db(store.revoke, token)
            raise
        if valid_uid is None:
            return reply({'error':'access_denied','message':reason}, 403)
        if os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')=='1':
            from party_android_device_flow import DeviceFlow
            from party_android_device_approval import DeviceApprovalError
            from party_android_device_keys import DeviceKeyError
            try:
                result=await run_background_db(DeviceFlow(store).limit_telegram_session,token,data.get('public_key'))
            except (DeviceApprovalError,DeviceKeyError,ValueError) as exc:
                import logging
                reason = str(exc)
                if reason not in {'not_configured','invalid_encoding','invalid_key','invalid_curve','busy'}:
                    reason = 'other'
                logging.getLogger(__name__).warning('Android Telegram device pairing rejected: %s', reason)
                await run_background_db(store.revoke,token)
                return reply({'error':'device_confirmation_unavailable'},409)
            return reply(result)
        return reply({'status':'approved','access_token':token,'token_type':'Bearer','expires_in':expiry})

    async def read(request):
        if not enabled():
            return reply({'error':'unavailable'}, 503)
        token = bearer(request)
        uid, reason, _ = await run_background_db(validate, token) if token else (None, 'unauthorized', 0)
        if uid is None:
            return reply({'error':'unauthorized' if reason == 'unauthorized' else 'access_denied', 'message':reason}, 401 if reason == 'unauthorized' else 403)
        try:
            result = await run_background_db(home, uid)
        except PermissionError as exc:
            await run_background_db(store.revoke, token)
            return reply({'error':'access_denied','message':str(exc)}, 403)
        return reply(result)

    async def session(request):
        if not enabled():
            return reply({'error':'unavailable'}, 503)
        token = bearer(request)
        uid, reason, expiry, detail = await run_background_db(validate_session_notice, token) if token else (None, 'unauthorized', 0, '')
        if uid is None:
            return reply({'error':'unauthorized' if reason == 'unauthorized' else 'access_denied', 'message':reason, **({'block_reason':detail} if detail else {})}, 401 if reason == 'unauthorized' else 403)
        return reply({'status':'active','expires_in':expiry})

    async def logout(request):
        token = bearer(request)
        if token:
            await run_background_db(store.revoke, token)
        return reply({'ok':True})

    from party_android_passwords import PasswordService, PasswordError

    async def password_route(request):
        if not enabled():
            return reply({'error':'unavailable'}, 503)
        action = request.match_info['action']
        token = bearer(request)
        if action != 'login' and not token:
            return reply({'error':'unauthorized'}, 401)
        if action in ('configure','login') and os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')=='1':
            return reply({'error':'device_confirmation_required'},409)
        service = PasswordService(store)
        try:
            if action == 'status' and request.method == 'GET':
                result = await run_background_db(service.status, token)
            elif action in ('configure','login') and request.method == 'POST':
                if action=='login' and os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')=='1':
                    return reply({'error':'device_confirmation_required'},409)
                if request.content_length is None or request.content_length > 4096:
                    return reply({'error':'invalid_request'}, 400)
                try:
                    data = await request.json()
                    if not isinstance(data, dict):
                        raise ValueError()
                except (ValueError, TypeError):
                    return reply({'error':'invalid_request'}, 400)
                if action == 'configure':
                    result = await run_background_db(service.configure, token, data.get('password'), data.get('current_password'), data.get('login'))
                else:
                    if os.getenv('SCM_DEVICE_SECURITY_REQUIRED','0')=='1':
                        return reply({'error':'device_confirmation_required'},409)
                    result = await run_background_db(service.login, data.get('login'), data.get('password'))
            else:
                return reply({'error':'not_found'}, 404)
        except PasswordError as exc:
            return reply({'error':exc.code}, exc.status)
        return reply(result)

    async def device_route(request):
        """Password + known key only. Untrusted keys never receive a session."""
        if not enabled():
            return reply({'error':'unavailable'},503)
        if request.content_length is None or request.content_length > 4096:
            return reply({'error':'invalid_request'},400)
        try:
            data=await request.json()
            if not isinstance(data,dict):
                raise ValueError()
        except (ValueError,TypeError):
            return reply({'error':'invalid_request'},400)
        from party_android_device_login import DeviceLogin
        from party_android_device_keys import DeviceKeyError
        action=request.match_info['action']
        try:
            service=DeviceLogin(store)
            if action=='trusted_start':
                if os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')!='1':
                    return reply({'error':'unavailable'},503)
                result=await run_background_db(service.start_trusted_without_password,data.get('uid'),data.get('public_key'))
            elif action=='start':
                if os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')=='1':
                    return reply({'error':'device_confirmation_required'},409)
                result=await run_background_db(service.start,data.get('login'),data.get('password'),data.get('public_key'))
            elif action=='complete':
                result=await run_background_db(service.complete_trusted,data.get('request_id'),data.get('public_key'),data.get('signature'))
            else:
                return reply({'error':'not_found'},404)
        except PasswordError as exc:
            return reply({'error':exc.code},exc.status)
        except DeviceKeyError as exc:
            code=str(exc)
            return reply({'error':code if code in ('untrusted_device','challenge_inactive','invalid_signature','device_mismatch','busy','invalid_key','invalid_curve','invalid_encoding') else 'invalid_device'},429 if code=='busy' else 403 if code in ('untrusted_device','device_mismatch') else 401 if code in ('challenge_inactive','invalid_signature') else 400)
        return reply(result)

    app.router.add_post('/api/party/android/auth/device/{action:start|trusted_start|complete}',device_route)
    async def device_enrollment_route(request):
        if not enabled():
            return reply({'error':'unavailable'},503)
        token=bearer(request)
        if not token:
            return reply({'error':'unauthorized'},401)
        action=request.match_info['action']
        # Bootstrap from a legacy authenticated session only during migration.
        # Once strict key enforcement is active this route must not confer trust.
        if (action in ('start','complete') and os.getenv('SCM_DEVICE_SECURITY_REQUIRED','0')=='1'
                and os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')!='1'):
            return reply({'error':'enrollment_requires_approval'},403)
        if request.method=='GET' and action=='list':
            data={}
        elif request.method=='POST' and action in ('start','complete','revoke'):
            if request.content_length is None or request.content_length>4096:
                return reply({'error':'invalid_request'},400)
            try:
                data=await request.json()
                if not isinstance(data,dict):
                    raise ValueError()
            except (ValueError,TypeError):
                return reply({'error':'invalid_request'},400)
        else:
            return reply({'error':'not_found'},404)
        from party_android_device_login import DeviceLogin
        from party_android_device_keys import DeviceKeyError
        service=DeviceLogin(store)
        try:
            if action=='start':
                result=await run_background_db(service.enroll_start,token,data.get('public_key'))
            elif action=='complete':
                result=await run_background_db(service.enroll_complete,token,data.get('request_id'),
                    data.get('public_key'),data.get('signature'),data.get('label'))
            elif action=='revoke':
                result=await run_background_db(service.revoke_device,token,data.get('fingerprint'))
            else:
                result=await run_background_db(service.list_devices,token)
        except PasswordError as exc:
            return reply({'error':exc.code},exc.status)
        except DeviceKeyError:
            return reply({'error':'device_proof_invalid'},400)
        return reply(result)

    app.router.add_route('*','/api/party/android/auth/device/enroll/{action:start|complete|list|revoke}',device_enrollment_route)

    async def device_security_route(request):
        if not enabled():
            return reply({'error':'unavailable'},503)
        token=bearer(request)
        action=request.match_info['action']
        if action in ('pending','approval_challenge','issue','deny') and not token:
            return reply({'error':'unauthorized'},401)
        if request.method=='GET' and action=='pending':
            data={}
        elif request.method=='POST' and action!='pending':
            if request.content_length is None or request.content_length>4096:
                return reply({'error':'invalid_request'},400)
            try:
                data=await request.json()
                if not isinstance(data,dict):
                    raise ValueError()
            except (TypeError,ValueError):
                return reply({'error':'invalid_request'},400)
        else:
            return reply({'error':'not_found'},404)
        from party_android_device_flow import DeviceFlow
        from party_android_device_approval import DeviceApprovalError
        from party_android_device_keys import DeviceKeyError
        try:
            flow=DeviceFlow(store)
            if action=='pair_start':
                if os.getenv('SCM_TRUSTED_DEVICE_LOGIN_ENABLED','0')!='1':
                    return reply({'error':'unavailable'},503)
                result=await run_background_db(flow.begin_telegram_pair,data.get('pair_token'),data.get('public_key'))
            elif action=='request':
                result=await run_background_db(flow.request_new,
                    data.get('request_id'),data.get('public_key'),data.get('signature'),data.get('label'))
            elif action=='pending':
                result=await run_background_db(flow.pending,token)
            elif action=='approval_challenge':
                result=await run_background_db(flow.approval_challenge,token,data.get('public_key'))
            elif action=='issue':
                result=await run_background_db(flow.issue_code,token,
                    data.get('request_id'),data.get('approval_challenge_id'),
                    data.get('public_key'),data.get('signature'))
            elif action=='deny':
                result=await run_background_db(flow.deny_request,token,
                    data.get('request_id'),data.get('approval_challenge_id'),
                    data.get('public_key'),data.get('signature'))
            elif action=='code_challenge':
                result=await run_background_db(flow.new_code_challenge,
                    data.get('request_id'),data.get('public_key'))
            elif action=='finish':
                result=await run_background_db(flow.finish_new,
                    data.get('request_id'),data.get('code'),data.get('proof_id'),
                    data.get('public_key'),data.get('signature'),data.get('label'))
            else:
                return reply({'error':'not_found'},404)
        except PasswordError as exc:
            return reply({'error':exc.code},exc.status)
        except DeviceApprovalError as exc:
            code=str(exc)
            return reply({'error':code if code in ('no_trusted_device','request_inactive','invalid_code','attempts_exhausted','not_configured','invalid_issuer','busy') else 'invalid_request'},
                503 if code=='not_configured' else 403 if code in ('no_trusted_device','attempts_exhausted') else 401 if code in ('request_inactive','invalid_code') else 400)
        except DeviceKeyError:
            return reply({'error':'invalid_device_proof'},401)
        return reply(result)

    app.router.add_route('*','/api/party/android/auth/security/{action:pair_start|request|pending|approval_challenge|issue|deny|code_challenge|finish}',device_security_route)


    app.router.add_route('*','/api/party/android/auth/password/{action:status|configure|login}',password_route)
    app.router.add_post('/api/party/android/auth/begin', begin)
    app.router.add_post('/api/party/android/auth/exchange', exchange)
    app.router.add_get('/api/party/android/home', read)
    app.router.add_get('/api/party/android/auth/session', session)
    app.router.add_post('/api/party/android/auth/logout', logout)

    from party_android_radio import install_routes as install_radio_routes
    install_radio_routes(app)

    from party_android_chat import install_routes as install_chat_routes
    install_chat_routes(app)

    from party_android_collections import install_routes as install_collection_routes
    install_collection_routes(app)
    from party_android_receipts import install_routes as install_receipt_routes
    install_receipt_routes(app)
    from party_android_payment import install_routes as install_payment_routes
    install_payment_routes(app)

    from party_android_recovery_api import install_routes as install_recovery_routes
    install_recovery_routes(app)

    from party_android_recovery_admin import install_routes as install_recovery_admin_routes
    install_recovery_admin_routes(app)

    from party_android_app_review_admin import install_routes as install_app_review_admin_routes
    install_app_review_admin_routes(app)

    from party_android_reports import install_routes as install_report_routes
    install_report_routes(app)
    from party_android_artwork import install_routes as install_artwork_routes
    install_artwork_routes(app)
    from party_announcement_media import install_routes as install_announcement_media_routes
    install_announcement_media_routes(app)
