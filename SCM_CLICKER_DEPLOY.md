# SCM Clicker — real bot/database integration

## What changed
The approved Mini App is no longer a demo-only frontend.

- Telegram WebApp `initData` is verified on the server with the bot token.
- The server uses the existing SCM Party database as the source of truth for Telegram identity, game nickname and game tag.
- Clicker balances, energy, XP, level and E-Cash are stored server-side.
- Clicks are processed server-side and written to `clicker_transactions`.
- E-point transfers are server-side and atomic from the application's database transaction.
- Premium gifts are server-side and create a notification for the recipient.
- Leaderboard, notifications and admin dashboard read the server database.
- The API runs in the same Python process as the bot.

## GitHub + Bothost
You can keep `index.html` on GitHub Pages. The bot's WebApp URL is still `MINIAPP_URL`.
Set `MINIAPP_API_URL` in Bothost to the **public HTTPS URL that reaches this running Python service**.
The bot automatically adds `?api=...` to the Mini App URL.

Example:
- `MINIAPP_URL=https://ctpactb666-tech.github.io/SCM_Party_bot/`
- `MINIAPP_API_URL=https://YOUR-PUBLIC-BOTHOST-HOST`

If Bothost exposes the app on a different public URL/port, use that exact HTTPS URL. Do not put a localhost/private address here.

## Run
The existing bot entrypoint remains `server.py` / `bot.py` according to the current Bothost configuration. The API is started by `server.py` on `SCM_API_PORT` (default `8080`).

For a deployment that starts `bot.py` instead of `server.py`, switch the entrypoint to `server.py` so the API starts together with the bot.

## Security
Do not put `BOT_TOKEN` into GitHub. Keep it in Bothost environment variables.
The API does not accept a client-supplied Telegram user ID as authentication. It only trusts a verified Telegram WebApp `initData` signature.
