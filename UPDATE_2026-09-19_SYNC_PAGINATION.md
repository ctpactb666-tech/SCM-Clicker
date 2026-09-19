# Update 2026-09-19

- Admin users now use server-side pagination (25 per page) and server-side search.
- Removed user notification UI, polling and notification API/code.
- Removed Events/Giveaway runtime code and admin/client JS.
- Removed legacy finance/payment/withdrawal API flow.
- Clicker-earned E (tap and auto-income) is written directly to SCM Party Bot PlusPoint balance; no admin withdrawal approval is required.
- Kept legacy `pending_sync_e` database column only for backward-compatible existing SQLite databases; it is no longer used as a withdrawal queue.
