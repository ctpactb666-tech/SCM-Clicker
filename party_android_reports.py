"""Read-only Android reporting backed by the shared SCM records."""
from datetime import date, datetime, timedelta
import re
from sqlalchemy import select, func
from party_android_chat import ChatError, current_actor, number


def _rating_avatar_versions(session, ids):
    from party_android_chat import PROFILE
    versions = {}
    for i in range(0, len(ids), 400):
        rows = session.execute(select(PROFILE.c.uid, PROFILE.c.avatar_version).where(PROFILE.c.uid.in_(ids[i:i+400])))
        versions.update({uid: version for uid, version in rows if version})
    return versions


def _rating_avatar(session, version):
    from party_android_chat import PROFILE
    from models import UserRatingStats
    if not isinstance(version, str) or not re.fullmatch(r'[0-9a-f]{32}', version):
        raise ChatError('invalid_avatar', 400)
    total = (func.coalesce(UserRatingStats.times_donat, 0) + func.coalesce(UserRatingStats.times_ruby, 0) + func.coalesce(UserRatingStats.times_guest, 0))
    avatar = session.execute(select(PROFILE.c.avatar).join(UserRatingStats, PROFILE.c.uid == UserRatingStats.user_id)
        .where(PROFILE.c.avatar_version == version, PROFILE.c.avatar.is_not(None), total > 0).limit(1)).scalar_one_or_none()
    if not avatar:
        raise ChatError('not_found', 404)
    return {'avatar':avatar, 'avatar_version':version, 'mime':'image/jpeg'}


def _rating_window(entries, identities, offset, limit, query):
    """Keep bot ranking order and absolute rank even after filtering."""
    needle=query.casefold()
    matches=[]
    for rank, entry in enumerate(entries, 1):
        nickname, tag=identities.get(entry.user_id, ('', ''))
        name=entry.name or ''
        if needle and not any(needle in value.casefold() for value in (name, nickname or '', tag or '')):
            continue
        matches.append((rank, entry, nickname or '', tag or ''))
    return matches[offset:offset+limit], len(matches)


