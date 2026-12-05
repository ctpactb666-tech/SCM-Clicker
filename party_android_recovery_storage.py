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
    except Exception as exc:
        raise StorageBoundaryError('invalid_database_configuration') from exc
    # Compare connection identities without emitting credentials. Different
    # URL spellings/parameters may map to the same DB, but must be reviewed.
    same_endpoint=(bot==clicker)
    return {
        'primary_dialect':bot.get_backend_name(),
        'clicker_dialect':clicker.get_backend_name(),
        'same_connection_url':same_endpoint,
        'cross_database_transfer_required':not same_endpoint,
        'atomic_single_connection_possible':same_endpoint,
        'release_allowed':False,
        'blockers':[
            'No audited identity migration coordinator is enabled',
            'Check live poker bankroll escrow and delayed financial outbox',
            'Check all primary and clicker tables, JSON blobs, settings and caches',
            'Revoke old Telegram access and device sessions transactionally',
        ] + ([
            'SCM Bot and Clicker use different connection URLs: cross-database commit/rollback is not atomic',
            'A recoverable two-phase/saga migration with idempotent journal and temporary write freeze is required',
        ] if not same_endpoint else []),
    }
