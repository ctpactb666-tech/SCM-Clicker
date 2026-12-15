"""Read-only preflight for replacing a Telegram identity.

No transfer is performed here. It deliberately refuses to certify safe
migration while any ownership reference remains unreviewed or target has data.
Run against the same transaction/snapshot as the planned transfer, and make
a consistent database backup first.
"""
from sqlalchemy import inspect, text

# Names used for human account links across SCM Bot, SCM Bank, and games.
# Not every *_id is an account ID (e.g. chat_id, collection_id, message_id).
ACCOUNT_COLUMNS = frozenset({
    'user_id','uid','telegram_id','owner_id','sender_id','receiver_id',
    'recipient_id','giver_id','friend_id','target_id','actor_id',
    'admin_id','player_id','reviewer_id','supervisor_id','requested_by',
    'reviewed_by','requester_id','source_uid','target_uid',
    'reply_to_user_id','invited_by','assigned_by','created_by',
    'blocked_by','confirmed_by','issued_by','claimant_id',
})
# These tables record the recovery event itself and must never be retargeted.
IMMUTABLE_TABLES = frozenset({
    'party_android_recovery','party_android_recovery_audit',
    'party_android_recovery_proofs',
    'party_android_identity_migration_journal',
    'party_android_identity_migration_events',
    'party_android_migration_write_barriers',
    'party_android_migration_checkpoints',
})
# Proven business invariant: historical actor identity is different from the
# account now receiving ownership. Caller must explicitly review each such
# table rather than indiscriminately rewriting it.

class MigrationPreflightError(ValueError):
    pass


def inspect_identity_bindings(conn, source_uid, target_uid, *, profile_table='participants'):
    """Report exact SQL column occurrences; no SELECT * and no data changes.

    A caller MUST NOT interpret 'clear' as migration approval: JSON/text
    fields, settings key names, in-flight poker tables, bot caches, external
    services, and Telegram-side membership require separate explicit review.
    """
    if (type(source_uid) is not int or type(target_uid) is not int
            or source_uid <= 0 or target_uid <= 0 or source_uid == target_uid
            or source_uid >= 2**63 or target_uid >= 2**63):
        raise MigrationPreflightError('invalid_identity')
    if profile_table not in ('participants', 'clicker_accounts'):
        raise MigrationPreflightError('invalid_profile_table')
    inspector=inspect(conn)
    quote=conn.dialect.identifier_preparer.quote
    bindings=[]
    target_conflicts=[]
    unreviewed_references=[]
    for table in sorted(inspector.get_table_names()):
        if table in IMMUTABLE_TABLES:
            continue
        columns={column['name'] for column in inspector.get_columns(table)}
        # Detect unexpected ID-bearing fields, even if a future module added
        # them without updating ACCOUNT_COLUMNS. Never guess their semantics.
        unknown_ids={name for name in columns
                     if (name.endswith('_id') or name.endswith('_uid') or
                         name.endswith('_user') or name.endswith('_by'))
                     and name not in ACCOUNT_COLUMNS and name not in {
                         'id','chat_id','message_id','collection_id','table_id',
                         'hand_id','request_id','event_id','loan_id','tour_id',
                         'giveaway_id','task_id','profile_id','contribution_id',
                         'approval_id','room_id','thread_id','topic_id','slot_id',
                         'item_id','receipt_id','operation_id','spin_id',
                         'payment_id','round_id','poker_table_id','external_id',
                         'bank_id','game_id','card_id','media_id','contract_id',
                     }}
        # City uses account references without the conventional *_id suffix.
        # Keep them unreviewed until their relational and JSON semantics agree.
        city_columns = {
            'scm_city_boxing': {'p1','p2'},
            'scm_city_world_vehicle': {'owner'},
            'scm_city_world_drops': {'claimed_by'},
        }
        unknown_ids |= columns & city_columns.get(table, set())
        for column in sorted(unknown_ids):
            # Inspect only numeric candidate fields: text IDs and composite
            # application identifiers must not be coerced to user integers.
            column_details=next(x for x in inspector.get_columns(table)
                                if x['name']==column)
            from sqlalchemy import Integer
            if not isinstance(column_details['type'],Integer):
                continue
            sql=text(f'SELECT COUNT(*) FROM {quote(table)} WHERE {quote(column)}=:uid')
            old_count=int(conn.execute(sql,{'uid':source_uid}).scalar_one())
            new_count=int(conn.execute(sql,{'uid':target_uid}).scalar_one())
            if old_count or new_count:
                unreviewed_references.append(dict(
                    table=table,column=column,source_rows=old_count,target_rows=new_count))
        for column in sorted(columns & ACCOUNT_COLUMNS):
            sql=text(f'SELECT COUNT(*) FROM {quote(table)} WHERE {quote(column)}=:uid')
            old_count=int(conn.execute(sql,{'uid':source_uid}).scalar_one())
            new_count=int(conn.execute(sql,{'uid':target_uid}).scalar_one())
            if old_count or new_count:
                row=dict(table=table,column=column,source_rows=old_count,target_rows=new_count)
                bindings.append(row)
                if new_count:
                    target_conflicts.append(row)
    if not any(x['table']==profile_table and x['column']=='user_id' and x['source_rows'] for x in bindings):
        raise MigrationPreflightError('source_profile_missing')
    return {
        'source_uid':source_uid,'target_uid':target_uid,
        'bindings':bindings,'target_conflicts':target_conflicts,
        'unreviewed_references':unreviewed_references,
        'table_count':len(inspector.get_table_names()),
        'can_transfer':False,
        'blockers':[
            'No audited, atomic migration exists yet',
            'Check all JSON/text references, Settings keys and active poker states',
            'Retain original game tag and all account sanctions and history',
            'Verify new Telegram ownership and recovery cooldown in same transaction',
            'Validate every account-linked table and uniqueness constraint on the live schema',
        ] + (['New Telegram ID already occurs in account-linked data'] if target_conflicts else [])
          + (['Unreviewed ID-bearing columns detected'] if unreviewed_references else [])
    }
