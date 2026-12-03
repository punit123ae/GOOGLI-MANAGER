"""Analysis of a tracked match, built only from the verified ball log (`ballparse.analyse`). Pure functions, no Discord.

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


# ----------------------------------------------------------------------------------------------------------- scorecard
def scorecard(result):
    """[{innings, runs, wickets, balls, batters: [...], bowlers: [...], fall: [...], unattributed}] per innings."""
    out = []
    for innings in _innings_order(result["balls"]):
        rows = [b for b in result["balls"] if b["innings"] == innings]
        batters, bowlers, order_b, order_w = {}, {}, [], []
        runs = wickets = 0
        fall = []
        unattributed = 0
        for b in rows:
            runs += b["runs"] or 0
            if b["wicket"]:
                wickets += 1
            if b.get("striker") is None:
                unattributed += 1
                if b["wicket"]:
                    fall.append({"wicket": wickets, "score": runs, "name": "?", "ball": b["ball"], "how": "wicket"})
                continue
            for name in (b["striker"], b.get("non_striker")):
                if name and name not in batters:
                    batters[name] = {"name": name, "runs": 0, "balls": 0, "fours": 0, "sixes": 0, "dots": 0, "out": None, "faced": False}
                    order_b.append(name)
            bat = batters[b["striker"]]
            bat["faced"] = True
            bat["runs"] += b["bat_runs"] or 0
            bat["balls"] += 1
            if not b["bonus"]:
                if b["bat_runs"] == 4:
                    bat["fours"] += 1
                elif b["bat_runs"] == 6:
                    bat["sixes"] += 1
            if not b["wicket"] and not (b["bat_runs"] or 0):
                bat["dots"] += 1
            if b["wicket"]:
                bat["out"] = f"b {b['bowler'] or '?'}"
                fall.append({"wicket": wickets, "score": runs, "name": b["striker"], "ball": b["ball"], "how": "out"})
            if b["bowler"]:
                if b["bowler"] not in bowlers:
                    bowlers[b["bowler"]] = {"name": b["bowler"], "balls": 0, "runs": 0, "wickets": 0, "dots": 0, "fours": 0, "sixes": 0}
                    order_w.append(b["bowler"])
                bw = bowlers[b["bowler"]]
                bw["balls"] += 1
                bw["runs"] += b["bowler_runs"] or 0
                bw["wickets"] += 1 if b["wicket"] else 0
                if not b["runs"] and not b["wicket"]:
                    bw["dots"] += 1
                if not b["bonus"] and b["bat_runs"] == 4:
                    bw["fours"] += 1
                if not b["bonus"] and b["bat_runs"] == 6:
                    bw["sixes"] += 1
        for e in _declared(result, innings):             # declared out after 6 AFK: out, but not off a ball
            name = e["name"]
            batters.setdefault(name, {"name": name, "runs": 0, "balls": 0, "fours": 0, "sixes": 0, "dots": 0, "out": None, "faced": False})
            if name not in order_b:
                order_b.append(name)
            batters[name]["out"] = "declared out (6 AFK)"
            wickets_note = e.get("ball") or 0
            score_then = sum((b["runs"] or 0) for b in rows if b["ball"] <= wickets_note)
            fall.append({"wicket": None, "score": score_then, "name": name, "ball": wickets_note, "how": "declared out"})
        for e in _retired(result, innings):
            name = e["name"]
            if name in batters and batters[name]["out"] is None:
                later = [b for b in rows if b.get("striker") == name and b["ball"] > (e.get("ball") or 0)]
                if not later:
                    batters[name]["out"] = "retired (3 AFK)"
        fall.sort(key=lambda f: f["ball"])
        total_wk = wickets + len(_declared(result, innings))
        for i, f in enumerate(fall, 1):
            f["wicket"] = i
        for bat in batters.values():
            bat["sr"] = _rate(bat["runs"], bat["balls"], 100)
        for bw in bowlers.values():
            bw["overs"] = overs_text(bw["balls"])
            bw["econ"] = _rate(bw["runs"], bw["balls"], BALLS_PER_OVER)
        out.append({"innings": innings, "runs": runs, "wickets": total_wk, "balls": len(rows),
                    "batters": [batters[n] for n in order_b], "bowlers": [bowlers[n] for n in order_w], "fall": fall,
                    "unattributed": unattributed})
    return out


def format_scorecard(cards, teams=None):
    """Plain-text scorecard(s), one string per innings."""
    texts = []
    for i, c in enumerate(cards):
        title = (teams or {}).get(c["innings"]) or f"Innings {c['innings']}"
        lines = [f"**{title}: {c['runs']}/{c['wickets']} ({overs_text(c['balls'])} ov)**", "```",
                 f"{'Batter':<18}{'R':>4}{'B':>4}{'4s':>3}{'6s':>3}{'SR':>7}  Status"]
        for b in c["batters"]:
            status = b["out"] or ("not out" if b["faced"] else "did not bat")
            lines.append(f"{b['name'][:17]:<18}{b['runs']:>4}{b['balls']:>4}{b['fours']:>3}{b['sixes']:>3}{b['sr']:>7.1f}  {status}")
        lines.append("")
        lines.append(f"{'Bowler':<18}{'O':>5}{'R':>4}{'W':>3}{'Econ':>7}{'0s':>4}")
        for b in c["bowlers"]:
            lines.append(f"{b['name'][:17]:<18}{b['overs']:>5}{b['runs']:>4}{b['wickets']:>3}{b['econ']:>7.1f}{b['dots']:>4}")
        if c["fall"]:
            lines.append("")
            lines.append("Fall: " + ", ".join(f"{f['wicket']}-{f['score']} ({f['name']}, {over_ball(f['ball'])})" for f in c["fall"]))
        lines.append("```")
        if c["unattributed"]:
            lines.append(f"_{c['unattributed']} ball(s) are known only from the timeline, so their batter/bowler is not in the tables._")
        texts.append("\n".join(lines))
    return texts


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


def format_overs(tables):
    texts = []
    for t in tables:
        lines = [f"**Innings {t['innings']}: {t['total']}/{t['wickets']} in {overs_text(t['balls'])} overs**", "```",
                 f"{'Ov':>3}{'Runs':>6}{'Wk':>4}{'Score':>9}{'RR':>7}  Bowler(s)"]
        for o in t["overs"]:
            partial = "" if o["balls"] == BALLS_PER_OVER else f" ({o['balls']} balls)"
            lines.append(f"{o['over']:>3}{o['runs']:>6}{o['wickets']:>4}{str(o['total']) + '/' + str(o['wk_total']):>9}{o['rate']:>7.1f}  "
                         f"{', '.join(o['bowlers'])[:30]}{partial}")
        lines.append("```")
        if t["declared"]:
            lines.append(f"_Wickets include {t['declared']} batter(s) declared out for 6 AFK (no ball bowled)._")
        if "target" in t:
            lines.append(f"Target {t['target']}: " + ("chased down." if t["won_chase"] else f"fell {t['need']} short."))
        texts.append("\n".join(lines))
    return texts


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


def format_matchups(rows, limit=12):
    if not rows:
        return "No batter-vs-bowler data (the balls have no names)."
    lines = ["**Batter vs bowler**", "```", f"{'Batter':<16}{'Bowler':<16}{'B':>3}{'R':>4}{'Out':>4}{'SR':>7}"]
    for p in rows[:limit]:
        lines.append(f"{p['batter'][:15]:<16}{p['bowler'][:15]:<16}{p['balls']:>3}{p['runs']:>4}{p['outs']:>4}{p['sr']:>7.1f}")
    lines.append("```")
    if len(rows) > limit:
        lines.append(f"_{len(rows) - limit} more pairing(s) not shown._")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------------------------- moments
def moments(result):
    """Notable stretches: best/worst overs, dot-ball and wicket streaks, boundary balls, the biggest single ball."""
    notes = []
    for t in over_table(result):
        full = [o for o in t["overs"] if o["balls"] == BALLS_PER_OVER]
        if full:
            best = max(full, key=lambda o: o["runs"])
            worst = min(full, key=lambda o: (o["runs"], -o["wickets"]))
            if len(full) == 1:
                notes.append(f"Innings {t['innings']}: only one full over, {best['runs']} run(s), {best['wickets']} wkt.")
            else:
                notes.append(f"Innings {t['innings']}: best over {best['over']} ({best['runs']} runs), quietest over {worst['over']} "
                             f"({worst['runs']} run(s){', ' + str(worst['wickets']) + ' wkt' if worst['wickets'] else ''}).")
    for innings in _innings_order(result["balls"]):
        rows = [b for b in result["balls"] if b["innings"] == innings]
        run = best_run = best_end = 0
        wk_run = best_wk = best_wk_end = 0
        for b in rows:
            run = run + 1 if not b["runs"] and not b["wicket"] else 0
            if run > best_run:
                best_run, best_end = run, b["ball"]
            wk_run = wk_run + 1 if b["wicket"] else 0
            if wk_run > best_wk:
                best_wk, best_wk_end = wk_run, b["ball"]
        if best_run >= 2:
            notes.append(f"Innings {innings}: longest dot-ball run {best_run} balls, ending at {over_ball(best_end)}.")
        if best_wk >= 2:
            notes.append(f"Innings {innings}: {best_wk} wickets in consecutive balls, ending at {over_ball(best_wk_end)}.")
        big = max(rows, key=lambda b: b["runs"] or 0, default=None)
        if big and (big["runs"] or 0) >= 6:
            who = f"{big['striker']} off {big['bowler']}" if big.get("striker") else "unknown"
            notes.append(f"Innings {innings}: biggest ball {big['runs']} runs at {over_ball(big['ball'])} ({who}).")
        fours = sum(1 for b in rows if not b["bonus"] and b["bat_runs"] == 4)
        sixes = sum(1 for b in rows if not b["bonus"] and b["bat_runs"] == 6)
        bonus = sum(1 for b in rows if b["bonus"])
        notes.append(f"Innings {innings}: {fours} four(s), {sixes} six(es), {bonus} bonus ball(s) (like 3+3).")
    return notes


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
        out.append({"innings": innings, "notices": len(notices),
                    "retired_batters": len([e for e in _retired(result, innings)]),
                    "retired_bowlers": len([e for e in result["events"] if e["kind"] == "retire" and e.get("role") == "bowler"
                                            and e["innings"] == innings]),
                    "declared_out": len(_declared(result, innings)),
                    "seconds_lost": 30 * len(notices),
                    "worst": sorted(by_player.items(), key=lambda kv: -kv[1])[:3]})
    return out


def format_afk_impact(rows):
    if not any(r["notices"] for r in rows):
        return "No AFK in this match."
    lines = ["**AFK impact**"]
    for r in rows:
        worst = ", ".join(f"{n} ({c})" for n, c in r["worst"]) or "-"
        lines.append(f"Innings {r['innings']}: {r['notices']} notice(s) (~{r['seconds_lost'] // 60}m {r['seconds_lost'] % 60}s of waiting), "
                     f"{r['retired_batters']} batter retire(s), {r['retired_bowlers']} bowler replacement(s), "
                     f"{r['declared_out']} declared out. Most AFK: {worst}")
    return "\n".join(lines)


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
