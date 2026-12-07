"""Keeps the bot alive when a proxy in front of Discord answers 429 "Too Many Requests".

discord.py handles Discord's own rate limits itself, but a proxy's 429 (for example "Your token is rate-limited by ...")
is raised straight into the command. This wrapper waits and retries such requests a few times, and spaces requests out a
little so a busy auction (many bids a second) stays under the proxy's limit.
"""
import asyncio
import logging
import time

import discord
from discord.ext import commands

log = logging.getLogger(__name__)
_MIN_GAP = 0.08          # seconds between two API requests of this bot
_state = {"next": 0.0, "lock": None, "patched": False}


def _patch():
    if _state["patched"]:
        return
    _state["patched"] = True
    original = discord.http.HTTPClient.request

    async def request(self, route, *, files=None, form=None, **kwargs):
        if _state["lock"] is None:
            _state["lock"] = asyncio.Lock()
        async with _state["lock"]:
            now = time.monotonic()
            wait = _state["next"] - now
            _state["next"] = max(now, _state["next"]) + _MIN_GAP
        if wait > 0:
            await asyncio.sleep(wait)
        for attempt in range(4):
            try:
                return await original(self, route, files=files, form=form, **kwargs)
            except discord.HTTPException as exc:
                if exc.status != 429 or attempt == 3:
                    raise
                delay = 1.5 * (attempt + 1)
                log.warning("429 from the API/proxy, retrying in %.1fs (%s)", delay, getattr(route, "url", ""))
                await asyncio.sleep(delay)
                for f in files or ():
                    try:
                        f.reset(seek=True)
                    except Exception:
                        pass

    discord.http.HTTPClient.request = request


_patch()


async def setup(bot: commands.Bot):
    pass
