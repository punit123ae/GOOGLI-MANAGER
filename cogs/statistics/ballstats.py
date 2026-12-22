"""Analysis of a tracked match (numbers only; the pictures are drawn by ballstats_image), built only from the verified ball log (`ballparse.analyse`). Pure functions, no Discord.

Every function takes `result` (what `analyse` returns) and works on result["balls"], result["afks"], result["events"].
Balls known only from the timeline (no batter / bowler) count in team totals but cannot be given to a player; each
function reports how many there were so a number is never presented as more complete than it is.
"""
BALLS_PER_OVER = 6


def overs_text(balls):
    return f"{balls // BALLS_PER_OVER}.{balls % BALLS_PER_OVER}"


def over_ball(ball):
    """1-based ball number as over.ball of the ball being bowled: 1 -> 1.1, 7 -> 2.1."""
    return f"{(ball - 1) // BALLS_PER_OVER + 1}.{(ball - 1) % BALLS_PER_OVER + 1}"


def _rate(num, den, scale=1.0):
    return (num * scale / den) if den else 0.0


def _innings_order(balls):
    order = []
    for b in balls:
        if b["innings"] not in order:
            order.append(b["innings"])
    return order


def _declared(result, innings):
    return [e for e in result["events"] if e["kind"] == "declared_out" and e.get("role") == "batter" and e["innings"] == innings]


def _retired(result, innings):
    return [e for e in result["events"] if e["kind"] == "retire" and e.get("role") == "batter" and e["innings"] == innings]


# --------------------------------------------------------------------------------------------------------- over by over
def over_table(result):
    """Per innings: [{over, runs, wickets, total, wk_total, bowlers, balls, rate}] and the chase info for the second innings."""
    cards = {}
    first_total = None
    for innings in _innings_order(result["balls"]):
        rows = [b for b in result["balls"] if b["innings"] == innings]
        overs, total, wk = [], 0, 0
        for start in range(0, len(rows), BALLS_PER_OVER):
            chunk = rows[start:start + BALLS_PER_OVER]
            r = sum(b["runs"] or 0 for b in chunk)
            w = sum(1 for b in chunk if b["wicket"])
            total += r
            wk += w
            bowlers = []
            for b in chunk:
                if b["bowler"] and b["bowler"] not in bowlers:
                    bowlers.append(b["bowler"])
            overs.append({"over": start // BALLS_PER_OVER + 1, "runs": r, "wickets": w, "total": total, "wk_total": wk,
                          "balls": len(chunk), "bowlers": bowlers, "rate": _rate(total, start + len(chunk), BALLS_PER_OVER)})
        declared = len(_declared(result, innings))      # declared out after 6 AFK: a team wicket with no ball
        entry = {"innings": innings, "overs": overs, "total": total, "wickets": wk + declared, "declared": declared, "balls": len(rows)}
        if first_total is None:
            first_total = total
        else:
            entry["target"] = first_total + 1
            entry["need"] = max(0, first_total + 1 - total)
            entry["won_chase"] = total > first_total
        cards[innings] = entry
    return list(cards.values())


# -------------------------------------------------------------------------------------------------------------- matchups
def matchups(result):
    """[{batter, bowler, balls, runs, outs, dots, sr}] sorted by balls."""
    pairs = {}
    for b in result["balls"]:
        if not b.get("striker") or not b.get("bowler"):
            continue
        key = (b["striker"], b["bowler"])
        p = pairs.setdefault(key, {"batter": key[0], "bowler": key[1], "balls": 0, "runs": 0, "outs": 0, "dots": 0})
        p["balls"] += 1
        p["runs"] += b["bat_runs"] or 0
        p["outs"] += 1 if b["wicket"] else 0
        p["dots"] += 1 if not b["runs"] and not b["wicket"] else 0
    rows = sorted(pairs.values(), key=lambda p: (-p["balls"], -p["runs"]))
    for p in rows:
        p["sr"] = _rate(p["runs"], p["balls"], 100)
    return rows


