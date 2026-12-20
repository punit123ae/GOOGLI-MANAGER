"""Ranking methods for points tables (pure logic: no Discord, no network).

Methods
-------
tiebreak  The existing system: points, then (for planner tournaments) the
          staff-confirmed tie-break order; legacy tables use wins then name.
rpwr      Runs Per Wicket Ratio, applied only after points.
nrr       Net Run Rate: listed in the UI but *not implemented*; it can never be
          saved or used.

RPWR
----
    RPWR = (runs scored / wickets lost) / (runs conceded / wickets taken)

Always computed from **cumulative** totals (never an average of per-match
ratios). Exact arithmetic (``fractions.Fraction``) is used for ordering and
equality; values are rounded to three decimals only for display.

Statistics come from the raw per-player rows of a match (the existing
``player_match_stats`` columns), per team:

* runs scored   = sum of ``runs`` of the team's batters
* wickets lost  = batters with ``balls_faced > 0`` and ``not_out == 0``
* runs conceded = sum of ``runs_conceded`` of the team's bowlers
* wickets taken = sum of ``wickets`` of the team's bowlers

Raw statistics do not record extras that are not charged to a bowler, so those
are not invented. A match is *valid* for a team only if both teams were
identified, and each side has batting (balls faced) and bowling (balls bowled)
data.

Zero conventions (documented, never invented data)
--------------------------------------------------
* ``wickets lost`` or ``wickets taken`` equal to 0 is treated as 1 in the
  divisor, the usual "not out" convention of a batting/bowling average.
* ``runs conceded`` equal to 0 makes the denominator 0: RPWR is infinite when
  the team scored runs (shown as ``MAX`` and ranked above every finite value),
  and undefined (unavailable) when it also scored none.
* No valid matches, or any played match lacking valid statistics, makes RPWR
  *unavailable* (``None``, shown as ``N/A``); it is never guessed.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
import sqlite3

TIEBREAK, RPWR, NRR = "tiebreak", "rpwr", "nrr"
METHODS = {
    TIEBREAK: ("Tie Breakers", "Existing points table and tie-break system", True),
    RPWR: ("RPWR", "Runs Per Wicket Ratio after points", True),
    NRR: ("NRR", "Net Run Rate (Coming Soon)", False),
}
SELECTABLE = tuple(k for k, v in METHODS.items() if v[2])
INF = float("inf")


class RankingError(ValueError):
    pass


def normalize(method):
    """Stored/unknown values fall back to the existing system."""
    return method if method in SELECTABLE else TIEBREAK


def require_selectable(method):
    if method == NRR:
        raise RankingError("NRR (Net Run Rate) is coming soon and cannot be selected yet.")
    if method not in SELECTABLE:
        raise RankingError("Choose Tie Breakers or RPWR.")
    return method


def ratio(runs_scored, wickets_lost, runs_conceded, wickets_taken):
    """Exact RPWR from cumulative totals: Fraction, ``INF`` or ``None`` (unavailable)."""
    values = (runs_scored, wickets_lost, runs_conceded, wickets_taken)
    if any(v is None or int(v) != v or v < 0 for v in values):
        return None
    rs, wl, rc, wt = (int(v) for v in values)
    batting = Fraction(rs, max(wl, 1))
    bowling = Fraction(rc, max(wt, 1))
    if bowling == 0:
        return INF if batting > 0 else None
    return batting / bowling


def display(value, places=3):
    """Three-decimal text (half-up) for display only; the ordering uses exact values."""
    if value is None:
        return "N/A"
    if value == INF:
        return "MAX"
    exact = Decimal(value.numerator) / Decimal(value.denominator)
    return str(exact.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))


def sort_key(value):
    """Ascending key: unavailable < any value < infinite."""
    if value is None:
        return (0, 0)
    return (1, value)


# ----------------------------------------------------------------- match data

def match_totals(rows, team_of):
    """Per-team totals of one match, or ``None`` when the match is not valid.

    ``rows`` are (user_id, runs, balls_faced, runs_conceded, balls_bowled,
    wickets, not_out). ``team_of(user_id)`` returns the team or ``None``.
    Any unattributable player or a team without batting or bowling data makes
    the whole match invalid, because partial totals would misstate RPWR.
    """
    teams = {}
    for uid, runs, faced, conceded, bowled, wickets, not_out in rows:
        team = team_of(uid)
        if team is None:
            return None
        t = teams.setdefault(team, {"rs": 0, "wl": 0, "rc": 0, "wt": 0, "faced": 0, "bowled": 0})
        t["rs"] += int(runs)
        t["faced"] += int(faced)
        t["wl"] += 1 if int(faced) > 0 and not int(not_out) else 0
        t["rc"] += int(conceded)
        t["bowled"] += int(bowled)
        t["wt"] += int(wickets)
    if len(teams) != 2 or any(t["faced"] <= 0 or t["bowled"] <= 0 for t in teams.values()):
        return None
    return {name: {k: t[k] for k in ("rs", "wl", "rc", "wt")} for name, t in teams.items()}


def accumulate(matches):
    """Cumulative totals per team from ``[{team: totals}, ...]`` (one dict per match)."""
    total = {}
    for match in matches:
        for team, t in match.items():
            acc = total.setdefault(team, {"rs": 0, "wl": 0, "rc": 0, "wt": 0, "matches": 0})
            for k in ("rs", "wl", "rc", "wt"):
                acc[k] += t[k]
            acc["matches"] += 1
    return total


def team_value(acc, played):
    """RPWR for one team, or ``None`` unless every played match has valid statistics."""
    if not acc or played <= 0 or acc["matches"] != played:
        return None
    return ratio(acc["rs"], acc["wl"], acc["rc"], acc["wt"])


# ------------------------------------------------------------ legacy statistics

def _key(name):
    return " ".join(str(name).split()).casefold()


def legacy_team_totals(db, guild_id, competition):
    """Cumulative totals per team (key = normalised name) for one server and competition.

    Only imports of *this* guild and *this* competition are read. An import
    counts once: the same source message is unique, and an identical re-posted
    set of player rows is ignored. Players with no saved team snapshot make the
    import unusable (never guessed from current rosters).
    """
    try:
        imports = db.execute(
            "SELECT source_message_id FROM stats_imports WHERE guild_id=? "
            "AND COALESCE(competition,'MAIN TOURNAMENT')=? ORDER BY source_message_id",
            (int(guild_id), competition)).fetchall()
    except sqlite3.Error:
        return {}
    matches, seen = [], set()
    for (source,) in imports:
        try:
            rows = [tuple(int(v) for v in r) for r in db.execute(
                "SELECT user_id,runs,balls_faced,runs_conceded,balls_bowled,wickets,not_out "
                "FROM player_match_stats WHERE source_message_id=? ORDER BY user_id", (source,))]
            teams = {int(u): str(t) for u, t in db.execute(
                "SELECT user_id,team_name FROM match_teams WHERE source_message_id=?", (source,))}
        except sqlite3.Error:
            continue
        if not rows:
            continue
        signature = tuple(rows)
        if signature in seen:
            continue
        totals = match_totals(rows, lambda uid: teams.get(int(uid)))
        if totals is None:
            continue
        seen.add(signature)
        matches.append({_key(name): t for name, t in totals.items()})
    return accumulate(matches)


# ------------------------------------------------------------------- settings

def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ranking_settings (
        guild_id INTEGER NOT NULL, competition TEXT NOT NULL, method TEXT NOT NULL,
        updated_by INTEGER, updated_at REAL, PRIMARY KEY (guild_id, competition))""")


def get_method(db, guild_id, competition):
    try:
        ensure(db)
        row = db.execute("SELECT method FROM ranking_settings WHERE guild_id=? AND competition=?",
                         (int(guild_id), competition)).fetchone()
    except sqlite3.Error:
        return TIEBREAK
    return normalize(row[0]) if row else TIEBREAK


def set_method(db, guild_id, competition, method, user_id=None):
    import time
    require_selectable(method)
    ensure(db)
    with db:
        db.execute("""INSERT INTO ranking_settings(guild_id,competition,method,updated_by,updated_at)
            VALUES(?,?,?,?,?) ON CONFLICT(guild_id,competition) DO UPDATE SET
            method=excluded.method,updated_by=excluded.updated_by,updated_at=excluded.updated_at""",
                   (int(guild_id), competition, method, user_id, time.time()))