class Reports:
    def __init__(self, engine, actor=current_actor):
        self.engine, self.actor = engine, actor

    def call(self, token, action, data):
        from database import Database
        if not isinstance(data, dict):
            raise ChatError('invalid_request')
        with self.engine.connect() as c:
            uid, role, _ = self.actor(c, token)
        if action == 'rating_avatar':
            with Database() as db:
                return _rating_avatar(db.db, data.get('avatar_version'))
        if action in ('rating', 'rating_page'):
            category = data.get('category', 'all')
            if category not in ('all', 'donat', 'ruby', 'guest'):
                raise ChatError('invalid_category')
            limit = number(data.get('limit', 20), 1, 50)
            def row(p):
                return dict(name=p.name or '', total=(p.times_donat or 0)+(p.times_ruby or 0)+(p.times_guest or 0), donat=p.times_donat or 0,
                            ruby=p.times_ruby or 0, guest=p.times_guest or 0,
                            tickets=p.tickets_total or 0, diamonds=p.ruby_total or 0)
            offset = number(data.get('offset', 0), 0, 1000000) if action == 'rating_page' else 0
            query = data.get('query', '') if action == 'rating_page' else ''
            if not isinstance(query, str) or len(query) > 50:
                raise ChatError('invalid_query')
            query = query.strip()
            with Database() as db:
                requested_limit = 1000000 if action == 'rating_page' else limit
                entries = db.get_badge_leaderboard(requested_limit) if category == 'all' else db.get_badge_leaderboard_by_role(category, requested_limit)
                rank = db.get_user_badge_rank(uid) if category == 'all' else db.get_user_badge_rank_by_role(category, uid)
                own = db.get_user_badge_stats(uid)
                if action == 'rating_page':
                    from models import Participant
                    identities = {}
                    identity_entries = entries if query else entries[offset:offset+limit]
                    ids = [entry.user_id for entry in identity_entries]
                    # Keep IN lists below SQLite's parameter limit as well as PostgreSQL's.
                    for i in range(0, len(ids), 400):
                        matches = db.db.query(Participant.user_id, Participant.game_nickname, Participant.game_tag).filter(Participant.user_id.in_(ids[i:i+400])).all()
                        identities.update({user_id: (nickname or '', tag or '') for user_id, nickname, tag in matches})
                    if query:
                        window, total = _rating_window(entries, identities, offset, limit, query)
                    else:
                        total = len(entries)
                        window = [(offset+i, entry, *(identities.get(entry.user_id, ('', ''))))
                                  for i, entry in enumerate(identity_entries, 1)]
                    avatars = _rating_avatar_versions(db.db, [entry.user_id for _, entry, _, _ in window])
                    output_rows = [dict(row(entry), rank=place, nickname=nickname, tag=tag, avatar_version=avatars.get(entry.user_id, '')) for place, entry, nickname, tag in window]
                else:
                    output_rows = [dict(row(entry),rank=i) for i,entry in enumerate(entries,1)]
                reset_date=''
                try:
                    start=db.get_setting('rating_period_start','')
                    if start:
                        reset_date=(datetime.fromisoformat(start)+timedelta(days=180)).strftime('%d.%m.%Y')
                except (ValueError,TypeError):
                    pass
                result = {'category':category,'scope':'current_rating_period','season':datetime.now().year,
                          'reset_date':reset_date,'rows':output_rows,
                          'mine':dict(row(own),rank=rank) if own else None}
                if action == 'rating_page':
                    result.update(offset=offset, total=total, has_more=offset+len(output_rows)<total)
                return result
        if action == 'final_export':
            if role not in ('admin','superadmin'): raise ChatError('forbidden',403)
            from party_android_final_export import export
            with Database() as db: return export(db,data.get('slot'),data.get('round'),data.get('format'))
        if action in ('round_snapshots','round_snapshot_pdf','round_archive_pdf'):
            if role != 'superadmin': raise ChatError('forbidden',403)
            from party_android_round_reports import call
            with Database() as db: return call(db.db,action,data)
        if role != 'superadmin':
            raise ChatError('forbidden',403)
        if action == 'combined_backup':
            if data.get('confirm') is not True: raise ChatError('invalid_request',400)
            import os, tempfile
            from pathlib import Path
            from combined_backup import create_combined_backup
            with tempfile.TemporaryDirectory(prefix='scm_android_export_') as tmp:
                name=f"SCM_Bot_Clicker_{datetime.now():%Y%m%d_%H%M%S}.zip"
                path=Path(tmp)/name
                create_combined_backup(self.engine,os.getenv('CLICKER_DATABASE_URL','sqlite:///data/clicker.db'),path)
                if path.stat().st_size>48_000_000: raise ChatError('report_too_large',413)
                return path.read_bytes(),'application/zip',name
        if action in ('guest_usage','guest_history'):
            from guest_usage import collect_usage
            days = number(data.get('days',14),7,30)
            if days not in (7,14,30): raise ChatError('invalid_period')
            offset=number(data.get('offset',0),0,12)
            slot=number(data.get('slot',0),0,2)
            method=number(data.get('method',0),0,2)
            page=number(data.get('page',0),0,100000)
            with Database() as db:
                result=collect_usage(db,days,offset,slot,method)
            rows=result['rows']
            if action=='guest_usage':
                query=data.get('query','')
                if not isinstance(query,str) or len(query)>80: raise ChatError('invalid_query')
                query=query.strip().casefold().lstrip('@')
                rows=[r for r in rows if query in r['search']]
                output=[{k:v for k,v in r.items() if k not in ('history','search')} for r in rows[page*50:(page+1)*50]]
                totals={k:sum(r[k] for r in rows) for k in ('e','pass','returned')}
            else:
                target=number(data.get('uid'))
                found=next((r for r in rows if r['uid']==target),None)
                rows=found['history'] if found else []
                output=[dict(r,at=r['at'].isoformat()+'Z') for r in rows[page*50:(page+1)*50]]
                totals=None
            from config import config
            return {'start':result['start'].isoformat()+'Z','end':result['end'].isoformat()+'Z','timezone':config.BOT_TIMEZONE,'rows':output,'total':len(rows),'totals':totals,'next_page':page+1 if len(rows)>(page+1)*50 else None}
        if action == 'bank_list':
            from game_contributions import Collection, SessionLocal, director
            if not director(uid): raise ChatError('forbidden',403)
            before=number(data.get('before',2**31),1,2**31)
            with SessionLocal() as db:
                rows=db.query(Collection).filter(Collection.id<before).order_by(Collection.id.desc()).limit(51).all()
                return {'rows':[{'id':p.id,'name':p.name,'created_at':p.created_at,'status':p.status} for p in rows[:50]],'next_before':rows[49].id if len(rows)>50 else None}
        if action in ('bank_collection','bank_period'):
            from game_contributions import collection_reports, director
            if not director(uid): raise ChatError('forbidden',403)
            try:
                if action=='bank_collection':
                    cid=number(data.get('collection_id'),1,2**31-1)
                    return collection_reports(uid,{},cid), 'application/pdf', f'SCM-collection-{cid}.pdf'
                start,end=(date.fromisoformat(data[k]) for k in ('from','to'))
                if not 0<=(end-start).days<=1096: raise ValueError('invalid period')
                return collection_reports(uid,{'from':start.isoformat(),'to':end.isoformat()}), 'application/zip','SCM-bank-report.zip'
            except PermissionError as exc: raise ChatError('forbidden',403) from exc
            except (ValueError,KeyError,TypeError,OverflowError) as exc: raise ChatError('invalid_or_empty_report',400) from exc
        raise ChatError('unknown_action',404)