# --------------------------------------------------------------------------------------------------------------- moments
# ------------------------------------------------------------------------------------------------------------ AFK impact
def afk_impact(result):
    """Per innings: AFK notices, retires, declared outs, and the estimated time lost (the game waits 30 s each time)."""
    out = []
    innings_list = _innings_order(result["balls"]) or sorted({a["innings"] for a in result["afks"] if a.get("innings")})
    for innings in innings_list:
        notices = [a for a in result["afks"] if a.get("innings") == innings]
        by_player = {}
        for a in notices:
            by_player[a["name"]] = by_player.get(a["name"], 0) + 1
        roles = {}
        for a in notices:
            roles[(a["name"], a["role"] or "?")] = roles.get((a["name"], a["role"] or "?"), 0) + 1
        out.append({"innings": innings, "notices": len(notices),
                    "retired_batters": len([e for e in _retired(result, innings)]),
                    "retired_bowlers": len([e for e in result["events"] if e["kind"] == "retire" and e.get("role") == "bowler"
                                            and e["innings"] == innings]),
                    "declared_out": len(_declared(result, innings)),
                    "seconds_lost": 30 * len(notices),
                    "worst": sorted(by_player.items(), key=lambda kv: -kv[1])[:3],
                    "players": sorted(({"name": n, "role": r, "count": c} for (n, r), c in roles.items()),
                                      key=lambda p: -p["count"])})
    return out


def team_names(result, rosters):
    """{innings: team name}: the roster that holds most of that innings' batters. rosters: [{"team", "players"}] from the lobby."""
    out = {}
    for innings in _innings_order(result["balls"]):
        names = {b["striker"].lower() for b in result["balls"] if b["innings"] == innings and b.get("striker")}
        best, score = None, 0
        for r in rosters or []:
            hit = len(names & {p.lower() for p in r["players"]})
            if hit > score:
                best, score = r["team"], hit
        if best:
            out[innings] = best
    return out


def moment_stats(result):
    """Per innings: dots, boundaries, bonus balls, best / quietest full over, longest dot run, wicket streak, biggest ball."""
    tables = {t["innings"]: t for t in over_table(result)}
    out = []
    for innings in _innings_order(result["balls"]):
        rows = [b for b in result["balls"] if b["innings"] == innings]
        named = [b for b in rows if b.get("striker")]
        dots = sum(1 for b in rows if not b["runs"] and not b["wicket"])
        fours = sum(1 for b in named if not b["bonus"] and b["bat_runs"] == 4)
        sixes = sum(1 for b in named if not b["bonus"] and b["bat_runs"] == 6)
        bonus = sum(1 for b in named if b["bonus"])
        run = best_run = best_end = wk_run = best_wk = best_wk_end = 0
        for b in rows:
            run = run + 1 if not b["runs"] and not b["wicket"] else 0
            if run > best_run:
                best_run, best_end = run, b["ball"]
            wk_run = wk_run + 1 if b["wicket"] else 0
            if wk_run > best_wk:
                best_wk, best_wk_end = wk_run, b["ball"]
        full = [o for o in tables[innings]["overs"] if o["balls"] == BALLS_PER_OVER]
        bats, bowls = {}, {}
        for b in named:
            r = bats.setdefault(b["striker"], [0, 0])
            r[0] += b["bat_runs"] or 0
            r[1] += 1
            if b.get("bowler"):
                w = bowls.setdefault(b["bowler"], [0, 0, 0])      # wickets, runs conceded, balls
                w[0] += 1 if b["wicket"] else 0
                w[1] += b["bowler_runs"] or 0
                w[2] += 1
        top_bat = max(bats.items(), key=lambda kv: (kv[1][0], -kv[1][1]), default=None)
        top_bowl = max(bowls.items(), key=lambda kv: (kv[1][0], -kv[1][1], kv[1][2]), default=None)
        parts = partnerships(result, innings)
        out.append({"innings": innings, "balls": len(rows), "runs": tables[innings]["total"], "wickets": tables[innings]["wickets"],
                    "dots": dots, "dot_pct": _rate(dots, len(rows), 100), "fours": fours, "sixes": sixes, "bonus": bonus,
                    "boundary_runs": 4 * fours + 6 * sixes,
                    "best_over": max(full, key=lambda o: o["runs"]) if full else None,
                    "quiet_over": min(full, key=lambda o: (o["runs"], -o["wickets"])) if len(full) > 1 else None,
                    "dot_run": (best_run, best_end) if best_run >= 2 else None,
                    "wicket_run": (best_wk, best_wk_end) if best_wk >= 2 else None,
                    "partnership": max(parts, key=lambda p: (p["runs"], -p["balls"]), default=None),
                    "top_batter": ({"name": top_bat[0], "runs": top_bat[1][0], "balls": top_bat[1][1],
                                    "sr": _rate(top_bat[1][0], top_bat[1][1], 100)} if top_bat else None),
                    "top_bowler": ({"name": top_bowl[0], "wickets": top_bowl[1][0], "runs": top_bowl[1][1], "balls": top_bowl[1][2]}
                                   if top_bowl else None)})
    return out


