"""Untrusted recovery endpoints: password then verified Telegram, never login."""
import os
import re
from party_android_recovery_initiation import RecoveryInitiation
from party_android_recovery import RecoveryError
from party_android_passwords import PasswordError

def requests_enabled():
    from party_android_auth import enabled
    return (enabled() and os.getenv('SCM_ANDROID_RECOVERY_REQUESTS_ENABLED','0') == '1'
            and bool(re.fullmatch(r'[A-Za-z0-9_]{5,32}', os.getenv('BOT_USERNAME',''))))

def install_routes(app):
    from aiohttp import web
    from db_offload import run_background_db
    from party_android_auth import enabled

    def reply(data,status=200):
        return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})

    async def capability(request):
        return reply({'requests_ready': requests_enabled(), 'transfer_ready': False})

    async def endpoint(request):
        if not requests_enabled():
            return reply({'error':'unavailable'},503)
        username=os.getenv('BOT_USERNAME','')
        if not re.fullmatch(r'[A-Za-z0-9_]{5,32}',username):
            return reply({'error':'unavailable'},503)
        if request.content_length is None or request.content_length>4096:
            return reply({'error':'invalid_request'},400)
        try:
            data=await request.json()
            if not isinstance(data,dict):
                raise ValueError()
        except (ValueError,TypeError):
            return reply({'error':'invalid_request'},400)
        action=request.match_info['action']
        service=RecoveryInitiation()
        try:
            if action=='begin':
                result=await run_background_db(service.start,data.get('login'),data.get('password'))
                result={'challenge':result['challenge'],'device_secret':result['device_secret'],
                        'verification_code':result['verification_code'],
                        'telegram_url':f'https://t.me/{username}?start=rc_{result["challenge"]}',
                        'expires_in':result['expires_in']}
            elif action=='status':
                result=await run_background_db(service.status,data.get('challenge'),data.get('device_secret'))
            elif action=='request_status':
                result=await run_background_db(service.request_status,data.get('login'),data.get('password'))
            elif action=='submit':
                result=await run_background_db(service.submit_confirmed,data.get('challenge'),data.get('device_secret'))
            else:
                return reply({'error':'not_found'},404)
        except PasswordError as exc:
            return reply({'error':exc.code},exc.status)
        except RecoveryError as exc:
            code=str(exc)
            return reply({'error':code if code in ('invalid_proof','proof_inactive','source_unavailable','target_registered',
                        'invalid_target','recovery_pending','target_reserved','invalid_game_tag','busy') else 'recovery_unavailable'},
                        401 if code in ('invalid_proof','proof_inactive') else 403 if code=='source_unavailable' else 409)
        return reply(result)

    app.router.add_get('/api/party/android/auth/recovery/capability',capability)
    app.router.add_post('/api/party/android/auth/recovery/{action:begin|status|submit|request_status}',endpoint)
