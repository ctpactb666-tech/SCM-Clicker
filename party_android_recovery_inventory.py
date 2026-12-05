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
})
# Proven business invariant: historical actor identity is different from the
# account now receiving ownership. Caller must explicitly review each such
# table rather than indiscriminately rewriting it.

class MigrationPreflightError(ValueError):
    pass


def inspect_identity_bindings(conn, source_uid, target_uid):
    """Report exact SQL column occurrences; no SELECT * and no data changes.

    A caller MUST NOT interpret 'clear' as migration approval: JSON/text
    fields, settings key names, in-flight poker tables, bot caches, external
    services, and Telegram-side membership require separate explicit review.
    """
    if (type(source_uid) is not int or type(target_uid) is not int
            or source_uid <= 0 or target_uid <= 0 or source_uid == target_uid
            or source_uid >= 2**63 or target_uid >= 2**63):
        raise MigrationPreflightError('invalid_identity')
    inspector=inspect(conn)
    quote=conn.dialect.identifier_preparer.quote
    bindings=[]
    target_conflicts=[]
    for table in sorted(inspector.get_table_names()):
        if table in IMMUTABLE_TABLES:
            continue
        columns={column['name'] for column in inspector.get_columns(table)}
        for column in sorted(columns & ACCOUNT_COLUMNS):
            sql=text(f'SELECT COUNT(*) FROM {quote(table)} WHERE {quote(column)}=:uid')
            old_count=int(conn.execute(sql,{'uid':source_uid}).scalar_one())
            new_count=int(conn.execute(sql,{'uid':target_uid}).scalar_one())
            if old_count or new_count:
                row=dict(table=table,column=column,source_rows=old_count,target_rows=new_count)
                bindings.append(row)
                if new_count:
                    target_conflicts.append(row)
    if not any(x['table']=='participants' and x['column']=='user_id' and x['source_rows'] for x in bindings):
        raise MigrationPreflightError('source_profile_missing')
    return {
        'source_uid':source_uid,'target_uid':target_uid,
        'bindings':bindings,'target_conflicts':target_conflicts,
        'table_count':len(inspector.get_table_names()),
        'can_transfer':False,
        'blockers':[
            'No audited, atomic migration exists yet',
            'Check all JSON/text references, Settings keys and active poker states',
            'Retain original game tag and all account sanctions and history',
            'Verify new Telegram ownership and recovery cooldown in same transaction',
            'Validate every account-linked table and uniqueness constraint on the live schema',
        ] + (['New Telegram ID already occurs in account-linked data'] if target_conflicts else [])
    }
