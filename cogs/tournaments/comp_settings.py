"""Per-server, per-competition settings (pure logic over sqlite: no Discord, no network).

Every setting is stored under ``(guild_id, competition)``, so changing one
competition can never affect another competition or another server.  The
ranking method keeps living in ``ranking_settings`` (see ``ranking.py``); this
module reads and writes it through the existing helpers so there is one source
of truth.

Defaults for the settings editor and standings:
win = 2 points, loss = 0, fielding/catch tracking enabled, and no scheduled
overs assumed.  Nothing is invented: ``scheduled_overs`` stays ``None`` until
staff set it, and anything that needs it then reports N/A.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import time

from cogs.standings import ranking
from cogs.shared.prefix_store import prefix_for

DEFAULT_WIN, DEFAULT_LOSS, DEFAULT_TIE, DEFAULT_NR = 2, 0, 1, 1
MAX_POINTS = 20
MAX_OVERS = 100
ADMIN_MESSAGE = "**Competition setup required**\nRun `+compsettings`, select this competition, configure its settings and press **Save**."
MEMBER_MESSAGE = "**Competition setup required**\nAsk a server administrator to run `+compsettings` and save the settings for this competition."

# (label, win, loss, tie, no result): dropdown presets for the settings command.
POINT_PRESETS = {
    "2-0-1-1": ("Win 2 · Loss 0 · Tie/NR 1", 2, 0, 1, 1),
    "3-0-1-1": ("Win 3 · Loss 0 · Tie/NR 1", 3, 0, 1, 1),
    "4-0-2-2": ("Win 4 · Loss 0 · Tie/NR 2", 4, 0, 2, 2),
    "2-0-0-0": ("Win 2 · Loss 0 · Tie/NR 0", 2, 0, 0, 0),
    "2-1-1-1": ("Win 2 · Loss 1 · Tie/NR 1", 2, 1, 1, 1),
    "1-0-0-0": ("Win 1 · Loss 0 · Tie/NR 0", 1, 0, 0, 0),
}
OVERS_PRESETS = (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 50)


class SettingsError(ValueError):
    pass


class NotConfigured(SettingsError):
    pass


def can_configure(bot, guild, member):
    from cogs.admin.utility import is_real_bot_owner
    permissions = getattr(member, "guild_permissions", None)
    return bool(member is not None and guild is not None and (
        getattr(guild, "owner_id", None) == member.id
        or getattr(permissions, "administrator", False) or getattr(permissions, "manage_guild", False)
        or is_real_bot_owner(bot if hasattr(bot, "get_cog") else None, member.id)
    ))


def setup_message(bot, guild, member):
    message = ADMIN_MESSAGE if can_configure(bot, guild, member) else MEMBER_MESSAGE
    return message.replace("`+compsettings`", f"`{prefix_for(bot, guild)}compsettings`")


@dataclass(frozen=True)
class CompetitionSettings:
    guild_id: int
    competition: str
    ranking: str = ranking.TIEBREAK
    fielding_enabled: bool = True
    match_format: str | None = None
    scheduled_overs: int | None = None
    win_points: int = DEFAULT_WIN
    loss_points: int = DEFAULT_LOSS
    tie_points: int = DEFAULT_TIE
    nr_points: int = DEFAULT_NR
    configured: bool = False
    revision: float = 0.0

    def points(self, wins, losses, ties=0, no_results=0):
        """Table points from W/L/T/NR counts using this competition's scheme."""
        return (int(wins) * self.win_points + int(losses) * self.loss_points
                + int(ties) * self.tie_points + int(no_results) * self.nr_points)

    @property
    def scheduled_balls(self):
        return None if self.scheduled_overs is None else self.scheduled_overs * ranking.BALLS_PER_OVER

    @property
    def points_key(self):
        return f"{self.win_points}-{self.loss_points}-{self.tie_points}-{self.nr_points}"

    def format_label(self):
        if self.scheduled_overs is None:
            return "Not set"
        return f"{self.match_format or 'T' + str(self.scheduled_overs)} · {self.scheduled_overs} overs"

    def points_label(self):
        return (f"Win {self.win_points} · Loss {self.loss_points} · "
                f"Tie {self.tie_points} · NR {self.nr_points}")

    def summary_lines(self):
        method = "TBS (Tie Breakers)" if self.ranking == ranking.TIEBREAK else ranking.METHODS[self.ranking][0]
        return [
            f"Ranking: {method}",
            f"Fielding & catches: {'Enabled' if self.fielding_enabled else 'Disabled'}",
            f"Match format: {self.format_label()}",
            f"Points: {self.points_label()}",
        ]


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS competition_settings (
        guild_id INTEGER NOT NULL, competition TEXT NOT NULL,
        fielding_enabled INTEGER, match_format TEXT, scheduled_overs INTEGER,
        win_points INTEGER, loss_points INTEGER, tie_points INTEGER, nr_points INTEGER,
        updated_by INTEGER, updated_at REAL, configured INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, competition))""")
    if not any(column[1] == "configured" for column in db.execute("PRAGMA table_info(competition_settings)")):
        db.execute("ALTER TABLE competition_settings ADD COLUMN configured INTEGER NOT NULL DEFAULT 0")


def _int_or(value, default):
    return default if value is None else int(value)


def get(db, guild_id, competition):
    """Effective settings; unset values fall back to the defaults above."""
    method = ranking.get_method(db, guild_id, competition)
    ensure(db)
    row = db.execute(
        "SELECT fielding_enabled,match_format,scheduled_overs,win_points,loss_points,tie_points,nr_points,configured,updated_at "
        "FROM competition_settings WHERE guild_id=? AND competition=?",
        (int(guild_id), competition)).fetchone()
    if row is None:
        return CompetitionSettings(int(guild_id), competition, ranking=method)
    fielding, fmt, overs, win, loss, tie, nr, configured, revision = row
    return CompetitionSettings(
        int(guild_id), competition, ranking=method,
        fielding_enabled=True if fielding is None else bool(fielding),
        match_format=fmt, scheduled_overs=None if overs is None else int(overs),
        win_points=_int_or(win, DEFAULT_WIN), loss_points=_int_or(loss, DEFAULT_LOSS),
        tie_points=_int_or(tie, DEFAULT_TIE), nr_points=_int_or(nr, DEFAULT_NR),
        configured=bool(configured), revision=revision or 0.0)


def require(db, guild_id, competition):
    settings = get(db, guild_id, competition)
    if not settings.configured:
        raise NotConfigured(ADMIN_MESSAGE)
    return settings


def fielding_enabled(db, guild_id, competition):
    return get(db, guild_id, competition).fielding_enabled


def validate(settings):
    for name in ("win_points", "loss_points", "tie_points", "nr_points"):
        value = getattr(settings, name)
        if type(value) is not int or not 0 <= value <= MAX_POINTS:
            raise SettingsError(f"Points must be whole numbers from 0 to {MAX_POINTS}.")
    if settings.win_points < 1 or settings.win_points <= settings.loss_points:
        raise SettingsError("A win must be worth more than a loss (and at least 1 point).")
    if settings.scheduled_overs is not None and (
            type(settings.scheduled_overs) is not int or not 1 <= settings.scheduled_overs <= MAX_OVERS):
        raise SettingsError(f"Scheduled overs must be 1 to {MAX_OVERS}.")
    ranking.require_selectable(settings.ranking)
    return settings


def update(db, guild_id, competition, user_id=None, **changes):
    """Change some settings of ONE competition of ONE server; returns the new settings.

    Only the given fields change.  ``scheduled_overs`` may be ``None`` to clear it.
    """
    return _save(db, guild_id, competition, user_id, changes)


def confirm(db, guild_id, competition, user_id=None, **changes):
    """Completion is explicit. A legacy row or a partial edit cannot complete setup."""
    settings = get(db, guild_id, competition)
    if not settings.configured and not {"ranking", "fielding_enabled"} <= changes.keys():
        raise SettingsError("Select both a ranking method and catches ON or OFF before saving.")
    return _save(db, guild_id, competition, user_id, changes, confirmed=True)


def _save(db, guild_id, competition, user_id, changes, *, confirmed=False):
    allowed = {"ranking", "fielding_enabled", "match_format", "scheduled_overs",
               "win_points", "loss_points", "tie_points", "nr_points"}
    unknown = set(changes) - allowed
    if unknown:
        raise SettingsError("Unknown setting: " + ", ".join(sorted(unknown)))
    if "fielding_enabled" in changes and type(changes["fielding_enabled"]) is not bool:
        raise SettingsError("Select catches ON or OFF.")
    current = get(db, guild_id, competition)
    new = validate(replace(current, configured=confirmed or current.configured, revision=time.time(), **changes))
    ensure(db)
    with db:
        if "ranking" in changes:
            ranking.write_method(db, guild_id, competition, new.ranking, user_id)
        db.execute("""INSERT INTO competition_settings
            (guild_id,competition,fielding_enabled,match_format,scheduled_overs,
             win_points,loss_points,tie_points,nr_points,updated_by,updated_at,configured)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(guild_id,competition) DO UPDATE SET
              fielding_enabled=excluded.fielding_enabled, match_format=excluded.match_format,
              scheduled_overs=excluded.scheduled_overs, win_points=excluded.win_points,
              loss_points=excluded.loss_points, tie_points=excluded.tie_points,
              nr_points=excluded.nr_points, updated_by=excluded.updated_by,
              updated_at=excluded.updated_at, configured=excluded.configured""",
                   (int(guild_id), competition, int(new.fielding_enabled), new.match_format,
                    new.scheduled_overs, new.win_points, new.loss_points, new.tie_points,
                    new.nr_points, user_id, new.revision, int(new.configured)))
    return new


def set_format(db, guild_id, competition, overs, user_id=None):
    """Preset match format: ``overs`` of ``None`` clears it."""
    if overs is None:
        return update(db, guild_id, competition, user_id, match_format=None, scheduled_overs=None)
    return update(db, guild_id, competition, user_id, match_format=f"T{int(overs)}",
                  scheduled_overs=int(overs))


def set_points_preset(db, guild_id, competition, key, user_id=None):
    if key not in POINT_PRESETS:
        raise SettingsError("Unknown points preset.")
    _, win, loss, tie, nr = POINT_PRESETS[key]
    return update(db, guild_id, competition, user_id,
                  win_points=win, loss_points=loss, tie_points=tie, nr_points=nr)
