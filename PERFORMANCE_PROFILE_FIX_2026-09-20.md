# Profile/menu latency fix — 2026-09-20

Changes made after auditing the production archive:

- Added a 120-second cache for Telegram `getChatMember` subscription checks. Previously every `/profile` / `👤 Профиль` call could wait for a Telegram network round trip.
- Removed `last_tab_msgs_<user_id>` UI-state writes from PostgreSQL. Last tab message IDs are now kept in process memory; this removes a PostgreSQL SELECT/COMMIT from ordinary menu navigation. Persistence is unnecessary for ephemeral Telegram message IDs.
- Removed a duplicate second-profile SELECT from `build_profile_view()`.
- Removed an unused active user-collection SELECT from the profile path because creation of user diamond collections is disabled and the result did not affect the UI.
- Preserved existing E balance semantics: `PlusPoint` in the main bot PostgreSQL remains the source used by the profile.
- Verified Python sources with `python -m compileall`.
- Verified that the previously fatal `ensureAudio` startup reference is absent from active JS; only the explanatory comment remains.

Expected effect: repeat profile/menu opens avoid the Telegram membership network call and no longer write navigation state to PostgreSQL. This specifically targets the latency visible in Bothost update-duration logs.