def partnerships(result, innings):
    """Runs and balls between wickets: [{names, runs, balls, start}] for one innings."""
    rows = [b for b in result["balls"] if b["innings"] == innings]
    out, cur = [], None
    for b in rows:
        if cur is None:
            cur = {"names": [], "runs": 0, "balls": 0, "start": b["ball"]}
        for name in (b.get("striker"), b.get("non_striker")):
            if name and name not in cur["names"]:
                cur["names"].append(name)
        cur["runs"] += b["runs"] or 0
        cur["balls"] += 1
        if b["wicket"]:
            out.append(cur)
            cur = None
    if cur:
        out.append(cur)
    return out


OUTCOMES = ["0", "1", "2", "3", "4", "5", "6", "W"]


def _outcome(b, role):
    return "W" if b["wicket"] else str(min(6, b["bat_runs"] or 0))


def usage(result, role):
    """How often each number was used. role "bat": the batters of each innings; "bowl": the bowlers of each innings (what they
    conceded: a wicket when the numbers matched, otherwise the batter's number). Percentages are for the renderer to compute."""
    out = []
    for innings in _innings_order(result["balls"]):
        rows = [b for b in result["balls"] if b["innings"] == innings]
        named = [b for b in rows if b.get("striker") and b.get("bowler")]
        key = "striker" if role == "bat" else "bowler"
        players, order = {}, []
        total = {k: 0 for k in OUTCOMES}
        for b in named:
            p = players.setdefault(b[key], {"name": b[key], "balls": 0, "counts": {k: 0 for k in OUTCOMES}})
            if b[key] not in order:
                order.append(b[key])
            o = _outcome(b, role)
            p["counts"][o] += 1
            p["balls"] += 1
            total[o] += 1
        out.append({"innings": innings, "role": role, "balls": len(named), "counts": total,
                    "players": sorted((players[n] for n in order), key=lambda p: -p["balls"]),
                    "unattributed": len(rows) - len(named)})
    return out


def worm(result):
    """Cumulative runs by ball for each innings, with the wicket positions and (for the chase) the target."""
    out, first = [], None
    for innings in _innings_order(result["balls"]):
        rows = [b for b in result["balls"] if b["innings"] == innings]
        total, pts, wk = 0, [(0, 0)], []
        for i, b in enumerate(rows, 1):
            total += b["runs"] or 0
            pts.append((i, total))
            if b["wicket"]:
                wk.append((i, total))
        entry = {"innings": innings, "points": pts, "wickets": wk, "total": total, "balls": len(rows)}
        if first is None:
            first = total
        else:
            entry["target"] = first + 1
        out.append(entry)
    return out


def matchups_combined(results):
    """Matchups over several matches at once: [{batter, bowler, balls, runs, outs, dots, sr, matches}]."""
    pairs = {}
    for r in results:
        for p in matchups(r):
            q = pairs.setdefault((p["batter"], p["bowler"]), {"batter": p["batter"], "bowler": p["bowler"], "balls": 0, "runs": 0,
                                                              "outs": 0, "dots": 0, "matches": 0})
            q["balls"] += p["balls"]
            q["runs"] += p["runs"]
            q["outs"] += p["outs"]
            q["dots"] += p["dots"]
            q["matches"] += 1
    rows = sorted(pairs.values(), key=lambda p: (-p["balls"], -p["runs"]))
    for p in rows:
        p["sr"] = _rate(p["runs"], p["balls"], 100)
    return rows


