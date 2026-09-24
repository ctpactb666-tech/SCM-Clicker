# Admin functional fix — 2026-09-23

- Settings panel now exposes only actual editable Clicker settings. Legacy/technical keys such as `mafia_config`, `assistant_*` and `achievement_config` no longer appear or get overwritten from the generic settings screen.
- Achievement save/delete now invalidates the settings cache immediately, so edits are visible immediately instead of appearing to revert/stay stale for up to 30 seconds.
- Task save validates title/kind/period and reports missing records cleanly.
- Task enable/disable now handles missing IDs safely and persists the boolean state reliably.
- Existing profile/menu performance fixes are retained.
