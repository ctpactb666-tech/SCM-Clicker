# SCM Mafia v43 — UI / gameplay fixes

- Maximum room size is now 10 players (minimum 6).
- Game table uses the selected room artwork directly; the old full-room mockup overlay is removed.
- Player seats show the real Telegram avatar when available, seat number, name, live/dead state, bot badge, and the local player's role.
- The large separate role card is not shown during the game.
- Chat is opened/closed from the bottom Chat button instead of always occupying the screen.
- Players opens a compact live player list; Rules opens the existing rules modal.
- Only the bottom Push-to-Talk microphone remains. Microphone permission is requested only on the first actual microphone activation; the MediaStream is retained for later press/release actions.
- Mafia victory requires a strict majority over all other surviving factions; equality does not end the game.
- Existing bot and presence logic is retained.
