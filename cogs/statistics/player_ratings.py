"""Authoritative player ratings from one player's recorded competition data."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PlayerRating:
    batting: int | None
    bowling: int | None
    fielding: int | None
    overall: int | None
    role: str


def label(value):
    """All official displays use whole points and an em dash for missing evidence."""
    return "—" if value is None else str(round(value))


def _scale(value, anchors):
    if value <= anchors[0][0]:
        return anchors[0][1]
    for (floor, low), (ceiling, high) in zip(anchors, anchors[1:]):
        if value <= ceiling:
            return low + (high - low) * (value - floor) / (ceiling - floor)
    return anchors[-1][1]


def _shrink(score, evidence, prior_size):
    return (45 * prior_size + score * evidence) / (prior_size + evidence)


def rate_player(rows, caught=0, dropped=0, *, fielding_enabled=True):
    """Rate recorded batting, bowling and catch outcomes without changing the raw rows."""
    batted = [row for row in rows if row["balls_faced"] > 0 or row["runs"] > 0]
    bowled = [row for row in rows if row["balls_bowled"] > 0]
    bat = bowl = field = None
    bat_sample = bowl_sample = 0.0
    if batted:
        innings = len(batted)
        runs = sum(row["runs"] for row in batted)
        balls = sum(row["balls_faced"] for row in batted)
        output = _scale(runs / innings, ((0, 0), (20, 44), (45, 76), (75, 100)))
        strike_rate = _scale(runs * 100 / balls, ((0, 0), (110, 35), (185, 67), (280, 100))) if balls else output
        consistency = sum(row["runs"] >= 20 for row in batted) / innings * 100
        bat_sample = min(innings, max(balls, innings) / 12)
        bat = _shrink(.60 * output + .25 * strike_rate + .15 * consistency, bat_sample, 5)

    if bowled:
        spells = len(bowled)
        balls = sum(row["balls_bowled"] for row in bowled)
        wickets = sum(row["wickets"] for row in bowled)
        runs = sum(row["runs_conceded"] for row in bowled)
        strike_power = _scale(12 * wickets / balls, ((0, 0), (.5, 36), (1.1, 66), (2, 100)))
        economy = _scale(6 * runs / balls, ((7, 100), (14, 68), (20, 35), (30, 0)))
        consistency = sum(row["wickets"] > 0 for row in bowled) / spells * 100
        bowl_sample = min(spells, balls / 12)
        bowl = _shrink(.55 * strike_power + .30 * economy + .15 * consistency, bowl_sample, 5)

    chances = caught + dropped
    if fielding_enabled and chances > 0:
        conversion = _scale(caught / chances, ((0, 0), (.60, 50), (.80, 76), (1, 100)))
        field = _shrink(conversion, chances, 8)

    if bat is not None and bowl is not None:
        primary, secondary = sorted((bat, bowl), reverse=True)
        support = min(1, min(bat_sample, bowl_sample) / 5)
        core = primary + .24 * support * (secondary - primary)
    else:
        core = bat if bat is not None else bowl
    overall = field if core is None else core if field is None else .85 * core + .15 * field

    if bat is None and bowl is None:
        role = "FIELDER" if field is not None else "UNRATED"
    elif bat is not None and bowl is not None and min(bat_sample, bowl_sample) >= 2 and abs(bat - bowl) <= 16:
        role = "ALL-ROUNDER"
    else:
        role = "BATTER" if bowl is None or (bat is not None and bat >= bowl) else "BOWLER"
    return PlayerRating(*(round(value) if value is not None else None for value in (bat, bowl, field, overall)), role)