# ------------------------------------------------------------------------------------------------------- careers / tops
def career(results):
    """Totals per player over many matches: {key: record}. A player is keyed by Discord id when the balls have one, else by name."""
    people = {}

    def rec(name, uid):
        key = str(uid) if uid else (name or "?").casefold()
        r = people.get(key)
        if r is None:
            r = people[key] = {"key": key, "id": uid, "name": name, "matches": 0, "innings_bat": 0, "innings_bowl": 0,
                               "runs": 0, "balls": 0, "fours": 0, "sixes": 0, "dots": 0, "outs": 0, "best": 0,
                               "b_balls": 0, "b_runs": 0, "b_wkts": 0, "b_dots": 0, "best_bowl": None,
                               "bat_counts": {k: 0 for k in OUTCOMES}, "bowl_counts": {k: 0 for k in OUTCOMES}, "afk": 0, "_m": set()}
        if uid and not r["id"]:
            r["id"] = uid
        r["name"] = name or r["name"]
        return r

    for mi, result in enumerate(results):
        for innings in _innings_order(result["balls"]):
            bat_inn, bowl_inn = {}, {}
            for b in result["balls"]:
                if b["innings"] != innings or not b.get("striker") or not b.get("bowler"):
                    continue
                r = rec(b["striker"], b.get("striker_id"))
                r["_m"].add(mi)
                o = _outcome(b, "bat")
                r["bat_counts"][o] += 1
                r["balls"] += 1
                r["runs"] += b["bat_runs"] or 0
                if not b["bonus"] and b["bat_runs"] == 4:
                    r["fours"] += 1
                if not b["bonus"] and b["bat_runs"] == 6:
                    r["sixes"] += 1
                if not b["wicket"] and not (b["bat_runs"] or 0):
                    r["dots"] += 1
                if b["wicket"]:
                    r["outs"] += 1
                bat_inn.setdefault(r["key"], [r, 0])[1] += b["bat_runs"] or 0
                w = rec(b["bowler"], b.get("bowler_id"))
                w["_m"].add(mi)
                w["bowl_counts"][o] += 1
                w["b_balls"] += 1
                w["b_runs"] += b["bowler_runs"] or 0
                w["b_wkts"] += 1 if b["wicket"] else 0
                if not b["runs"] and not b["wicket"]:
                    w["b_dots"] += 1
                spell = bowl_inn.setdefault(w["key"], [w, 0, 0])
                spell[1] += 1 if b["wicket"] else 0
                spell[2] += b["bowler_runs"] or 0
            for r, runs in bat_inn.values():
                r["innings_bat"] += 1
                r["best"] = max(r["best"], runs)
            for w, wk, runs in bowl_inn.values():
                w["innings_bowl"] += 1
                if w["best_bowl"] is None or (wk, -runs) > (w["best_bowl"][0], -w["best_bowl"][1]):
                    w["best_bowl"] = (wk, runs)
        for a in result["afks"]:
            r = people.get(next((k for k, v in people.items() if v["name"] and v["name"].casefold() == (a["name"] or "").casefold()), None))
            if r:
                r["afk"] += 1
    for r in people.values():
        r["matches"] = len(r.pop("_m"))
        r["sr"] = _rate(r["runs"], r["balls"], 100)
        r["avg"] = _rate(r["runs"], r["outs"]) if r["outs"] else None
        r["econ"] = _rate(r["b_runs"], r["b_balls"], BALLS_PER_OVER)
        r["fav_bat"] = max(OUTCOMES[:7], key=lambda k: r["bat_counts"][k]) if r["balls"] else None
    return people


def find_player(people, query, user_id=None):
    """The record for a mention id or a (partial) name: ({record}, []) or (None, [similar names])."""
    if user_id and str(user_id) in people:
        return people[str(user_id)], []
    q = (query or "").strip().casefold()
    if not q:
        return None, []
    exact = [r for r in people.values() if r["name"] and r["name"].casefold() == q]
    if len(exact) == 1:
        return exact[0], []
    part = [r for r in people.values() if r["name"] and q in r["name"].casefold()]
    if len(part) == 1:
        return part[0], []
    return None, [r["name"] for r in (part or [])][:8]


