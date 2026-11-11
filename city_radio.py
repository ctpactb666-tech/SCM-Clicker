"""Cached official Radio Record station directory; audio goes directly to the broadcaster."""
import asyncio, gzip, json, time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from aiohttp import web
SOURCE='https://www.radiorecord.ru/api/stations/'
FALLBACK=[{'id': '15016', 'name': 'Record', 'url': 'https://radiorecord.hostingradio.ru/rr_main64.aacp'}, {'id': '537', 'name': 'Russian Mix', 'url': 'https://radiorecord.hostingradio.ru/rus96.aacp'}, {'id': '44905', 'name': 'Хиты всех времен', 'url': 'https://radiorecord.hostingradio.ru/alltimers64.aacp'}, {'id': '539', 'name': 'Супердискотека 90-х', 'url': 'https://radiorecord.hostingradio.ru/sd9096.aacp'}, {'id': '519', 'name': 'Russian Hits', 'url': 'https://radiorecord.hostingradio.ru/russianhits64.aacp'}, {'id': '553', 'name': 'Колбасный Цех', 'url': 'https://radiorecord.hostingradio.ru/pump96.aacp'}, {'id': '43173', 'name': 'Festivals', 'url': 'https://radiorecord.hostingradio.ru/livedjsets96.aacp'}, {'id': '528', 'name': 'Deep', 'url': 'https://radiorecord.hostingradio.ru/deep96.aacp'}]
_cache={'until':0,'stations':FALLBACK}

def valid_stream(value):
    if not isinstance(value,str):return False
    parsed=urlsplit(value)
    return parsed.scheme=='https' and not parsed.username and not parsed.password and parsed.port in (None,443) and any((parsed.hostname or '').endswith('.'+host) or parsed.hostname==host for host in ('hostingradio.ru','radiorecord.ru'))

def stations():
    if _cache['until']>time.time():return _cache['stations']
    try:
        with urlopen(Request(SOURCE,headers={'Accept-Encoding':'identity','User-Agent':'SCM-City-Radio/1.0'}),timeout=8) as response:
            raw=response.read(4*1024*1024)
        if raw[:2]==b'\x1f\x8b':raw=gzip.decompress(raw)
        data=json.loads(raw);records=data.get('result',{}).get('stations',[])
        clean=[]
        for row in records[:200]:
            stream=next((row.get(key) for key in ('stream_128','stream_320','stream_64') if valid_stream(row.get(key))),None)
            if stream:clean.append({'id':str(row['id']),'name':str(row['title'])[:80],'url':stream})
        if clean:_cache.update(stations=clean,until=time.time()+600)
        else:_cache['until']=time.time()+30
    except Exception:_cache['until']=time.time()+30
    return _cache['stations']

async def radio_api(req):
    from city import principal,allowed,SessionLocal
    uid=principal(req)
    with SessionLocal() as db:
        if not allowed(db,uid):raise web.HTTPForbidden()
    rows=await asyncio.to_thread(stations)
    return web.json_response({'source':SOURCE,'stations':rows})
