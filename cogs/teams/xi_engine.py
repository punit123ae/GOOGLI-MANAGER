"""Playing XI selection and contextual form from recorded player profiles.

Official skill and overall ratings come from statistics.player_ratings.
The comparison pool remains useful for recent form and tactical styles.
"""
import math
from bisect import bisect_left, bisect_right

from cogs.statistics.player_ratings import rate_player

PRIOR = 45.0
TRUST_K = 1.5                 # matches at which a player's own numbers count for half
RECENT = 5                    # matches that count as "recent form"
MIN_BALLS_TO_BOWL = 6          # a player who has bowled less than one over is not treated as a bowler


# --------------------------------------------------------------------------- profiles

def profile(uid, rows, caught, dropped, totals_fn, fantasy_fn, fielding=True):
    """One player's numbers from his match rows (dicts with runs, balls_faced, ...).

    fielding=False (the competition has catches switched off): catches and drops are left out of
    this report and its ratings. The recorded history itself is not touched.
    """
    if not fielding:
        caught = dropped = 0
    rating = rate_player(rows, caught, dropped, fielding_enabled=fielding)
    t = totals_fn(rows)
    matches = len({r["mid"] for r in rows})
    batted = [r for r in rows if r["balls_faced"] > 0]
    wickets = int(t["wickets"])
    chances = caught + dropped
    ordered = sorted(rows, key=lambda r: r["mid"])            # match ids grow with time
    recent = ordered[-RECENT:]
    rt = totals_fn(recent)
    r_batted = [r for r in recent if r["balls_faced"] > 0]
    trend = [float(fantasy_fn([r])) for r in recent]          # fantasy points of each of the last matches
    return {
        "rating": rating, "r_matches": len(recent), "trend": trend,
        "r_rpm": rt["runs"] / len(recent) if r_batted else None,
        "r_avg": float(rt["bat_avg"]) if r_batted else None,
        "r_wpm": rt["wickets"] / len(recent) if rt["balls_bowled"] >= MIN_BALLS_TO_BOWL else None,
        "r_econ": float(rt["economy"]) if rt["balls_bowled"] >= MIN_BALLS_TO_BOWL else None,
        "r_fpm": sum(trend) / len(trend) if trend else None,
        "uid": uid, "matches": matches,
        "bat_inn": len(batted), "runs": int(t["runs"]), "balls_faced": int(t["balls_faced"]),
        "bat_avg": float(t["bat_avg"]) if batted else None,
        "strike_rate": float(t["strike_rate"]) if t["balls_faced"] else None,
        "wickets": wickets, "balls_bowled": int(t["balls_bowled"]), "conceded": int(t["runs_conceded"]),
        "economy": float(t["economy"]) if t["balls_bowled"] >= MIN_BALLS_TO_BOWL else None,
        "bowl_avg": float(t["bowl_avg"]) if wickets else None,
        "bowl_sr": float(t["bowl_sr"]) if wickets else None,
        "catches": int(caught), "drops": int(dropped), "fielding": bool(fielding),
        "catch_eff": caught / chances * 100 if chances else None,
        "fantasy": float(fantasy_fn(rows)) + caught * 5 - dropped * 10 if (rows or chances) else 0.0,
    }


def _metrics(p):
    m = max(p["matches"], 1)
    return {
        "bat_avg": p["bat_avg"], "runs": p["runs"] if p["bat_inn"] else None,
        "rpm": p["runs"] / m if p["bat_inn"] else None, "sr": p["strike_rate"],
        "wickets": p["wickets"] if p["balls_bowled"] >= MIN_BALLS_TO_BOWL else None,
        "wpm": p["wickets"] / m if p["balls_bowled"] >= MIN_BALLS_TO_BOWL else None,
        "bowl_avg": p["bowl_avg"], "bowl_sr": p["bowl_sr"], "economy": p["economy"],
        "catches": p["catches"], "cpm": p["catches"] / m, "eff": p["catch_eff"],
        "fantasy": p["fantasy"], "matches": p["matches"],
        "r_rpm": p.get("r_rpm"), "r_avg": p.get("r_avg"), "r_wpm": p.get("r_wpm"),
        "r_econ": p.get("r_econ"), "r_fpm": p.get("r_fpm"),
    }


