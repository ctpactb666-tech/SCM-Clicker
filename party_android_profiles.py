"""Bounded profile media and room metadata; no chat attachments."""
import base64
import binascii
import io
import uuid
from sqlalchemy import Table, Column, BigInteger, Integer, String, Text, Float, select, insert, update

MAX_AVATAR_BYTES = 256 * 1024
PRESENCE_TTL = 90

def install(md):
    profiles = Table('party_chat_profiles', md,
        Column('uid', BigInteger, primary_key=True), Column('avatar', Text),
        Column('avatar_version', String(32)), Column('last_seen', Float), Column('avatar_updated', Float))
    extras = Table('party_chat_room_details', md,
        Column('room', String(64), primary_key=True), Column('description', String(500), nullable=False, default=''),
        Column('avatar', Text), Column('avatar_version', String(32)), Column('avatar_updated', Float),
        Column('revision', BigInteger, nullable=False, default=0))
    reads = Table('party_chat_reads', md,
        Column('room', String(64), primary_key=True), Column('uid', BigInteger, primary_key=True),
        Column('last_read', Integer, nullable=False))
    return profiles, extras, reads


def upsert(conn, table, key, values):
    # Caller holds the cross-worker chat lock. Native upsert avoids a second
    # database round trip when a profile, cursor or counter is first created.
    if conn.dialect.name == 'postgresql':
        from sqlalchemy.dialects.postgresql import insert as native_insert
    elif conn.dialect.name == 'sqlite':
        from sqlalchemy.dialects.sqlite import insert as native_insert
    else:
        native_insert = None
    if native_insert is not None:
        stmt = native_insert(table).values(**key, **values)
        conn.execute(stmt.on_conflict_do_update(index_elements=[table.c[k] for k in key], set_=values))
        return
    where = [table.c[k] == v for k,v in key.items()]
    if conn.execute(update(table).where(*where).values(**values)).rowcount == 0:
        conn.execute(insert(table).values(**key, **values))


def normalize_avatar(value):
    """Accept only bounded JPEG/PNG/WebP; re-encode first still image, stripping metadata."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    if not isinstance(value, str) or len(value) > 4*((MAX_AVATAR_BYTES+2)//3):
        raise ValueError('invalid_avatar')
    try:
        raw = base64.b64decode(value, validate=True)
        if not raw or len(raw)>MAX_AVATAR_BYTES: raise ValueError('invalid_avatar')
        with Image.open(io.BytesIO(raw), formats=['JPEG','PNG','WEBP']) as im:
            if im.width < 1 or im.height < 1 or max(im.size)>2048 or getattr(im,'is_animated',False):
                raise ValueError('invalid_avatar')
            im = ImageOps.exif_transpose(im).convert('RGB')
            im = ImageOps.fit(im,(256,256),method=Image.Resampling.LANCZOS)
            out = io.BytesIO()
            im.save(out,format='JPEG',quality=85,optimize=True)
        return base64.b64encode(out.getvalue()).decode('ascii'), uuid.uuid4().hex
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError, UnidentifiedImageError) as exc:
        raise ValueError('invalid_avatar') from exc
