"""Shared Hand Cricket catch parsing and per-guild member-name lookup."""
from __future__ import annotations

import re
import time

import discord

HANDCRICKET_BOT_ID = 753191385296928808
PENDING_TTL_SECONDS = 120


def message_text(message: discord.Message) -> str:
    parts = [message.content or ""]
    for embed in message.embeds:
        parts.extend((embed.title or "", embed.description or ""))
        for field in embed.fields:
            parts.extend((field.name or "", field.value or ""))
        # Hand Cricket puts "Match has ended." in the embed footer, which was never read before,
        # so the end of a match was never detected.
        footer = getattr(embed, "footer", None)
        parts.append(getattr(footer, "text", None) or "")
    return "\n".join(parts)


def _clean_discord_name(value: str) -> str:
    """Remove common Discord markdown wrappers around a displayed player name."""
    return re.sub(r"[`*_~]", "", value or "").strip().casefold()


def _compact_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _clean_discord_name(value))


# --- fast name lookup ---------------------------------------------------------
# find_member_id() used to read the whole member list on every call. It now keeps
# a per-server table of cleaned name -> member ids. The table is rebuilt only when
# members join / leave / rename (see the cog listeners) and, as a safety net, when a
# name is not found and the table is older than _NAME_INDEX_MAX_AGE seconds.
_NAME_INDEX_MAX_AGE = 30.0
_name_index: dict = {}  # guild_id -> {"exact": {...}, "compact": {...}, "built": monotonic}


def invalidate_name_index(guild_id=None):
    """Forget the cached table for one server (or all servers)."""
    if guild_id is None:
        _name_index.clear()
    else:
        _name_index.pop(int(guild_id), None)


def _build_name_index(guild: discord.Guild) -> dict:
    exact: dict = {}
    compact: dict = {}
    user_exact: dict = {}    # usernames only: unique per Discord account
    user_compact: dict = {}
    for member in guild.members:
        for raw in (member.name, member.display_name):
            exact.setdefault(_clean_discord_name(raw), set()).add(member.id)
            short = _compact_name(raw)
            if short:
                compact.setdefault(short, set()).add(member.id)
        user_exact.setdefault(_clean_discord_name(member.name), set()).add(member.id)
        short = _compact_name(member.name)
        if short:
            user_compact.setdefault(short, set()).add(member.id)
    index = {"exact": exact, "compact": compact, "user_exact": user_exact,
             "user_compact": user_compact, "built": time.monotonic()}
    _name_index[guild.id] = index
    return index


def _lookup_name(index: dict, key: str):
    # Hand Cricket prints usernames, which are unique, so try those first. This stops another
    # member's nickname that happens to equal the username from making the name look ambiguous.
    ids = index.get("user_exact", {}).get(key, ())
    if len(ids) == 1:
        return next(iter(ids))
    ids = index["exact"].get(key, ())
    if len(ids) == 1:
        return next(iter(ids))
    # Hand Cricket sometimes prints usernames without spaces/punctuation.
    # Use this fallback only when it identifies exactly one server member.
    short = _compact_name(key)
    if short:
        ids = index.get("user_compact", {}).get(short, ())
        if len(ids) == 1:
            return next(iter(ids))
    ids = index["compact"].get(short, ()) if short else ()
    return next(iter(ids)) if len(ids) == 1 else None


def find_member_id(guild: discord.Guild, name: str):
    key = _clean_discord_name(name).lstrip("@")
    index = _name_index.get(guild.id)
    if index is None:
        index = _build_name_index(guild)
    result = _lookup_name(index, key)
    if result is None and time.monotonic() - index["built"] > _NAME_INDEX_MAX_AGE:
        # Not found in an old table: members may have changed. Rebuild once and retry.
        index = _build_name_index(guild)
        result = _lookup_name(index, key)
    return result


def parse_opportunity(message: discord.Message):
    """Return the batter who would be out, not the fielder taking the catch."""
    text = message_text(message)
    if "CHANCE OF WICKET!" not in text.upper():
        return None

    # Format: "If @Fielder takes this catch, @Batter will be out!"
    # The first mention is the fielder; the second is the batter.
    match = re.search(
        r"takes\s+this\s+catch,\s*<@!?(\d+)>\s+will\s+be\s+out",
        text,
        re.IGNORECASE,
    )
    if match:
        return int(match.group(1)), None

    match = re.search(
        r"takes\s+this\s+catch,\s*@?([A-Za-z0-9_.-]{2,32})\s+will\s+be\s+out",
        text,
        re.IGNORECASE,
    )
    return (None, match.group(1).casefold()) if match else None