class Pool:
    """Sorted value lists of every player in the server, to turn a number into a percentile."""

    def __init__(self, profiles):
        self.lists = {}
        for p in profiles:
            if not p["matches"]:
                continue
            for key, value in _metrics(p).items():
                if value is not None:
                    self.lists.setdefault(key, []).append(value)
        for values in self.lists.values():
            values.sort()

    def pct(self, key, value, higher=True):
        """0-100: how many players this value beats (ties count half). None for no value."""
        if value is None:
            return None
        values = self.lists.get(key)
        if not values:
            return 50.0
        below, upto = bisect_left(values, value), bisect_right(values, value)
        score = (below + (upto - below) / 2) / len(values) * 100
        return score if higher else 100 - score

    def score(self, key, value, higher=True):
        """60% rank in the server + 40% size of the number between the 10th and 95th percentile."""
        if value is None:
            return None
        rank = self.pct(key, value, higher)
        values = self.lists.get(key)
        if not values or len(values) < 4:
            return rank
        lo = values[int(0.10 * (len(values) - 1))]
        hi = values[int(0.95 * (len(values) - 1))]
        if hi <= lo:
            return rank
        size = max(0.0, min(1.0, (value - lo) / (hi - lo))) * 100
        return 0.6 * rank + 0.4 * (size if higher else 100 - size)


def display(x):
    """Internal 0-100 score -> the rating shown. Median 62, top end ~96, weak players around 40."""
    if x is None:
        return None
    if x >= 50:
        return 62.0 + 37.0 * (1 - math.exp(-(x - 50.0) / 22.0))
    return max(8.0, 62.0 - (50.0 - x) * 1.05)


def rate(p, pool):
    """Expose official ratings alongside server-relative form and tactical indicators."""
    m = _metrics(p)
    rating = p["rating"]
    trust = p["matches"] / (p["matches"] + TRUST_K)
    recent_trust = p["r_matches"] / (p["r_matches"] + 2)
    fantasy = PRIOR + ((pool.score("fantasy", m["fantasy"]) or 0) - PRIOR) * trust if p["matches"] else 20.0
    form = PRIOR + ((pool.score("r_fpm", m["r_fpm"]) or 0) - PRIOR) * recent_trust if p["r_matches"] else 20.0
    role = {"BATTER": "Batsman", "BOWLER": "Bowler", "ALL-ROUNDER": "All-Rounder",
            "FIELDER": "Fielder", "UNRATED": "Unrated"}[rating.role]

    # how he plays: a batter with a high strike rate attacks, a low one anchors the innings;
    # a bowler with a low bowling strike rate takes wickets, a low economy holds runs back
    sr_pct = pool.pct("sr", m["sr"]) if m["sr"] is not None else 50.0
    wk_pct = pool.pct("bowl_sr", m["bowl_sr"], higher=False) if m["bowl_sr"] is not None else 30.0
    eco_pct = pool.pct("economy", m["economy"], higher=False) if m["economy"] is not None else 50.0
    style = "Aggressor" if sr_pct >= 58 else ("Anchor" if sr_pct <= 42 else "Balanced")
    bstyle = "Strike bowler" if wk_pct - eco_pct >= 12 else ("Economical" if eco_pct - wk_pct >= 12 else "Balanced")
    # form_delta stays on the internal scale: +/-12 means clearly hot / cold
    p.update(sr_pct=round(sr_pct, 1), wk_pct=round(wk_pct, 1), eco_pct=round(eco_pct, 1),
             style=style, bstyle=bstyle, form_delta=round(form - fantasy, 1))
    p.update(bat=rating.batting, bowl=rating.bowling, field=rating.fielding,
             form=round(display(form), 1), fantasy_rating=round(display(fantasy), 1),
             value=rating.overall, role=role)
    return p


