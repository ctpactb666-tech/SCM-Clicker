"""Opt-in managed APK publication; requires persistent private storage and a trusted HTTPS host."""
import asyncio
import hashlib
import hmac
import logging
import time
import os
import re
import tempfile
import shutil
import subprocess
import zipfile
from pathlib import Path

MAX_APK = 100 * 1024 * 1024
QUOTA = 1024 * 1024 * 1024
ORPHAN_GRACE = 3600
log = logging.getLogger(__name__)


def managed_url(checksum):
    from party_android_delivery import approved_url
    if not isinstance(checksum,str) or not re.fullmatch(r'[0-9a-f]{64}',checksum): return None
    url=f"https://{os.getenv('SCM_PARTY_APK_HOST','').strip().lower()}/api/party/android/apk/{checksum}.apk"
    return url if approved_url(url) else None


def root():
    value=os.getenv('SCM_PARTY_APK_DIR','')
    if not value or not Path(value).is_absolute(): return None
    return Path(value)


def verify_apk(path):
    # Structural sanity only. Android must verify expected package/signing certificate before install.
    try:
        with zipfile.ZipFile(path) as z:
            entries=z.infolist()
            if len(entries)>100000 or len({x.filename for x in entries})!=len(entries): return False
            manifest=z.getinfo('AndroidManifest.xml')
            return 0<manifest.file_size<=4*1024*1024 and not manifest.is_dir() and bool(z.read(manifest))
    except (OSError,ValueError,KeyError,RuntimeError,zipfile.BadZipFile,NotImplementedError): return False



def signer_fingerprint():
    value=os.getenv('SCM_APK_SIGNER_SHA256','').strip().lower().replace(':','')
    return value if re.fullmatch(r'[0-9a-f]{64}',value) else None


def verifier_ready():
    return bool(signer_fingerprint() and shutil.which('apksigner') and shutil.which('aapt'))


def verify_signed_release(path, code, name):
    """Trust only the configured signing certificate, package and version."""
    expected=signer_fingerprint()
    if not verifier_ready() or not expected or not verify_apk(path): return False
    try:
        cert=subprocess.run(['apksigner','verify','--min-sdk-version','26','--print-certs',str(path)],
            check=True,capture_output=True,text=True,timeout=60).stdout
        signers=re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F]{64})\s*$',cert,re.M)
        if len(signers)!=1 or signers[0].lower()!=expected: return False
        info=subprocess.run(['aapt','dump','badging',str(path)],check=True,capture_output=True,text=True,timeout=30).stdout
        line=re.search(r'^package: (.*)$',info,re.M)
        if not line or re.search(r'^application-debuggable\s*$',info,re.M): return False
        fields=dict(re.findall(r"(\w+)='([^']*)'",line.group(1)))
        return (fields.get('name'),fields.get('versionCode'),fields.get('versionName'))==('com.scm.party',str(code),name)
    except (OSError,subprocess.SubprocessError,UnicodeError): return False


def file_matches(path, checksum, size):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size!=size: return False
        with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()==checksum
    except OSError: return False


def prune_releases(engine):
    """Delete only superseded managed APK blobs, after catalogue commits.
    Serialize with catalogue writers; retain the public release and private candidate.
    Historical public metadata is not an entitlement to download.
    """
    directory=root()
    if directory is None or directory.is_symlink() or not directory.is_dir():
        return
    from sqlalchemy import select, delete, text
    from party_android_chat import RELEASE
    from party_android_delivery import latest_release, candidate_latest, candidate_table
    try:
        with engine.begin() as conn:
            if conn.dialect.name=='sqlite': conn.exec_driver_sql('BEGIN IMMEDIATE')
            elif conn.dialect.name=='postgresql': conn.execute(text('SELECT pg_advisory_xact_lock(1935894637, 35)'))
            else: return
            public=latest_release(conn)
            candidate=candidate_latest(conn)
            if public and candidate and candidate['version_code']<=public['version_code']:
                candidate=None
            keep={r['sha256'] for r in (public,candidate) if r}
            t=candidate_table()
            known=set(conn.execute(select(RELEASE.c.sha256)).scalars())|set(conn.execute(select(t.c.sha256)).scalars())
            for path in directory.iterdir():
                if not re.fullmatch(r'[0-9a-f]{64}\.apk',path.name) or path.is_symlink() or not path.is_file():
                    continue
                checksum=path.stem
                if checksum in keep: continue
                try:
                    # Fresh unregistered blobs may belong to an in-flight upload.
                    if checksum in known or time.time()-path.stat().st_mtime>=ORPHAN_GRACE:
                        path.unlink(missing_ok=True)
                except OSError:
                    log.warning('Could not remove superseded managed APK; will retry')
            if candidate:
                conn.execute(delete(t).where(t.c.version_code<candidate['version_code']))
            else:
                conn.execute(delete(t))
    except Exception:
        # A cleanup error must not turn a committed release into an apparent failure.
        log.exception('Managed APK cleanup deferred')


