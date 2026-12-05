"""Fail-closed, transactional Telegram-ID data mover (internal; not an HTTP API).

Do NOT activate until all tables, JSON state, settings keys, independent
services and live identity proof are audited for production. The caller must
hold AuthStore._write() and validate the 72h recovery request in that SAME
transaction. An explicit, reviewed coverage manifest is required: silently
ignoring new schema columns is forbidden.

This moves records, NOT the Telegram bot's external account identity.
"""
from sqlalchemy import MetaData, Table, inspect, select, update, func
from party_android_recovery_inventory import (
    ACCOUNT_COLUMNS, IMMUTABLE_TABLES, MigrationPreflightError,
    inspect_identity_bindings,
)

class IdentityTransferBlocked(MigrationPreflightError):
    pass


def transfer_bound_columns_in_transaction(conn, source_uid, target_uid, *, coverage):
    """Move account-linked columns only under an exhaustive explicit manifest.

    coverage maps (table_name, column_name) to the literal string 'move'.
    Every populated identity column must be covered. Historical recovery
    audit/proof rows are intentionally immutable. This is a low-level building
    block; the final recovery coordinator must still rotate sessions and
    credentials and update JSON settings in the same transaction.
    """
    if not isinstance(coverage,dict) or not coverage:
        raise IdentityTransferBlocked('coverage_required')
    report=inspect_identity_bindings(conn,source_uid,target_uid)
    if report['target_conflicts']:
        raise IdentityTransferBlocked('target_occupied')
    if report['unreviewed_references']:
        raise IdentityTransferBlocked('unreviewed_id_columns')
    touched={(row['table'],row['column']) for row in report['bindings']
             if row['source_rows']>0}
    approved={key for key,action in coverage.items() if action=='move'}
    if any(not isinstance(key,tuple) or len(key)!=2 for key in coverage):
        raise IdentityTransferBlocked('invalid_coverage')
    if set(coverage)!=approved:
        raise IdentityTransferBlocked('non_move_policy_unsupported')
    missing=touched-approved
    unknown=approved-touched
    if missing or unknown:
        raise IdentityTransferBlocked('coverage_mismatch')
    if any(table in IMMUTABLE_TABLES or column not in ACCOUNT_COLUMNS
           for table,column in approved):
        raise IdentityTransferBlocked('immutable_or_unknown_column')
    inspector=inspect(conn)
    names=set(inspector.get_table_names())
    if any(table not in names or column not in
           {c['name'] for c in inspector.get_columns(table)}
           for table,column in approved):
        raise IdentityTransferBlocked('schema_changed')

    # Reject transfer if there is relevant user state in JSON/text keys that
    # cannot be safely repaired by this relational-only helper.
    # This is intentionally conservative: false positives mean 'review',
    # never silent loss of live stakes or sanctions.
    if 'scm_poker_tables' in names:
        poker=Table('scm_poker_tables',MetaData(),autoload_with=conn)
        if 'state' in poker.c:
            patterns=(f'%"uid":{source_uid}%', f'%"uid": {source_uid}%')
            for pattern in patterns:
                if conn.scalar(select(func.count()).select_from(poker).where(
                        poker.c.state.like(pattern))):
                    raise IdentityTransferBlocked('active_poker_state')
    if 'settings' in names:
        settings=Table('settings',MetaData(),autoload_with=conn)
        if 'key' in settings.c and conn.scalar(
            select(func.count()).select_from(settings).where(
                settings.c.key.like(f'%:{source_uid}'))):
            raise IdentityTransferBlocked('identity_settings_keys')

    metadata=MetaData()
    moved={}
    for table_name,column_name in sorted(approved):
        table=Table(table_name,metadata,autoload_with=conn)
        predicate=table.c[column_name]==source_uid
        before=next(row['source_rows'] for row in report['bindings']
                    if row['table']==table_name and row['column']==column_name)
        affected=conn.execute(update(table).where(predicate).values(
            {column_name:target_uid})).rowcount
        if affected!=before:
            raise IdentityTransferBlocked('concurrent_change')
        moved[f'{table_name}.{column_name}']=affected
    return {'moved':moved,'rows_updated':sum(moved.values()),
            'source_uid':source_uid,'target_uid':target_uid}