# --------------------------------------------------------------------------- selection

def _can_bat(p):
    return p["role"] in ("Batsman", "All-Rounder")


def _can_bowl(p):
    return p["role"] in ("Bowler", "All-Rounder")


def build(profiles, pool, size=11, captain=None, vice=None):
    """Return {"xi": [...in batting order], "subs": [...], "bench": [...], "size", "strength"}.

    Each entry is the profile dict plus: role, label ("Opener", "Middle Order", "All-Rounder",
    "Bowler"), order (batting position, 1-based, XI only), tag ("C" / "VC" / None), cover (subs).
    """
    people = [rate(dict(p), pool) for p in profiles]
    size = max(1, min(size, len(people)))
    ranked = sorted(people, key=lambda p: (-(p["value"] or 0), -p["matches"], p["uid"]))
    chosen = ranked[:size]
    rest = [p for p in ranked if p not in chosen]

    if captain is not None and all(p["uid"] != captain for p in chosen):   # the captain plays
        leader = next((p for p in rest if p["uid"] == captain), None)
        if leader is not None and chosen:
            out = min((p for p in chosen if p["uid"] != vice), key=lambda p: p["value"] or 0, default=chosen[-1])
            chosen[chosen.index(out)] = leader
            rest = [p for p in rest if p is not leader] + [out]

    need = max(2, round(size * 0.4))
    for ok, other_ok in ((_can_bowl, _can_bat), (_can_bat, _can_bowl)):
        while sum(1 for p in chosen if ok(p)) < need:
            candidate = next((p for p in rest if ok(p)), None)
            if candidate is None:
                break
            keep_other = sum(1 for p in chosen if other_ok(p))
            victims = [p for p in chosen
                       if not ok(p) and p["uid"] != captain
                       and not (other_ok(p) and keep_other - 1 < need)]
            if not victims:
                break
            out = min(victims, key=lambda p: p["value"] or 0)
            chosen[chosen.index(out)] = candidate
            rest = [p for p in rest if p is not candidate] + [out]
    rest.sort(key=lambda p: (-(p["value"] or 0), -p["matches"], p["uid"]))

    order = batting_order(chosen)
    for number, p in enumerate(order, 1):
        p["order"] = number
        if p["role"] == "All-Rounder":
            p["label"] = "All-Rounder"
        elif p["role"] == "Bowler":
            p["label"] = "Bowler"
        elif p["role"] == "Batsman":
            p["label"] = "Opener" if number <= 2 else "Middle Order"
        else:
            p["label"] = p["role"]
        p["tag"] = "C" if p["uid"] == captain else ("VC" if p["uid"] == vice else None)
    attack = bowling_order(chosen)

    subs, bench = rest[:min(4, len(rest))], rest[min(4, len(rest)):]
    for p in rest:
        p["label"] = p["role"]
        p["tag"] = "C" if p["uid"] == captain else ("VC" if p["uid"] == vice else None)
    for p in subs:   # which XI player he would replace: the weakest one with the same job
        same = [q for q in order if q["role"] == p["role"]] or order
        p["cover"] = min(same, key=lambda q: q["value"] or 0)["uid"] if same else None

    return {"xi": order, "subs": subs, "bench": bench, "size": size, "strength": strength(order),
            "bowl_order": attack}


