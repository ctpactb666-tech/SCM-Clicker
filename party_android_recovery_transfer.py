"""Fail-closed, transactional Telegram-ID data mover (internal; not an HTTP API).

Do NOT activate until all tables, JSON state, settings keys, independent
services and live identity proof are audited for production. The caller must
hold AuthStore._write() and validate the 72h recovery request in that SAME
transaction. An explicit, reviewed coverage manifest is required: silently
ignoring new schema columns is forbidden.

This moves records, NOT the Telegram bot's external account identity.
"""
import json
import re
from sqlalchemy import MetaData, Table, inspect, select, update, or_
from party_android_recovery_inventory import (
    ACCOUNT_COLUMNS, IMMUTABLE_TABLES, MigrationPreflightError,
    inspect_identity_bindings,
)

class IdentityTransferBlocked(MigrationPreflightError):
    pass


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_json_key')
        result[key] = value
    return result


def _poker_state_references_identity(raw, identities):
    """Treat malformed or ambiguous poker state as a blocker, not as empty."""
    try:
        value=json.loads(raw, object_pairs_hook=_unique_json_object) if isinstance(raw,str) else raw
    except (ValueError,TypeError,RecursionError):
        return True
    if not isinstance(value,dict):
        return True
    pending=[value]
    while pending:
        item=pending.pop()
        if isinstance(item,dict):
            if any(str(key) in identities for key in item):
                return True
            pending.extend(item.values())
        elif isinstance(item,list):
            pending.extend(item)
        elif type(item) is int and str(item) in identities:
            return True
        elif isinstance(item,str) and item.strip() in identities:
            return True
    return False


def transfer_bound_columns_in_transaction(conn, source_uid, target_uid, *, coverage, profile_table='participants'):
    """Move account-linked columns only under an exhaustive explicit manifest.

    coverage maps (table_name, column_name) to the literal string 'move'.
    Every populated identity column must be covered. Historical recovery
    audit/proof rows are intentionally immutable. This is a low-level building
    block; the final recovery coordinator must still rotate sessions and
    credentials and update JSON settings in the same transaction.
    """
    if not isinstance(coverage,dict) or not coverage:
        raise IdentityTransferBlocked('coverage_required')
    if not conn.in_transaction():
        raise IdentityTransferBlocked('transaction_required')
    # sqlite3 can defer BEGIN past SELECTs.  Without an actual outer BEGIN,
    # releasing the nested savepoint would commit even if the caller rolls back.
    if conn.dialect.name=='sqlite' and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
    report=inspect_identity_bindings(conn,source_uid,target_uid,profile_table=profile_table)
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
        if 'state' not in poker.c:
            raise IdentityTransferBlocked('active_poker_state')
        identities={str(source_uid),str(target_uid)}
        for state in conn.execute(select(poker.c.state)).scalars():
            if _poker_state_references_identity(state,identities):
                raise IdentityTransferBlocked('active_poker_state')
    if 'scm_poker_hands' in names:
        hands=Table('scm_poker_hands',MetaData(),autoload_with=conn)
        if 'result' not in hands.c:
            raise IdentityTransferBlocked('poker_history_state')
        for result in conn.execute(select(hands.c.result)).scalars():
            if _poker_state_references_identity(result,{str(source_uid),str(target_uid)}):
                raise IdentityTransferBlocked('poker_history_state')
    # City's home/arena scene names and nested player/boxing state can carry
    # foreign account references even when no matching SQL owner column exists.
    identities = (str(source_uid), str(target_uid))
    pattern = re.compile(r'(?<![0-9])(?:' + '|'.join(map(re.escape, identities)) + r')(?![0-9])')
    for table_name, column_names in (
            ('scm_city_players', ('scene', 'state')),
            ('scm_city_boxing', ('body',)),
            ('scm_city_world_npcs', ('state',))):
        if table_name not in names:
            continue
        table = Table(table_name, MetaData(), autoload_with=conn)
        for column_name in column_names:
            if column_name not in table.c:
                raise IdentityTransferBlocked('city_identity_state')
            for raw in conn.execute(select(table.c[column_name])).scalars():
                if not isinstance(raw, str) or pattern.search(raw):
                    raise IdentityTransferBlocked('city_identity_state')
                if column_name != 'scene':
                    try:
                        decoded = json.loads(raw, object_pairs_hook=_unique_json_object)
                    except (ValueError, TypeError, RecursionError):
                        raise IdentityTransferBlocked('city_identity_state')
                    if not isinstance(decoded, dict) or pattern.search(json.dumps(decoded, ensure_ascii=False)):
                        raise IdentityTransferBlocked('city_identity_state')

    if 'settings' in names:
        settings=Table('settings',MetaData(),autoload_with=conn)
        if 'key' not in settings.c:
            raise IdentityTransferBlocked('identity_settings_keys')
        ids=(str(source_uid),str(target_uid))
        candidates=conn.execute(select(settings.c.key).where(
            or_(*(settings.c.key.like(f'%{uid}%') for uid in ids)))).scalars()
        for key in candidates:
            if not isinstance(key,str) or any(re.search(r'(?<![0-9])'+re.escape(uid)+r'(?![0-9])',key) for uid in ids):
                raise IdentityTransferBlocked('identity_settings_keys')

    metadata=MetaData()
    moved={}
    # A caller may catch our exception inside its outer transaction.  A
    # savepoint ensures that cannot commit earlier column updates on failure.
    with conn.begin_nested():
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