def leaderboards(people, min_balls=6):
    """Four boards over all matches: runs, wickets, strike rate (min balls), AFKs. Each: [(name, value text, raw)] top 6."""
    rows = list(people.values())

    def top(key, fmt, pool=None, rev=True, skip_zero=True):
        pool = pool if pool is not None else rows
        ranked = sorted(pool, key=key, reverse=rev)
        return [(r["name"], fmt(r), key(r)) for r in ranked if (not skip_zero or key(r))][:6]

    return {"runs": top(lambda r: r["runs"], lambda r: f"{r['runs']} ({r['balls']}b)"),
            "wickets": top(lambda r: (r["b_wkts"], -r["b_runs"]), lambda r: f"{r['b_wkts']} wkt{'s' if r['b_wkts'] != 1 else ''}, econ {r['econ']:.1f}",
                           skip_zero=False, pool=[r for r in rows if r["b_wkts"]]),
            "strike": top(lambda r: r["sr"], lambda r: f"SR {r['sr']:.0f} ({r['runs']}/{r['balls']})",
                          pool=[r for r in rows if r["balls"] >= min_balls]),
            "afk": top(lambda r: r["afk"], lambda r: f"{r['afk']} AFK")}


# ---------------------------------------------------------------------------------------------------- win probability
def ball_distribution(results, alpha=3.0):
    """Chance of each ball outcome (0..6 runs, W) from the tracked balls, with `alpha` pseudo-balls per outcome of a flat prior
    so a handful of matches does not make a number impossible. Returns ({outcome: p}, balls_used)."""
    counts = {k: 0 for k in OUTCOMES}
    for r in results:
        for b in r["balls"]:
            if b.get("striker") and b.get("bowler"):
                counts[_outcome(b, "bat")] += 1
    used = sum(counts.values())
    total = used + alpha * len(OUTCOMES)
    return {k: (counts[k] + alpha) / total for k in OUTCOMES}, used


def chase_probability(need, balls_left, wickets_left, dist, memo):
    """Chance the chasing side wins from here: `need` runs, `balls_left` balls, `wickets_left` wickets, every ball independent
    with the outcome chances in `dist`."""
    if need <= 0:
        return 1.0
    if balls_left <= 0 or wickets_left <= 0:
        return 0.0
    key = (need, balls_left, wickets_left)
    if key in memo:
        return memo[key]
    p = 0.0
    for k in OUTCOMES:
        if k == "W":
            p += dist[k] * chase_probability(need, balls_left - 1, wickets_left - 1, dist, memo)
        else:
            p += dist[k] * chase_probability(need - int(k), balls_left - 1, wickets_left, dist, memo)
    memo[key] = p
    return p


def win_curve(result, overs, team_size, dist):
    """Win chance of the chasing team after every ball of the second innings, plus the biggest swings.
    None when there is no second innings or the match overs / team size are unknown."""
    order = _innings_order(result["balls"])
    if len(order) < 2 or not overs or not team_size:
        return None
    first = [b for b in result["balls"] if b["innings"] == order[0]]
    second = [b for b in result["balls"] if b["innings"] == order[1]]
    target = sum(b["runs"] or 0 for b in first) + 1
    limit = overs * BALLS_PER_OVER
    declared = sorted(e["ball"] for e in _declared(result, order[1]) if e.get("ball") is not None)
    memo = {}
    runs = wickets = 0
    points = [(0, chase_probability(target, limit, team_size, dist, memo))]
    swings = []
    for i, b in enumerate(second, 1):
        runs += b["runs"] or 0
        wickets += 1 if b["wicket"] else 0
        lost = wickets + sum(1 for d in declared if d <= i)
        p = chase_probability(target - runs, limit - i, team_size - lost, dist, memo)
        swings.append({"ball": i, "prob": p, "delta": p - points[-1][1], "batter": b.get("striker"), "bowler": b.get("bowler"),
                       "runs": b["runs"] or 0, "wicket": bool(b["wicket"])})
        points.append((i, p))
    turns = sorted(swings, key=lambda s: -abs(s["delta"]))[:3]
    return {"innings": order[1], "target": target, "overs": overs, "team_size": team_size, "points": points, "swings": swings,
            "turns": sorted(turns, key=lambda s: s["ball"]), "start": points[0][1], "final": points[-1][1], "limit": limit}


def match_setup(info, result):
    """(overs, team_size) of a match from its lobby info, with the balls as a fallback for the team size."""
    import re
    m = re.search(r"\d+", str((info or {}).get("settings", {}).get("Overs", "")))
    overs = int(m.group()) if m else None
    sizes = [len(r["players"]) for r in (info or {}).get("rosters", []) if r["players"]]
    if sizes:
        return overs, max(sizes)
    names = {b["striker"] for b in result["balls"] if b.get("striker")} | {b["bowler"] for b in result["balls"] if b.get("bowler")}
    return overs, (len(names) + 1) // 2 or None