def install_routes(app,service):
    from aiohttp import web
    from db_offload import run_background_db
    from party_android_chat import ChatError
    from party_android_auth import enabled
    lock=asyncio.Lock()
    def token(req):
        value=req.headers.get('Authorization','')
        return value[7:] if value.startswith('Bearer ') else ''
    def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
    def ci_authorized(req):
        expected=os.getenv('SCM_RELEASE_CI_SHA256','').strip().lower()
        provided=req.headers.get('X-SCM-Candidate-Token','')
        return bool(re.fullmatch(r'[0-9a-f]{64}',expected) and re.fullmatch(r'[A-Za-z0-9_-]{43,128}',provided)
                    and hmac.compare_digest(hashlib.sha256(provided.encode('ascii')).hexdigest(),expected))
    def ci_stage(data):
        from party_android_activation import owner_id, require_activated
        from party_android_delivery import stage_candidate
        from sqlalchemy import text
        from config import config
        uid=owner_id()
        if uid is None or uid not in config.ADMIN_IDS: raise ChatError('forbidden',403)
        with service.engine.begin() as conn:
            if conn.dialect.name=='sqlite': conn.exec_driver_sql('BEGIN IMMEDIATE')
            elif conn.dialect.name=='postgresql': conn.execute(text('SELECT pg_advisory_xact_lock(1935894637, 35)'))
            else: raise ChatError('unavailable',503)
            require_activated(conn,uid,'superadmin')
            result=stage_candidate(conn,uid,time.time(),data)
        prune_releases(service.engine)
        return result
    async def upload(req):
        directory=root()
        if not enabled() or directory is None: return reply({'error':'unavailable'},503)
        oidc=req.headers.get('X-SCM-GitHub-OIDC','')
        legacy='X-SCM-Candidate-Token' in req.headers
        ci=bool(oidc) or legacy
        if ci:
            if oidc:
                from party_android_release_oidc import authorized
                if not await asyncio.to_thread(authorized,oidc): return reply({'error':'invalid_ci_identity'},403)
            elif not ci_authorized(req): return reply({'error':'forbidden'},403)
        else:
            try: await run_background_db(service.call,token(req),'release_upload_access',{})
            except ChatError as e: return reply({'error':e.code},e.status)
        if req.query.get('confirm')!='true': return reply({'error':'confirmation_required'},400)
        if not verifier_ready(): return reply({'error':'release_signing_not_configured'},503)
        try:
            code=int(req.query.get('version_code','')); name=req.query.get('version_name',''); notes=req.query.get('notes','')
            if not 1<=code<=2147483647 or not re.fullmatch(r'[A-Za-z0-9._+-]{1,40}',name) or len(notes)>4000 or '\x00' in notes: raise ValueError()
        except ValueError: return reply({'error':'invalid_release'},400)
        size=req.content_length
        if size is None or not 0<size<=MAX_APK or req.headers.get('Content-Encoding','identity').lower()!='identity': return reply({'error':'invalid_size'},413)
        if lock.locked(): return reply({'error':'busy'},429)
        async with lock:
            path=None
            try:
                directory.mkdir(mode=0o700,parents=True,exist_ok=True)
                await run_background_db(prune_releases,service.engine)
                used=sum(p.stat().st_size for p in directory.iterdir() if p.is_file())
                if used+size>QUOTA: return reply({'error':'storage_full'},507)
                h=hashlib.sha256(); total=0
                fd,filename=tempfile.mkstemp(prefix='.upload-',dir=directory); path=Path(filename)
                with os.fdopen(fd,'wb') as f:
                    async with asyncio.timeout(180):
                        async for chunk in req.content.iter_chunked(128*1024):
                            total+=len(chunk)
                            if total>size or total>MAX_APK: return reply({'error':'invalid_size'},413)
                            h.update(chunk); await asyncio.to_thread(f.write,chunk)
                if total!=size or not await asyncio.to_thread(verify_signed_release,path,code,name): return reply({'error':'invalid_apk'},400)
                checksum=h.hexdigest(); url=managed_url(checksum)
                if not url: return reply({'error':'unavailable'},503)
                target=directory/(checksum+'.apk')
                try: os.link(path,target)
                except FileExistsError:
                    if not await asyncio.to_thread(file_matches,target,checksum,size): return reply({'error':'storage_conflict'},409)
                # Check role and monotonic version again after the potentially lengthy upload.
                data=dict(version_code=code,version_name=name,url=url,sha256=checksum,size=size,notes=notes,confirm=True)
                result=await run_background_db(ci_stage,data) if ci else await run_background_db(service.call,token(req),'release_stage',data)
                return reply(result,201)
            except ChatError as e: return reply({'error':e.code},e.status)
            except (OSError,TimeoutError): return reply({'error':'upload_failed'},503)
            finally:
                if path: path.unlink(missing_ok=True)
                # Do not delete a content-addressed blob on uncertain commit/connection failure.
                # Unreferenced blobs are inaccessible and count toward the storage quota.
    async def upload_chunk(req):
        """Bounded, sequential, resumable transfer for HTTPS proxies rejecting large POSTs.

        Only the exact GitHub Actions OIDC workflow may use this route.
        Every chunk is authenticated and the complete APK is verified before staging.
        """
        from party_android_release_oidc import authorized
        from party_android_activation import owner_id
        from config import config
        directory=root()
        if not enabled() or directory is None or directory.is_symlink(): return reply({'error':'unavailable'},503)
        identity=req.headers.get('X-SCM-GitHub-OIDC','')
        if not identity or not await asyncio.to_thread(authorized,identity):
            return reply({'error':'invalid_ci_identity'},403)
        if not verifier_ready(): return reply({'error':'release_signing_not_configured'},503)
        try:
            checksum=req.query.get('sha256','')
            size=int(req.query.get('size','0'))
            offset=int(req.query.get('offset','-1'))
            code=int(req.query.get('version_code','0'))
            name=req.query.get('version_name','')
            notes=req.query.get('notes','')
            chunk_length=req.content_length
            if (not re.fullmatch(r'[0-9a-f]{64}',checksum) or not 0<size<=MAX_APK
                    or not 0<=offset<size or not 1<=code<=2147483647
                    or not re.fullmatch(r'[A-Za-z0-9._+-]{1,40}',name)
                    or notes is None or len(notes)>4000 or '\x00' in notes
                    or chunk_length is None or not 0<chunk_length<=768*1024
                    or offset+chunk_length>size or req.query.get('confirm')!='true'
                    or req.headers.get('Content-Encoding','identity').lower()!='identity'):
                raise ValueError()
        except (ValueError,TypeError):
            return reply({'error':'invalid_chunk'},400)
        if lock.locked(): return reply({'error':'busy'},429)
        async with lock:
            part=directory/('.'+checksum+'.partial')
            try:
                directory.mkdir(mode=0o700,parents=True,exist_ok=True)
                if part.is_symlink(): return reply({'error':'storage_conflict'},409)
                actual=part.stat().st_size if part.exists() else 0
                if actual!=offset:
                    # An earlier accepted request may have lost its HTTP response.
                    # Accept a duplicate only if the stored bytes match this chunk.
                    if offset+chunk_length<=actual:
                        data=await req.read()
                        with part.open('rb') as current:
                            current.seek(offset)
                            if current.read(len(data))==data:
                                return reply({'received':actual,'duplicate':True})
                    return reply({'error':'offset_conflict','received':actual},409)
                if not part.exists():
                    used=sum(p.stat().st_size for p in directory.iterdir() if p.is_file())
                    if used+size>QUOTA: return reply({'error':'storage_full'},507)
                content=await req.read()
                if len(content)!=chunk_length: return reply({'error':'invalid_chunk'},400)
                with part.open('ab') as target:
                    target.write(content)
                received=offset+chunk_length
                if received<size:
                    return reply({'received':received},202)
                if not await asyncio.to_thread(file_matches,part,checksum,size):
                    part.unlink(missing_ok=True)
                    return reply({'error':'invalid_checksum'},400)
                if not await asyncio.to_thread(verify_signed_release,part,code,name):
                    part.unlink(missing_ok=True)
                    return reply({'error':'invalid_apk'},400)
                url=managed_url(checksum)
                if not url: return reply({'error':'unavailable'},503)
                target=directory/(checksum+'.apk')
                try: os.link(part,target)
                except FileExistsError:
                    if not await asyncio.to_thread(file_matches,target,checksum,size):
                        return reply({'error':'storage_conflict'},409)
                data=dict(version_code=code,version_name=name,url=url,sha256=checksum,
                          size=size,notes=notes,confirm=True)
                result=await run_background_db(ci_stage,data)
                part.unlink(missing_ok=True)
                return reply(result,201)
            except ChatError as e: return reply({'error':e.code},e.status)
            except (OSError,TimeoutError): return reply({'error':'upload_failed'},503)

    async def download(req):
        directory=root(); checksum=req.match_info['sha256']
        if not enabled() or directory is None: return reply({'error':'unavailable'},503)
        try: metadata=await run_background_db(service.call,token(req),'release_download_access',{'sha256':checksum})
        except ChatError as e: return reply({'error':e.code},e.status)
        if not managed_url(checksum): return reply({'error':'not_found'},404)
        path=directory/(checksum+'.apk')
        if not await asyncio.to_thread(file_matches,path,checksum,metadata['size']): return reply({'error':'not_found'},404)
        return web.FileResponse(path,headers={'Cache-Control':'private, no-store','Content-Type':'application/vnd.android.package-archive','Content-Disposition':'attachment; filename="SCM-Party.apk"','X-Content-Type-Options':'nosniff'})
    async def cleanup_loop():
        while True:
            await run_background_db(prune_releases,service.engine)
            await asyncio.sleep(900)
    async def cleanup_context(application):
        task=asyncio.create_task(cleanup_loop())
        try:
            yield
        finally:
            task.cancel()
            try: await task
            except asyncio.CancelledError: pass
    app.cleanup_ctx.append(cleanup_context)
    app.router.add_post('/api/party/android/apk/upload',upload)
    app.router.add_post('/api/party/android/apk/upload-chunk',upload_chunk)
    app.router.add_get('/api/party/android/apk/{sha256:[0-9a-f]{64}}.apk',download)
