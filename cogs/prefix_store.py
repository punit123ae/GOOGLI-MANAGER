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
        return None, "Give me the new prefix, for example `+setprefix !`."
    if len(prefix) > MAX_LENGTH:
        return None, f"A prefix can be at most {MAX_LENGTH} characters."
    if any(ch.isspace() for ch in prefix):
        return None, "A prefix cannot contain spaces."
    if any(ch in _FORBIDDEN for ch in prefix):
        return None, "A prefix cannot contain `<`, `>`, `@`, `#`, a backtick or a backslash."
    if prefix.isalnum():
        return None, "Use at least one symbol (like `!`, `?`, `.` or `g!`) so normal chat is not read as commands."
    return prefix, ""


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
        if prefix == DEFAULT_PREFIX:
            self.db.execute("DELETE FROM guild_prefixes WHERE guild_id=?", (guild_id,))
            self._cache.pop(guild_id, None)
        else:
            self.db.execute("INSERT INTO guild_prefixes (guild_id, prefix) VALUES (?, ?) "
                            "ON CONFLICT(guild_id) DO UPDATE SET prefix=excluded.prefix", (guild_id, prefix))
            self._cache[guild_id] = prefix
        self.db.commit()
