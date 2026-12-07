"""Lightweight API pacing without retry storms.

discord.py already handles Discord's native route/global rate limits. This guard only
paces outbound requests; proxy-originated 429s are surfaced once rather than retried
in a loop that can prolong the proxy's rate-limit window.
"""
import asyncio
import time

import discord
from discord.ext import commands

_MIN_GAP = 0.16
_state = {"next": 0.0, "lock": None, "patched": False}


def _paced(original, space_out=True):
    async def request(*args, **kwargs):
        if space_out:
            if _state["lock"] is None:
                _state["lock"] = asyncio.Lock()
            async with _state["lock"]:
                now = time.monotonic()
                wait = _state["next"] - now
                _state["next"] = max(now, _state["next"]) + _MIN_GAP
            if wait > 0:
                await asyncio.sleep(wait)
        # Deliberately no custom retry loop. Native Discord rate limits are handled
        # by discord.py; a proxy 429 is raised once and can be handled at the call site.
        return await original(*args, **kwargs)
    return request


def _patch():
    if _state["patched"]:
        return
    _state["patched"] = True
    discord.http.HTTPClient.request = _paced(discord.http.HTTPClient.request, True)
    try:
        from discord.webhook.async_ import AsyncWebhookAdapter
        AsyncWebhookAdapter.request = _paced(AsyncWebhookAdapter.request, False)
    except (ImportError, AttributeError):
        pass


_patch()


async def setup(bot: commands.Bot):
    pass
