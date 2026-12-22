"""Server brand name: the text printed on picture cards (footers, headers, the server name on +lb / +stats, the auction).

`+brandname <text>` sets it for this server, `+brandname reset` removes it. Every picture the bot draws goes through
Pillow's ImageDraw.text, so one wrapper swaps "Googli Manager" and the server's own name for the brand while a command of
that server is being handled. The server is remembered in a ContextVar, which asyncio.to_thread copies into the worker thread.
"""
import contextvars
import json
import re
import threading
from pathlib import Path

import discord
from discord.ext import commands
from PIL import ImageDraw

from cogs.admin.utility import owner_or_whitelisted, is_bot_owner_id
from cogs.shared.paths import PROJECT_ROOT

STORE = PROJECT_ROOT / "brand_names.json"
_lock = threading.Lock()
_names = {}            # guild id (str) -> brand text
_guild = contextvars.ContextVar("brand_guild", default=None)   # (guild id, guild name) for the work in progress
_BOT = re.compile(r"googli\s+manager", re.I)


def _load():
    try:
        data = json.loads(STORE.read_text("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid brand store")
        with _lock:
            _names.clear()
            _names.update({str(k): v for k,v in data.items() if isinstance(v,str) and v.strip()})
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        import logging
        logging.getLogger(__name__).exception("Brand configuration could not be loaded")


def _save():
    with _lock:
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_names, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(STORE)


def use(guild_id, guild_name=None):
    """Mark which server the current command / render belongs to."""
    _guild.set((int(guild_id), guild_name or "") if guild_id else None)


def brand_of(guild_id):
    return _names.get(str(guild_id)) if guild_id else None


def display_brand(guild):
    return brand_of(getattr(guild, "id", None)) or getattr(guild, "name", None) or "Googli Manager"


def legacy_artwork(name):
    # This is a presentation choice only; never use a display name to infer data ownership.
    return " ".join(str(name or "").casefold().split()) == "kashmir titans"


def current_brand():
    cur = _guild.get()
    return (brand_of(cur[0]) or cur[1]) if cur else None


def brand_for_id(bot, guild_id):
    return brand_of(guild_id) or display_brand(bot.get_guild(guild_id))


def set_brand(guild_id, name):
    # Write the candidate before publishing it in memory; a failed save leaves the old state.
    with _lock:
        candidate = dict(_names)
        if name is None:
            candidate.pop(str(guild_id), None)
        else:
            candidate[str(guild_id)] = name
        tmp = STORE.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(candidate, f, ensure_ascii=False, indent=1)
            f.flush()
            import os
            os.fsync(f.fileno())
        tmp.replace(STORE)
        _names.clear()
        _names.update(candidate)


def apply(text):
    """Return `text` with the bot / server name replaced by the current server's brand (unchanged when none is set)."""
    cur = _guild.get()
    if not cur or not isinstance(text, str) or not text:
        return text
    brand = _names.get(str(cur[0])) or cur[1]
    if not brand:
        return text
    gname = (cur[1] or "").casefold()
    stripped = text.strip().casefold()
    if gname and stripped and stripped == gname:
        return brand.upper() if text.strip().isupper() else brand
    if _BOT.search(text):
        return _BOT.sub(lambda m: brand.upper() if m.group(0).isupper() else brand, text)
    if gname and gname in text.casefold():
        return re.sub(re.escape(cur[1]), lambda m: brand.upper() if m.group(0).isupper() else brand, text, flags=re.I)
    return text


_patched = False


def _patch():
    global _patched
    if _patched:
        return
    _patched = True
    original = ImageDraw.ImageDraw.text

    def text(self, xy, text, *args, **kwargs):
        return original(self, xy, apply(text), *args, **kwargs)

    ImageDraw.ImageDraw.text = text
    footer = discord.Embed.set_footer

    def set_footer(self, *, text=None, icon_url=None):
        return footer(self, text=apply(text) if text else text, icon_url=icon_url)

    discord.Embed.set_footer = set_footer


_load()
_patch()


class Brand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.add_check(self._remember_guild)

    async def _remember_guild(self, ctx):
        # Global check: runs inside the command's own task, so renders started by the command see the server.
        use(ctx.guild.id if ctx.guild else None, ctx.guild.name if ctx.guild else None)
        return True

    def cog_unload(self):
        self.bot.remove_check(self._remember_guild)

    async def _allowed(self, ctx):
        if is_bot_owner_id(self.bot, ctx.author.id) or ctx.author.guild_permissions.manage_guild:
            return True
        return await owner_or_whitelisted(ctx, "brandname")

    @commands.command(name="brandname", aliases=["setbrand", "brand"])
    @commands.guild_only()
    async def brandname(self, ctx, *, text: str = ""):
        """Set the name printed on the bot's pictures: `+brandname My League`, `+brandname reset`."""
        current = _names.get(str(ctx.guild.id))
        if not text.strip():
            return await ctx.send(f"Picture name: **{current}**" if current else f"Default brand: **{display_brand(ctx.guild)}**. Set one with `+brandname <name>`.")
        if not await self._allowed(ctx):
            return await ctx.send("You need Manage Server (or bot staff) to change this.")
        if text.strip().lower() in ("reset", "off", "default", "clear"):
            set_brand(ctx.guild.id, None)
            return await ctx.send(f"Brand reset to **{display_brand(ctx.guild)}**.", allowed_mentions=discord.AllowedMentions.none())
        name = " ".join(text.split())[:40]
        set_brand(ctx.guild.id, name)
        await ctx.send(f"Brand for this server is now **{name}**. `+brandname reset` undoes it.",
                       allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    from cogs.tournaments.competitions import Competitions
    await bot.add_cog(Brand(bot))
    await bot.add_cog(Competitions(bot))
