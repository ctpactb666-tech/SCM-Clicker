# SCM Security — Telegram ID migration inventory and release gate

Status: INTERNAL ONLY. No public finalisation endpoint exists. Do not deploy
identity migration to Bothost or set `SCM_DEVICE_SECURITY_REQUIRED=1` on this
basis. This file is a worklist, NOT evidence of production DB preservation.

## Critical storage boundary

- `models.py`: primary `DATABASE_URL` (defaults to `sqlite:///data/party.db`).
- `clicker_api.py`: independent `CLICKER_DATABASE_URL` (defaults to
  `sqlite:///data/clicker.db`); Clicker uses its own SQLAlchemy engine.
- `party_android_recovery_storage.database_boundary()` reports whether
  connection URLs are identical. A match is necessary, not sufficient, for a
  single connection transaction: review both ORM engine bindings.
- If different, no single-DB transaction can guarantee atomic account move.
  Required: durable migration journal, account write barrier covering BOTH
  databases, staged/idempotent updates, compensating recovery on failure,
  verification of counts/financial totals, and explicit final commit marker.
  Do not simply commit bot, then clicker: a crash leaves a split identity.

## SQL ownership/financial data to map with real schema reflection

Primary DB:
- `participants`, `nickname_registry`, both collections and archives,
  receipt decisions and approvals, histories, rating tables, bans, sanctions.
- `plus_points`: giver and receiver identifiers; calculate E balance from
  existing signed ledger, DO NOT mint new credits during migration.
- SCM Bank contracts, salary/taxes, audit ledger and finance idempotency
  requests; historical actor references may need to stay immutable.
- Roulette inventory, usage cooldown, spins, jackpots, Slots spin history and
  idempotency keys, Poker presence/operations and bankroll escrow.
- Native Android password hashes, trusted device keys/challenges and sessions.
  Old sessions MUST be revoked; credentials/devices must be re-enrolled against
  the new Telegram identity with an explicit security policy.
- Secondary profiles use negative/synthetic IDs: handle separately, NEVER
  globally replace every matching signed number.

Clicker DB:
- `clicker_accounts`, upgrades, purchases, activity/tap ledgers, transfer
  sender/receiver IDs, transfer request/idempotency records, gift sender and
  recipient, friends, daily claims, achievements, tasks, tours, chat/media,
  balance watermark/outbox and any other reflected account ownership columns.
- Reconcile pending outbox and transfers before moving; old ledger totals and
  new ledger totals must match exactly, with no double credit.

## JSON, text and generated keys

- `scm_poker_tables.state`, `scm_poker_hands.result`: may embed user IDs.
  Current low-level mover *blocks* matched identity references; it does not
  rewrite or cash out poker hands.
- `settings.key` can encode user IDs anywhere in the key; current mover
  blocks these rather than guessing which setting controls a ban/limit.
- Additional bot state, announcement recipients, nested serialized IDs,
  contact lists, moderation audit, idempotency, and user-facing message
  identifiers require review. Telegram itself cannot have user_id rewritten.

## Semantics to distinguish

1. **Ownership**: rename account owner to target ID.
2. **Historical actor**: preserve original actor ID plus auditable alias
   mapping, rather than rewriting factual record without review.
3. **Financial counterparty**: preserve meaning of sender/receiver and
   statements; ensure exact net E and loan/deposit amounts.
4. **Linked identity**: merge neither with a registered account nor with
   existing unregistered target state without manual conflict resolution.
5. **Session/security**: invalidate source credentials and access tokens,
   outstanding challenge codes and device keys; reject replay.
6. **In-flight operations**: stop tap batches, transfers, chat sends, collection
   edits and live poker before copying any part of the identity.

## Required tests / evidence

- Schema snapshots of Bothost-like **test copies**, not the live database.
- Source/target with overlapping partial records and all unique constraints.
- Both engines on SQLite and PostgreSQL; simulate power loss between commits,
  resume and rollback, concurrent transfers, delayed outbox replay.
- Compare exact balances, transaction counts, ratings, tickets, loans,
  deposits, active collection seats, sanctions, cooldowns, history, inventory.
- Require original immutable game tag and fresh source password, verified
  target Telegram account, 72-hour waiting period or audited superadmin
  approval, and clean ownership collision check.
- Test old Telegram and old Android device can no longer authenticate.
- Restore backup and reconcile before enabling feature flag.

All known functionality above is a scope and risk register, not completed
coverage. Absence of an unexpected field from the list is NOT permission to
move it automatically.
