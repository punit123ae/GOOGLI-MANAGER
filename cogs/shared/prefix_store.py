"""Per-server command prefix (no Discord imports, so it can be tested on its own).

Every server starts with "+". Staff can change it; the old prefix then stops working. Mentioning the bot
(`@Googli Manager stats`) always works, so a wrong prefix can never lock a server out.
"""
from __future__ import annotations

DEFAULT_PREFIX = "+"
MAX_LENGTH = 5
_FORBIDDEN = set("<>@#`\\")


def validate(prefix: str) -> tuple[str | None, str]:
    """Return (clean prefix, "") when usable, or (None, why not)."""
    prefix = (prefix or "").strip()
    if not prefix:
        return None, "**Missing prefix.** Enter the new prefix after the command. Example: `+setprefix !`."
    if len(prefix) > MAX_LENGTH:
        return None, f"Your prefix must be **{MAX_LENGTH} characters or fewer**."
    if any(ch.isspace() for ch in prefix):
        return None, "Spaces are not allowed in a prefix. Try something like `!` or `g!`."
    if any(ch in _FORBIDDEN for ch in prefix):
        return None, "**Invalid prefix.** Avoid `<`, `>`, `@`, `#`, backticks and backslashes."
    if prefix.isalnum():
        return None, "Include at least one symbol so ordinary chat is not treated as a command. For example: `!`, `?`, `.` or `g!`."
    return prefix, ""


def prefix_for(source, guild=None) -> str:
    """Return the configured prefix for a context, interaction, or bot + guild."""
    if guild is None:
        guild = getattr(source, "guild", None)
    store = getattr(source, "prefix_store", None)
    if store is None:
        bot = getattr(source, "bot", None) or getattr(source, "client", None)
        store = getattr(bot, "prefix_store", None)
    if store is not None and guild is not None:
        value = store.get(guild.id)
        if isinstance(value, str) and value:
            return value
    return DEFAULT_PREFIX


class PrefixStore:
    """Small cache in front of one table, so reading the prefix on every message costs no database work."""

    def __init__(self, db):
        self.db = db
        self.db.execute("CREATE TABLE IF NOT EXISTS guild_prefixes (guild_id INTEGER PRIMARY KEY, prefix TEXT NOT NULL)")
        self.db.commit()
        self._cache = {int(r[0]): r[1] for r in self.db.execute("SELECT guild_id, prefix FROM guild_prefixes")}

    def get(self, guild_id) -> str:
        if guild_id is None:
            return DEFAULT_PREFIX
        return self._cache.get(int(guild_id), DEFAULT_PREFIX)

    def set(self, guild_id, prefix: str) -> None:
        guild_id = int(guild_id)
        try:
            if prefix == DEFAULT_PREFIX:
                self.db.execute("DELETE FROM guild_prefixes WHERE guild_id=?", (guild_id,))
            else:
                self.db.execute("INSERT INTO guild_prefixes (guild_id, prefix) VALUES (?, ?) "
                                "ON CONFLICT(guild_id) DO UPDATE SET prefix=excluded.prefix", (guild_id, prefix))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        if prefix == DEFAULT_PREFIX:
            self._cache.pop(guild_id, None)
        else:
            self._cache[guild_id] = prefix
