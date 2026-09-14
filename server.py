"""Compatibility entrypoint for Bothost.

The canonical production entrypoint is bot.py. Keeping this launcher tiny
prevents server.py from drifting away from bot.py and accidentally starting a
version without the SCM Clicker web/API service.
"""
import asyncio
from bot import main

if __name__ == '__main__':
    asyncio.run(main())
