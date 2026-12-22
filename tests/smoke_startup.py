"""Offline startup smoke test. Run from a checkout; uses a temporary copy only."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHECK = r'''
import asyncio
import json
import sys
from pathlib import Path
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
            assert bot.get_cog('BatterCatches') is not None, 'Batter catch tracking missing'
            assert bot.get_cog('CatchTracker') is not None, 'Fielder tracking missing'
            retired = ('custom_image_commands', 'custom_embeds', 'noteam', 'fielderlines', 'batfds', 'potd', 'mvp')
            assert all('cogs.' + name not in bot.extensions for name in retired)
            removed = ('createimagecommand', 'addimagecommand', 'setimagecommand', 'editimagecommand',
                       'changeimagecommand', 'deleteimagecommand', 'removeimagecommand', 'listimagecommands',
                       'imagecommands', 'embedcreate', 'makeembed', 'createembed', 'embedpost', 'postembed',
                       'sendembed', 'embedlist', 'listembeds', 'embeddelete', 'deleteembed', 'noteam',
                       'stopnoteam', 'setnoteamrole', 'startteamroles', 'startallteamroles', 'stopteamroles',
                       'stopallteamroles', 'setceleb', 'resetceleb', 'previewlb', 'commitlb', 'recoverlb',
                       'auditbattingimpact', 'auditbatterimpact', 'audittbattingimpact', 'fixbatterimpact',
                       'fixallbatterimpact', 'correctbatterimpact', 'removerep', 'rescanlb', 'setbatterimpact',
                       'resetbatterimpact', 'potd', 'playeroftheday', 'randompotd', 'rpotd',
                       'randomplayeroftheday', 'setmvp')
            assert all(bot.get_command(name) is None for name in removed), 'Retired command still registered'
            assert all(bot.get_command(name) is not None for name in ('as', 'stats', 'lb', 'lbh', 'testlb', 'scanbatcatches', 'syncteamroles', 'setteamrole')), 'Required command missing'
            assert bot.get_command('premiumlb') is bot.get_command('lbh'), 'Premium leaderboard alias missing'
            assert bot.get_command('fdstats') is bot.get_command('fieldingstats') is not None, 'Fielding alias missing'
            assert bot.get_cog('BallTrack') is not None, 'Ball tracking cog missing'
            assert bot.get_cog('Predictions') is not None, 'Predictions cog missing'
            assert bot.get_cog('TournamentAdmin') is not None, 'Tournament automation cog missing'
            dashboard = bot.get_command('automation')
            assert dashboard is not None and bot.get_command('auto') is dashboard, 'Tournament dashboard alias missing'
            settings = bot.get_command('compsettings')
            assert settings is not None and all(bot.get_command(n) is settings for n in ('setranking', 'competitionsettings')), 'Competition settings aliases missing'
            assert bot.get_cog('Prefix') is not None and bot.get_cog('OwnerDM') is not None, 'Prefix/OwnerDM cog missing'
            assert all(bot.get_command(n) is not None for n in ('setprefix', 'prefix', 'serverstats')), 'Prefix/serverstats command missing'
            assert bot.prefix_store.get(None) == '+', 'Default prefix changed'
            if len(sys.argv) > 1:
                guild = module.discord.Object(id=module.GUILD_ID)
                registry = {
                    'prefix': sorted([
                        (command.qualified_name, sorted(command.aliases), command.cog_name,
                         list(command.clean_params), command.hidden)
                        for command in bot.walk_commands()
                    ]),
                    'slash_global': module._command_signature(bot.tree, None),
                    'slash_guild': module._command_signature(bot.tree, guild),
                    'persistent_components': sorted(
                        item.custom_id for view in bot.persistent_views
                        for item in view.children if item.custom_id is not None
                    ),
                }
                Path(sys.argv[1]).write_text(json.dumps(registry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            print(f'Loaded {len(bot.extensions)} extensions and {len(list(bot.walk_commands()))} commands')
    finally:
        bot.db.close()

asyncio.run(main())
'''

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registry', type=Path, help='Write a comparable offline command registry snapshot')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='googli-offline-') as tmp:
        dest = Path(tmp)
        shutil.copy2(ROOT/'bot.py', dest/'bot.py')
        shutil.copytree(ROOT/'cogs', dest/'cogs', ignore=shutil.ignore_patterns('*.db', '*.db-*', '*.sqlite*', '*.json', '.env*', '__pycache__'))
        env = {'PATH': os.environ.get('PATH',''), 'HOME': tmp, 'DISCORD_TOKEN': 'offline-smoke-test', 'GUILD_ID': '123456789', 'PYTHONUNBUFFERED': '1'}
        env.update({key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ})
        command = [sys.executable, '-c', CHECK]
        if args.registry:
            command.append(str(args.registry.resolve()))
        subprocess.run(command, cwd=dest, env=env, check=True, timeout=120)

if __name__ == '__main__':
    main()