def install_routes(app):
    from aiohttp import web
    from models import engine
    from party_android_auth import enabled
    from db_offload import run_background_db
    service=Reports(engine)
    async def endpoint(req):
        def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return reply({'error':'unavailable'},503)
        if req.content_length is None or req.content_length>8192: return reply({'error':'invalid_request'},400)
        auth=req.headers.get('Authorization',''); token=auth[7:] if auth.startswith('Bearer ') else ''
        action=req.match_info['action']
        try: data=await req.json()
        except (ValueError,UnicodeError): return reply({'error':'invalid_request'},400)
        try:
            result=await run_background_db(service.call,token,action,data)
            if action in ('bank_collection','bank_period','round_snapshot_pdf','round_archive_pdf','final_export','combined_backup'):
                raw,mime,name=result
                if len(raw)>50_000_000: return reply({'error':'report_too_large'},413)
                # Recheck authorization before sending sensitive bytes.
                def check():
                    from game_contributions import director
                    with service.engine.connect() as c: uid,role,_=service.actor(c,token)
                    if (role not in ('admin','superadmin') if action=='final_export' else role!='superadmin') or (action.startswith('bank_') and not director(uid)): raise ChatError('forbidden',403)
                await run_background_db(check)
                return web.Response(body=raw,content_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Disposition':f'attachment; filename="{name}"'})
            return reply(result)
        except ChatError as e: return reply({'error':e.code},e.status)
    async def validate_backup(req):
        import tempfile
        from pathlib import Path
        from combined_backup import validate_combined_backup
        def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return reply({'error':'unavailable'},503)
        auth=req.headers.get('Authorization',''); token=auth[7:] if auth.startswith('Bearer ') else ''
        def check():
            with service.engine.connect() as c:
                uid,role,_=service.actor(c,token)
                if role!='superadmin': raise ChatError('forbidden',403)
                return uid
        try:
            uid=await run_background_db(check)
            if req.content_length is None or not 0<req.content_length<=48_000_000: return reply({'error':'invalid_size'},400)
            with tempfile.TemporaryDirectory(prefix='scm_backup_validate_') as tmp:
                path=Path(tmp)/'backup.zip'
                size=0
                with path.open('wb') as out:
                    async for chunk in req.content.iter_chunked(65536):
                        size+=len(chunk)
                        if size>48_000_000: return reply({'error':'invalid_size'},400)
                        out.write(chunk)
                if size!=req.content_length: return reply({'error':'invalid_size'},400)
                def validate():
                    manifest=validate_combined_backup(path)
                    return {'valid':True,'tables':len(manifest['bot']['tables']),'rows':sum(t['rows'] for t in manifest['bot']['tables'])}
                try: result=await run_background_db(validate)
                except (ValueError,KeyError,TypeError,OSError): return reply({'error':'invalid_backup'},400)
                except Exception: return reply({'error':'invalid_backup'},400)
                if await run_background_db(check)!=uid: return reply({'error':'forbidden'},403)
                return reply(result)
        except ChatError as e: return reply({'error':e.code},e.status)
    app.router.add_post('/api/party/android/backup/validate',validate_backup)
    app.router.add_post('/api/party/android/reports/{action}',endpoint)

