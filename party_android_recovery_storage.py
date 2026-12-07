"""Fail-closed review of SCM Bot and Clicker database boundaries.

A single SQL transaction cannot atomically move identity data stored in two
independent databases. Do not silently assume matching hostnames or dialects
mean a shared transaction. This review never connects to or modifies a DB.
"""
import os
from sqlalchemy.engine import make_url

class StorageBoundaryError(ValueError):
    pass


def database_boundary(bot_url=None, clicker_url=None):
    if bot_url is None:
        bot_url=os.getenv('DATABASE_URL','sqlite:///data/party.db')
    if clicker_url is None:
        clicker_url=os.getenv('CLICKER_DATABASE_URL','sqlite:///data/clicker.db')
    try:
        bot=make_url(bot_url)
        clicker=make_url(clicker_url)
    except Exception:
        raise StorageBoundaryError('invalid_database_configuration') from None
    if any(url.get_backend_name() not in ('sqlite', 'postgresql')
           for url in (bot, clicker)):
        raise StorageBoundaryError('unsupported_database_backend')
    if any(url.get_backend_name() == 'postgresql' and not url.database
           for url in (bot, clicker)):
        raise StorageBoundaryError('database_name_required')
    # Compare connection identities without emitting credentials. Different
    # URL spellings/parameters may map to the same DB, but must be reviewed.
    # Independent SQLite in-memory connections are separate databases even
    # when their URL strings match. Named memory databases also require
    # connection-lifetime and shared-cache guarantees we cannot prove here.
    def memory_sqlite(url):
        if url.get_backend_name()!='sqlite':
            return False
        name=url.database or ''
        return (not name or name==':memory:' or name.startswith('file::memory:')
                or url.query.get('mode')=='memory')
    same_endpoint=(bot==clicker)
    single_possible=(same_endpoint and not memory_sqlite(bot) and not memory_sqlite(clicker))
    return {
        'primary_dialect':bot.get_backend_name(),
        'clicker_dialect':clicker.get_backend_name(),
        'same_connection_url':same_endpoint,
        'cross_database_transfer_required':not single_possible,
        'atomic_single_connection_possible':single_possible,
        'release_allowed':False,
        'blockers':[
            'No audited identity migration coordinator is enabled',
            'Check live poker bankroll escrow and delayed financial outbox',
            'Check all primary and clicker tables, JSON blobs, settings and caches',
            'Revoke old Telegram access and device sessions transactionally',
        ] + ([
            'SCM Bot and Clicker cannot be proven to share one persistent database transaction',
            'A recoverable two-phase/saga migration with idempotent journal and temporary write freeze is required',
        ] if not single_possible else []),
    }
