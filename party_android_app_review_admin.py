"""Superadmin-only review ledger; decisions do not enable access or attest APKs."""
from party_android_app_review import AppReviewError, AppReviewStore
from party_android_store import AuthStore


def install_routes(app):
    from aiohttp import web
    from db_offload import run_background_db
    from party_android_auth import TOKEN, enabled, validate

    service = AppReviewStore(AuthStore())

    def reply(data, status=200):
        return web.json_response(data, status=status, headers={'Cache-Control': 'no-store'})

    async def endpoint(request):
        if not enabled():
            return reply({'error': 'unavailable'}, 503)
        authorization = request.headers.get('Authorization', '')
        token = authorization[7:] if authorization.startswith('Bearer ') else ''
        if not TOKEN.fullmatch(token):
            return reply({'error': 'unauthorized'}, 401)
        uid, _, _ = await run_background_db(validate, token)
        if uid is None:
            return reply({'error': 'unauthorized'}, 401)
        try:
            action = request.match_info['action']
            if action == 'queue' and request.method == 'GET':
                rows = await run_background_db(service.pending, uid)
                return reply({'requests': rows, 'enforcement_ready': False})
            if action == 'decision' and request.method == 'POST':
                if request.content_length is None or request.content_length > 2048:
                    return reply({'error': 'invalid_request'}, 400)
                data = await request.json()
                if not isinstance(data, dict):
                    return reply({'error': 'invalid_request'}, 400)
                result = await run_background_db(service.decide, uid, data.get('request_id'),
                                                 data.get('decision'), data.get('reason'))
                return reply({**result, 'enforcement_ready': False})
            return reply({'error': 'not_found'}, 404)
        except AppReviewError as exc:
            code = str(exc)
            status = 403 if code in ('forbidden', 'self_decision') else 409 if code in ('request_inactive', 'account_unavailable') else 400
            return reply({'error': code}, status)
        except (ValueError, TypeError):
            return reply({'error': 'invalid_request'}, 400)

    app.router.add_route('*', '/api/party/android/security/app-review/{action:queue|decision}', endpoint)
