"""Offline strict-startup check. Run only in a disposable source checkout."""
import asyncio
import pathlib
import sys
from unittest.mock import patch, AsyncMock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


async def main():
    # A synthetic token is sufficient to construct the client. No login or gateway.
    # Block real socket connections even if a cog unexpectedly tries to use the network.
    with patch('socket.socket.connect', side_effect=RuntimeError('Network disabled in offline startup check')):
        import bot as app
        async with app.bot:
            app.bot._sync_slash_commands = AsyncMock()
            await app.bot.setup_hook()  # fail fast; do not skip any extension
            loaded = sorted(app.bot.extensions)
            print('Loaded extensions:', ', '.join(loaded))
            # Test the missing extension against the actual registered command table first.
            if 'cogs.batfds' not in app.bot.extensions:
                await app.bot.load_extension('cogs.batfds')
            for command in app.bot.walk_commands():
                if command.parent is None:
                    assert app.bot.get_command(command.name) is command, command.name
                    for alias in command.aliases:
                        assert app.bot.get_command(alias) is command, alias
                else:
                    for name in [command.name, *command.aliases]:
                        assert command.parent.get_command(name) is command, command.qualified_name
            print('Cog registration and alias lookup passed, including batfds.')


if __name__ == '__main__':
    asyncio.run(main())
