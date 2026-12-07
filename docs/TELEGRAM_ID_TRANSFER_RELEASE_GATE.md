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


## Consolidated validation and release decision — 2026-12-06

- Server PR #78 remains a draft; Android PR #24 is a separate draft for
  opt-in custom login selection. Existing clients keep their original login
  protocol. Do not enable strict device security on those clients.
- GitHub Actions server run 47673633916, commit
  `56a83dac0bfdb702044c0d31ff35092ec1101684`: the PostgreSQL job succeeded,
  including identity migration interruption/resume using two isolated real
  PostgreSQL 16 databases. Legacy schema upgrade jobs on SQLite and
  PostgreSQL also succeeded. These fixtures are not production snapshots.
- New City inventory checks reject unreviewed boxing participants, world
  vehicle owners, claimed drops and encoded identity references instead of
  silently skipping them. Frozen native session validation denies access
  without mutating credentials that may be part of a checkpoint.
- No public migration cutover, authorization to unfreeze, production
  release or actual account transfer is established by these results.

### Required operational evidence before release

1. Identify installed server SHA and Android package/signing certificate.
   Export a consistent pair of databases and media files, record checksums;
   restore to isolated staging with outbound bot/notification jobs disabled.
2. On staging, inventory **both** restored schemas; review every classified
   and unclassified reference including City and Poker JSON, encoded Settings
   keys, synthetic profile IDs, auth generations and old device credentials.
   No manifest may be derived solely from column names or accepted blindly.
3. Drain and reconcile tap/outbox and background work; stop all workers that
   do not honor the migration barrier. Revalidate source ownership, target
   Telegram proof, request readiness and original tag immediately before
   execution. Verify login issuance, old tokens, bot commands, background
   tasks and external services throughout each state.
4. Verify exact E ledger totals, loans/deposits, registration, collections,
   checks/receipts, sanctions, game inventory, ratings and audit semantics
   on restored staging data (including an interrupted run and recovery).
   Confirm that a successful credential revocation cannot be followed by
   reissuing a legacy token or replaying movement.
5. Run an Android staging session against that server; check old and new
   login behavior, Telegram recovery, trusted-device enrollment, local
   session/cache isolation and signed upgrade over the installed version.
   The current Android PR adds personal login only, not Telegram recovery.
6. Only after all of the above is verified, plan production cutover with
   backup/restore and a maintenance window; never deploy by assuming
   green unit tests alone are sufficient. Do not release barriers manually
   or set `SCM_DEVICE_SECURITY_REQUIRED=1` as a substitute for a cutover.

**Current release decision: NO-GO for identity migration.** The isolated
fixture proves interruption/retry mechanics but not the complete production
ownership manifest or end-to-end recovery/authorization. Bothost was not
modified.

### Follow-up security work (draft)

- Primary freeze and native authentication use the same PostgreSQL advisory
  transaction lock. Native session, proof and device-approval writes/pruning
  preserve frozen identities. Bot and collection access also deny frozen IDs.
- Internal reservation now supports fresh source password, original game tag,
  post-readiness target Telegram proof and a durable ownership revalidation
  event. This is not a final cutover; revalidate the request again before
  actually moving any account data.
- Recovery request endpoints require explicit
  `SCM_ANDROID_RECOVERY_REQUESTS_ENABLED=1` (default off). Capability reports
  request availability and false transfer readiness; Android PR #24 implements
  the request screen and status queries only. It does not issue a bearer token.
- On isolated local copies, run
  `python -m party_android_recovery_snapshot_review --source TEST_SOURCE_ID --target UNUSED_TEST_ID`
  with `SCM_REHEARSAL_PRIMARY_URL` and `SCM_REHEARSAL_CLICKER_URL` set to
  distinct local copies. The utility is read-only, does not print credentials
  or user IDs, and does not auto-approve column mappings. No production
  archive should be pushed to GitHub or printed in CI logs.
- Production account transfer and strict device security remain disabled.


## Deferred work — 2026-12-07

Account transfer activation is deferred. Production snapshot restoration and migration rehearsal, cross-database final release, and recovered-account login remain unfinished. Keep recovery requests disabled (`SCM_ANDROID_RECOVERY_REQUESTS_ENABLED=0`); do not enable transfer or release barriers. The supplied private backup must remain outside the public repository. Ordinary server deployment is a separate decision and requires deployment compatibility checks; green CI alone is not production approval.
