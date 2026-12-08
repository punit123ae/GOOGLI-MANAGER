"""Offline startup smoke test. Run from a checkout; uses a temporary copy only."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHECK = r'''
import asyncio
from unittest.mock import AsyncMock
import aiohttp
import bot as module

async def main():
    bot = module.bot
    bot._sync_slash_commands = AsyncMock()
    bot.http.request = AsyncMock(side_effect=AssertionError('Discord network disabled during smoke test'))
    aiohttp.ClientSession._request = AsyncMock(side_effect=AssertionError('HTTP disabled during smoke test'))
    try:
        async with bot:
            await bot.setup_hook()
            assert bot.get_cog('BatterFieldingDropStats') is not None, 'Batter impact cog missing'
            assert bot.get_cog('BallTrack') is not None, 'Ball tracking cog missing'
            assert bot.get_cog('Predictions') is not None, 'Predictions cog missing'
            print(f'Loaded {len(bot.extensions)} extensions and {len(list(bot.walk_commands()))} commands')
    finally:
        bot.db.close()

asyncio.run(main())
'''

def main():
    with tempfile.TemporaryDirectory(prefix='googli-offline-') as tmp:
        dest = Path(tmp)
        shutil.copy2(ROOT/'bot.py', dest/'bot.py')
        shutil.copytree(ROOT/'cogs', dest/'cogs', ignore=shutil.ignore_patterns('*.db', '*.db-*', '*.sqlite*', '*.json', '.env*', '__pycache__'))
        env = {'PATH': os.environ.get('PATH',''), 'HOME': tmp, 'DISCORD_TOKEN': 'offline-smoke-test', 'GUILD_ID': '123456789', 'PYTHONUNBUFFERED': '1'}
        subprocess.run([sys.executable, '-c', CHECK], cwd=dest, env=env, check=True, timeout=120)

if __name__ == '__main__':
    main()
