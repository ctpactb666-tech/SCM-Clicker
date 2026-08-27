# SCM Party Bot — approved working build

## Frontend status
- Replaced the obsolete static Clicker prototype with a single API-backed frontend.
- User Clicker follows the approved reference composition: player header, E balance, energy, detailed E coin, tap area, bonus/tasks actions, auto-income block, and five-item user navigation.
- Admin is a separate protected mode and is never inserted into the user five-item navigation.
- Removed `localStorage` game state from the frontend.
- User actions call the server API: click, upgrades, daily bonus, E transfer, gifts, favorites, rating, events, tasks, chat and notifications.
- Admin screens call protected server API endpoints for dashboard, users, Gift Engine, achievements, events, notifications, finance, Security Core and settings.

## Verification
- Python syntax: passed (`python -m py_compile *.py`)
- JavaScript syntax: passed (`node --check`)
- HTML parsing: passed
- API smoke test: passed for health, me, click, upgrades, gifts and protected admin endpoints.
- No `localStorage` references remain in `index.html`.

## Important
The visual target is the approved reference in `docs/approved/01_clicker_approved.jpg`. The approved reference is treated as a design reference only; balances and progress are server data.

## V4 — 2026-08-27
- User bottom navigation restored to approved five tabs only: Игра / Улучшения / Профиль / Подарки / Рейтинг.
- Admin removed from bottom navigation.
- User/Admin switching is top-only for administrators.
- Approved coin SVG is embedded inline in `index.html` to prevent broken-image failures in Acode/local preview.
- No `localStorage` usage in the user game client.
- JavaScript syntax check passed.

## V7 — 2026-08-27 — Telegram Mini App layout correction
- Kept V6 server/API integration and approved inline E-coin; no return to the old static/localStorage prototype.
- User home was reduced to the actual game screen: player header, server balance, energy, detailed E coin, tap animation, floating `+E`, `ТАПАЙ!`, auto-income and the approved five bottom tabs.
- Bonus/tasks/chat/dashboard blocks are no longer stacked underneath the game screen as one endless page; secondary screens remain separate views.
- Removed the duplicate internal mobile navigation; exactly one fixed user bottom navigation is used.
- Added a mobile admin navigation directly below the top bar. The top `User / Admin` switch remains the only mode switch; admin bottom navigation is hidden.
- Fixed active state for all five user tabs.
- Mobile layout is optimized for Telegram Mini App dimensions and avoids the previous duplicated/scrolling menu behavior.
- Validation: Python syntax, JavaScript syntax and HTML parsing passed; `localStorage` remains absent from the frontend.
## V8 — 2026-08-27 — final Mini App navigation pass
- Added the agreed top `💬 Чат` button; it switches to a dedicated SCM Chat screen instead of opening a modal.
- Chat loads server messages from `/api/chat`, supports sending messages, and Enter-to-send.
- Top chat button receives an active state while the chat screen is open.
- Tightened mobile game composition so the main clicker is compact and the game controls do not become an unnecessary long stacked page.
- Re-checked Python syntax, JavaScript syntax, HTML parsing, endpoint routing and the authenticated development smoke path for me/upgrades/gifts/rating/achievements/notifications/chat/tasks/click.
- `localStorage` and `sessionStorage` remain absent from the frontend.

## V8.1 — mobile admin navigation
- Replaced the always-open mobile admin tab strip with a floating burger button.
- Burger opens a compact admin drawer with all approved admin sections and labels.
- Selecting a section closes the drawer and opens the selected admin page.
- User bottom navigation remains hidden while in Admin mode, avoiding duplicated navigation.
- Desktop sidebar remains unchanged.

## V7 — 2026-08-27

- Unified E-balance source with SCM Party Bot `plus_points` ledger and bot room settings.
- Unified root/admin/moderator role detection with bot `dynamic_admin_ids`.
- Fixed Clicker admin E adjustments to write to the shared ledger.
- Added role-aware Clicker Chat and moderator deletion/anti-spam.
- Removed static +1 E labels around the coin and expose real current tap reward.
