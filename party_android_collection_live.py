"""Committed collection changes: lightweight, authenticated UI invalidation.

No proof contents, personal identifiers or database state are transmitted.
The existing authorized HTTP endpoints remain authoritative. A periodic client
refresh covers external writers, other processes and missed signals.
"""
import asyncio
import threading
from sqlalchemy import event
from sqlalchemy.orm import Session

_TABLES=frozenset(('participants','collection_slots','collection_entries',
                   'collection_topups','receipt_application_decisions','receipt_approvals'))
_FLAG='scm_collection_live_dirty'
_subscribers=set()
_lock=threading.Lock()

def _interesting(obj):
    table=getattr(obj,'__tablename__','')
    if table in _TABLES: return True
    if table=='settings':
        key=str(getattr(obj,'key','') or '')
        return key=='party_time' or key.startswith(('collection_','guest_admission','max_','min_','payment_','party_date','price_per_ticket','scm2_'))
    return False

def _before_flush(session, context, instances):
    if any(_interesting(obj) for obj in session.new) or any(_interesting(obj) for obj in session.deleted) or any(_interesting(obj) and session.is_modified(obj,include_collections=False) for obj in session.dirty):
        session.info[_FLAG]=True

def _bulk(execute_state):
    if not (execute_state.is_insert or execute_state.is_update or execute_state.is_delete): return
    table=getattr(execute_state.statement,'table',None)
    if getattr(table,'name',None) in _TABLES:
        execute_state.session.info[_FLAG]=True

def _after_commit(session):
    if session.in_nested_transaction(): return
    if not session.info.pop(_FLAG,False): return
    with _lock: listeners=tuple(_subscribers)
    for loop,signal in listeners:
        try: loop.call_soon_threadsafe(signal.set)
        except RuntimeError: pass

def _after_rollback(session):
    # A nested rollback can cause a harmless extra refresh; never signal an
    # outer rollback. No actual payment decisions are inferred from signals.
    if not session.in_nested_transaction(): session.info.pop(_FLAG,None)

def install_hooks():
    for name,handler in (('before_flush',_before_flush),('do_orm_execute',_bulk),('after_commit',_after_commit),('after_rollback',_after_rollback)):
        if not event.contains(Session,name,handler): event.listen(Session,name,handler)

async def prepare_live_socket(request, ws):
    """The client/proxy can disconnect while a DB authorization is in flight."""
    transport = request.transport
    if transport is None or transport.is_closing():
        return False
    try:
        await ws.prepare(request)
        return True
    except (ConnectionError, OSError):
        return False
    except AssertionError:
        transport = request.transport
        if transport is None or transport.is_closing():
            return False
        raise


async def close_live_socket(ws):
    if ws.prepared and not ws.closed:
        try:
            await ws.close()
        except (ConnectionError, OSError):
            pass


def install_routes(app,service):
    from aiohttp import web,WSMsgType
    from party_android_auth import enabled,TOKEN
    from party_android_chat import ChatError
    from db_offload import run_background_db
    from party_android_store import digest
    install_hooks()
    active=set()
    async def socket(request):
        if not enabled(): raise web.HTTPServiceUnavailable()
        auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        if not TOKEN.fullmatch(token): raise web.HTTPUnauthorized()
        ws=web.WebSocketResponse(heartbeat=25,max_msg_size=256,compress=False)
        if not ws.can_prepare(request).ok: raise web.HTTPBadRequest(text='WebSocket upgrade required')
        key=digest(token)
        if key in active or len(active)>=128: raise web.HTTPTooManyRequests()
        active.add(key)
        signal=asyncio.Event()
        item=(asyncio.get_running_loop(),signal)
        try:
            try: await run_background_db(service.call,token,'chat_live_revision',{})
            except ChatError as e: return web.json_response({'error':e.code},status=e.status)
            with _lock: _subscribers.add(item)
            if not await prepare_live_socket(request,ws): return web.Response(status=499)
            await ws.send_json({'type':'refresh'})
            loop=asyncio.get_running_loop(); auth_due=loop.time()+30
            while not ws.closed:
                read=asyncio.create_task(ws.receive())
                changed=asyncio.create_task(signal.wait())
                try:
                    done,_=await asyncio.wait((read,changed),timeout=max(0,auth_due-loop.time()),return_when=asyncio.FIRST_COMPLETED)
                    if read in done:
                        msg=read.result()
                        if msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.ERROR): break
                        await ws.close(code=1008,message=b'read only'); break
                    if changed in done:
                        signal.clear()
                        await asyncio.sleep(.35)
                        signal.clear()
                        await ws.send_json({'type':'refresh'})
                finally:
                    for task in (read,changed):
                        if not task.done(): task.cancel()
                    await asyncio.gather(read,changed,return_exceptions=True)
                if loop.time()>=auth_due:
                    try: await run_background_db(service.call,token,'chat_live_revision',{})
                    except ChatError:
                        await ws.close(code=1008,message=b'access ended'); break
                    auth_due=loop.time()+30
            return ws
        except (ConnectionError, OSError):
            return ws if ws.prepared else web.Response(status=499)
        finally:
            with _lock: _subscribers.discard(item)
            active.discard(key)
            await close_live_socket(ws)
    app.router.add_get('/api/party/android/collections-live',socket)
