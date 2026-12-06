"""Superadministrator recovery queue. Never exposes passwords or device secrets."""
from party_android_recovery import RecoveryStore,RecoveryError
from party_android_store import AuthStore

def install_routes(app):
    from aiohttp import web
    from db_offload import run_background_db
    from party_android_auth import validate,TOKEN
    from party_android_recovery_api import requests_enabled
    service=RecoveryStore(AuthStore())

    def reply(data,status=200):
        return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})

    def actor(request):
        value=request.headers.get('Authorization','')
        token=value[7:] if value.startswith('Bearer ') else ''
        return token if TOKEN.fullmatch(token) else None

    async def endpoint(request):
        if not requests_enabled():
            return reply({'error':'unavailable'},503)
        token=actor(request)
        if not token:
            return reply({'error':'unauthorized'},401)
        uid,reason,_=await run_background_db(validate,token)
        if uid is None:
            return reply({'error':'unauthorized'},401)
        action=request.match_info['action']
        try:
            if action=='queue' and request.method=='GET':
                result={'requests':await run_background_db(service.admin_list,uid)}
            elif action=='decision' and request.method=='POST':
                if request.content_length is None or request.content_length>2048:
                    return reply({'error':'invalid_request'},400)
                data=await request.json()
                if not isinstance(data,dict):
                    return reply({'error':'invalid_request'},400)
                rid=data.get('request_id')
                if not isinstance(rid,str) or len(rid)!=32 or any(ch not in '0123456789abcdef' for ch in rid):
                    return reply({'error':'invalid_request'},400)
                result=await run_background_db(service.admin_decide,uid,rid,data.get('decision'),data.get('reason',''))
            else:
                return reply({'error':'not_found'},404)
        except RecoveryError as exc:
            code=str(exc)
            return reply({'error':code},403 if code in ('forbidden','self_decision') else 409 if code in ('request_inactive','already_ready') else 400)
        except (ValueError,TypeError):
            return reply({'error':'invalid_request'},400)
        return reply(result)

    app.router.add_route('*','/api/party/android/security/recovery/{action:queue|decision}',endpoint)
