# Deferred account recovery work

Decision: 2026-12-07. Continue independent SCM Bot Server work; defer production-snapshot rehearsal and recovery activation.

- Restore the supplied combined backup privately into isolated PostgreSQL and SQLite copies.
- Apply schema migrations and verify real account transfers, balances, ownership and cross-store outboxes.
- Complete audited release of write barriers and recovered-account activation.
- Keep recovery requests disabled and do not expose production transfer/finalization until release gates pass.
- Never upload private backups to the public repository.

Synthetic CI success does not establish production snapshot compatibility. Resume these tasks before enabling account migration in production.
