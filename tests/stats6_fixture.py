"""Synthetic player rows for Design 6 renderer tests."""
from types import SimpleNamespace

from tests.teaminfo_fixture import png


def rows(n=12, *, bat=True, bowl=True):
    out = []
    for i in range(n):
        out.append({
            "source_message_id": 1000 + i,
            "runs": (12 + i * 7) % 96 + (101 if i == 3 else 0) if bat else 0,
            "balls_faced": 10 + i * 2 if bat else 0,
            "not_out": 1 if i % 4 == 0 and bat else 0,
            "runs_conceded": 20 + i * 3 if bowl else 0,
            "balls_bowled": 12 + (i % 3) * 6 if bowl else 0,
            "wickets": (i % 5) + (3 if i == 6 else 0) if bowl else 0,
        })
    return out


def recent(n=10, rows_=None):
    src = list(reversed(rows_ or rows(n)))[:n]
    return [{"opponent": f"Team Number {i}", **{k: r[k] for k in ("runs", "balls_faced", "not_out", "wickets", "runs_conceded", "balls_bowled")}}
            for i, r in enumerate(src)]


def member(name="ujjxyz"):
    return SimpleNamespace(id=7, name=name, display_name=name, guild=None)


AVATAR = png((256, 256), (200, 60, 80, 255), "round")