def batting_order(chosen):
    """The XI in batting order, balanced so the innings has both a steady and an attacking hand.

    Openers: the pair with the best batting AND the biggest difference in strike rate (one who
    anchors, one who attacks). After that each next batter is the best one left who differs in
    style from the man before him, so low and high strike rates alternate instead of bunching.
    Bowlers who can't bat come last.
    """
    from itertools import combinations
    batters = [p for p in chosen if _can_bat(p)]
    tail = sorted((p for p in chosen if not _can_bat(p)), key=lambda p: -(p["bat"] or 0))
    if len(batters) < 2:
        return batters + tail
    top = sorted(batters, key=lambda p: -p["bat"])[:5]
    pair = max(combinations(top, 2),
               key=lambda ab: ab[0]["bat"] + ab[1]["bat"] + 0.35 * abs(ab[0]["sr_pct"] - ab[1]["sr_pct"]))
    pair = sorted(pair, key=lambda p: (p["sr_pct"], -p["bat"]))           # the anchor faces the first ball
    order, left = list(pair), [p for p in batters if p not in pair]
    while left:
        prev = order[-1]
        nxt = max(left, key=lambda p: p["bat"] + 0.25 * abs(p["sr_pct"] - prev["sr_pct"]))
        order.append(nxt)
        left.remove(nxt)
    return order + tail


def bowling_order(chosen):
    """The attack in the order it would be used: opening pair, middle overs, death.

    Opening: the best two bowlers who differ in kind (one takes wickets, one is economical).
    Death: the most economical of the rest. Everyone else bowls the middle overs.
    Each entry gets "spell" ("Opening" / "Middle" / "Death") and "bowl_pos" (1-based).
    """
    from itertools import combinations
    bowlers = sorted((p for p in chosen if p["bowl"] is not None), key=lambda p: -p["bowl"])[:6]
    if not bowlers:
        return []
    kind = lambda p: p["wk_pct"] - p["eco_pct"]                         # + takes wickets, - holds runs
    if len(bowlers) >= 2:
        opening = max(combinations(bowlers[:4], 2),
                      key=lambda ab: ab[0]["bowl"] + ab[1]["bowl"] + 0.3 * abs(kind(ab[0]) - kind(ab[1])))
        opening = sorted(opening, key=lambda p: -p["bowl"])
    else:
        opening = (bowlers[0],)
    rest = [p for p in bowlers if p not in opening]
    death = max(rest, key=lambda p: (p["eco_pct"], p["bowl"])) if len(rest) >= 2 else None
    middle = sorted((p for p in rest if p is not death), key=lambda p: -p["bowl"])
    plan = [(p, "Opening") for p in opening] + [(p, "Middle") for p in middle] + ([(death, "Death")] if death else [])
    out = []
    for number, (p, spell) in enumerate(plan, 1):
        p["spell"], p["bowl_pos"] = spell, number
        out.append(p)
    return out


def strength(xi):
    """Category strengths of an XI (0-100) for comparing two sides."""
    if not xi:
        return {"batting": 0.0, "bowling": 0.0, "allround": 0.0, "fielding": 0.0, "depth": 0.0, "overall": 0.0,
                "form": 0.0}
    bats = sorted((p["bat"] for p in xi if p["bat"] is not None), reverse=True)[:6]
    bowls = sorted((p["bowl"] for p in xi if p["bowl"] is not None), reverse=True)[:5]
    ars = [min(p["bat"], p["bowl"]) for p in xi if p["role"] == "All-Rounder"]
    depth = sorted((p["value"] or 0 for p in xi))
    fields = [p["field"] for p in xi if p["field"] is not None]
    out = {
        "batting": sum(bats) / len(bats) if bats else 0.0,
        "bowling": sum(bowls) / len(bowls) if bowls else 0.0,
        "allround": sum(ars) / len(ars) if ars else 0.0,
        "fielding": sum(fields) / len(fields) if fields else None,
        # depth is how good the weakest half is: a side that only works with its stars rates low here
        "depth": sum(depth[: max(1, len(depth) // 2)]) / max(1, len(depth) // 2),
        "overall": sum(depth) / len(xi),
        "form": sum(p["form"] for p in xi) / len(xi),
    }
    return {k: None if v is None else round(v, 1) for k, v in out.items()}
