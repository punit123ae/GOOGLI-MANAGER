"""Per-server, per-competition settings (pure logic over sqlite: no Discord, no network).

Every setting is stored under ``(guild_id, competition)``, so changing one
competition can never affect another competition or another server.  The
ranking method keeps living in ``ranking_settings`` (see ``ranking.py``); this
module reads and writes it through the existing helpers so there is one source
of truth.

Defaults reproduce the behaviour the bot had before these settings existed:
win = 2 points, loss = 0, fielding/catch tracking enabled, and no scheduled
overs assumed.  Nothing is invented: ``scheduled_overs`` stays ``None`` until
staff set it, and anything that needs it then reports N/A.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import sqlite3
import time

from . import ranking

DEFAULT_WIN, DEFAULT_LOSS, DEFAULT_TIE, DEFAULT_NR = 2, 0, 1, 1
MAX_POINTS = 20
MAX_OVERS = 100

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
        return [
            f"Ranking: {ranking.METHODS[self.ranking][0]}",
            f"Fielding & catches: {'Enabled' if self.fielding_enabled else 'Disabled'}",
            f"Match format: {self.format_label()}",
            f"Points: {self.points_label()}",
        ]


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS competition_settings (
        guild_id INTEGER NOT NULL, competition TEXT NOT NULL,
        fielding_enabled INTEGER, match_format TEXT, scheduled_overs INTEGER,
        win_points INTEGER, loss_points INTEGER, tie_points INTEGER, nr_points INTEGER,
        updated_by INTEGER, updated_at REAL, PRIMARY KEY (guild_id, competition))""")


def _int_or(value, default):
    return default if value is None else int(value)


def get(db, guild_id, competition):
    """Effective settings; unset values fall back to the defaults above."""
    method = ranking.get_method(db, guild_id, competition)
    try:
        ensure(db)
        row = db.execute(
            "SELECT fielding_enabled,match_format,scheduled_overs,win_points,loss_points,tie_points,nr_points "
            "FROM competition_settings WHERE guild_id=? AND competition=?",
            (int(guild_id), competition)).fetchone()
    except sqlite3.Error:
        row = None
    if row is None:
        return CompetitionSettings(int(guild_id), competition, ranking=method)
    fielding, fmt, overs, win, loss, tie, nr = row
    return CompetitionSettings(
        int(guild_id), competition, ranking=method,
        fielding_enabled=True if fielding is None else bool(fielding),
        match_format=fmt, scheduled_overs=None if overs is None else int(overs),
        win_points=_int_or(win, DEFAULT_WIN), loss_points=_int_or(loss, DEFAULT_LOSS),
        tie_points=_int_or(tie, DEFAULT_TIE), nr_points=_int_or(nr, DEFAULT_NR))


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
    allowed = {"ranking", "fielding_enabled", "match_format", "scheduled_overs",
               "win_points", "loss_points", "tie_points", "nr_points"}
    unknown = set(changes) - allowed
    if unknown:
        raise SettingsError("Unknown setting: " + ", ".join(sorted(unknown)))
    new = validate(replace(get(db, guild_id, competition), **changes))
    if "ranking" in changes:
        ranking.set_method(db, guild_id, competition, new.ranking, user_id)
    ensure(db)
    with db:
        db.execute("""INSERT INTO competition_settings
            (guild_id,competition,fielding_enabled,match_format,scheduled_overs,
             win_points,loss_points,tie_points,nr_points,updated_by,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(guild_id,competition) DO UPDATE SET
              fielding_enabled=excluded.fielding_enabled, match_format=excluded.match_format,
              scheduled_overs=excluded.scheduled_overs, win_points=excluded.win_points,
              loss_points=excluded.loss_points, tie_points=excluded.tie_points,
              nr_points=excluded.nr_points, updated_by=excluded.updated_by,
              updated_at=excluded.updated_at""",
                   (int(guild_id), competition, int(new.fielding_enabled), new.match_format,
                    new.scheduled_overs, new.win_points, new.loss_points, new.tie_points,
                    new.nr_points, user_id, time.time()))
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
