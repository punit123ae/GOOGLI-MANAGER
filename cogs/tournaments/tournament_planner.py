"""Standalone, server-scoped cricket tournament planning and match records.

This module deliberately has no dependency on the old automation pipeline or
its database. All mutations are versioned; previewing a plan never writes it.
"""
from __future__ import annotations

from collections import Counter
from cogs.matches import match_scores
from cogs.standings import ranking
from datetime import date, timedelta
import json
import sqlite3
from contextlib import closing


MAX_TEAMS = 64
MAX_STAGES = 16
MAX_FIXTURES = 5000


class PlanError(ValueError):
    pass


def checked_label(value, field):
    value = str(value).strip()
    if not 1 <= len(value) <= 60 or any(ord(c) < 32 for c in value):
        raise PlanError(f"{field} must contain 1–60 printable characters.")
    return value


def unique_names(names):
    clean = [checked_label(v, "Team") for v in names]
    if len({v.casefold() for v in clean}) != len(clean):
        raise PlanError("Team names must be unique.")
    return clean


def group_sizes(n, groups):
    return [n // groups + (i < n % groups) for i in range(groups)]


def fixture_count(stage):
    n = stage["count"]
    if stage["kind"] == "knockout":
        return n - 1
    return sum(size * (size - 1) // 2 for size in group_sizes(n, stage["groups"])) * stage["legs"]


def rounds_count(stage):
    n = stage["count"]
    if stage["kind"] == "knockout":
        return (n - 1).bit_length()
    size = max(group_sizes(n, stage["groups"]))
    return (size - 1 if size % 2 == 0 else size) * stage["legs"]


def validate_plan(name, teams, specs):
    name = checked_label(name, "Tournament")
    teams = unique_names(teams)
    if not 2 <= len(teams) <= MAX_TEAMS:
        raise PlanError(f"Select 2–{MAX_TEAMS} teams.")
    if not 1 <= len(specs) <= MAX_STAGES:
        raise PlanError(f"Configure 1–{MAX_STAGES} stages.")
    stages = []
    used_labels = set()
    for index, raw in enumerate(specs, 1):
        competition = checked_label(raw["competition"], "Competition")
        label = checked_label(raw["name"], "Stage")
        key = (competition.casefold(), label.casefold())
        if key in used_labels:
            raise PlanError("Stage names must be unique inside each competition.")
        used_labels.add(key)
        source = raw["source"]
        if source == "all":
            count = len(teams)
        elif isinstance(source,dict):
            if set(source) != {"teams"}:
                raise PlanError("Invalid selected entrants source.")
            selected = unique_names(source["teams"])
            if any(t not in teams for t in selected):
                raise PlanError("Selected entrants must belong to the tournament.")
            source = {"teams":selected}
            count = len(selected)
        else:
            if not isinstance(source, (list, tuple)) or len(source) != 2:
                raise PlanError("Use all teams or a previous stage's qualifiers/eliminated teams.")
            prev, route = source
            if not isinstance(prev, int) or not 1 <= prev < index or route not in ("qualified", "eliminated"):
                raise PlanError("Choose an earlier stage and a valid qualification route.")
            previous = stages[prev-1]
            count = previous["qualifiers"] if route == "qualified" else previous["count"] - previous["qualifiers"]
            source = [prev, route]
        if not 2 <= count <= MAX_TEAMS:
            raise PlanError("Each stage requires at least two entrants.")
        kind = raw["kind"]
        if kind == "league":
            groups, legs, qualify = (raw[k] for k in ("groups", "legs", "top"))
            if not all(type(v) is int for v in (groups, legs, qualify)):
                raise PlanError("Groups, meetings and qualifiers must be whole numbers.")
            if not 1 <= groups <= count // 2 or legs not in (1, 2) or not 1 <= qualify <= count // groups:
                raise PlanError("Invalid groups, meetings or qualifiers per group.")
            qualifiers = groups * qualify
        elif kind == "knockout":
            groups, legs, qualify, qualifiers = 1, 1, 1, 1
        else:
            raise PlanError("Format must be league or knockout.")
        method = raw.get("ranking", ranking.TIEBREAK)
        try:
            ranking.require_selectable(method)
        except ranking.RankingError as exc:
            raise PlanError(str(exc)) from exc
        if kind != "league":
            method = ranking.TIEBREAK
        points = raw.get("points")
        if points is not None:
            try:
                points = {"win": int(points["win"]), "loss": int(points["loss"])}
            except (KeyError, TypeError, ValueError) as exc:
                raise PlanError("Points must give a win and a loss value.") from exc
            if not 0 <= points["loss"] < points["win"] <= 20:
                raise PlanError("A win must be worth more than a loss (0 to 20 points).")
        start = raw.get("start")
        interval = raw.get("interval", 1)
        if type(interval) is not int or not 1 <= interval <= 30:
            raise PlanError("Days between rounds must be 1–30.")
        if start:
            try:
                start = date.fromisoformat(start).isoformat()
            except ValueError as exc:
                raise PlanError("Enter a valid date as YYYY-MM-DD.") from exc
        else:
            start = None
        stage = {"id": index, "competition": competition, "name": label, "source": source,
                 "count": count, "kind": kind, "groups": groups, "legs": legs, "top": qualify,
                 "qualifiers": qualifiers, "start": start, "interval": interval,
                 "entrants": None, "pools": [], "fixtures": [], "qualified": None,
                 "eliminated": None, "tie_orders": {}, "ranking": method}
        if points is not None and kind == "league":
            stage["points"] = points
        if start:
            try:
                date.fromisoformat(start) + timedelta(days=(rounds_count(stage)-1)*interval)
            except OverflowError as exc:
                raise PlanError("Scheduled date is outside the valid calendar range.") from exc
        if isinstance(source,list) and start:
            previous = stages[source[0]-1]
            if previous["start"] and date.fromisoformat(start) <= date.fromisoformat(match_date(previous, rounds_count(previous))):
                raise PlanError("A dated dependent stage must start after its source stage's last scheduled round.")
        stages.append(stage)
    if sum(map(fixture_count, stages)) > MAX_FIXTURES:
        raise PlanError(f"A tournament may contain at most {MAX_FIXTURES} matches.")
    return {"name": name, "teams": teams, "stages": stages}


def match_date(stage, round_no):
    if not stage["start"]:
        return None
    return (date.fromisoformat(stage["start"]) + timedelta(days=(round_no-1)*stage["interval"])).isoformat()


def append_match(stage, round_no, a, b, group=None):
    if a == b:
        raise PlanError("A team cannot play itself.")
    fixture = {"id": f"S{stage['id']}-M{len(stage['fixtures'])+1}", "round": round_no,
               "group": group, "a": a, "b": b, "winner": None,
               "date": match_date(stage, round_no)}
    stage["fixtures"].append(fixture)
    return fixture


def round_robin(teams):
    ring = list(teams)
    if len(ring) % 2:
        ring.append(None)
    for _ in range(len(ring)-1):
        yield [(ring[i], ring[-1-i]) for i in range(len(ring)//2)
               if ring[i] is not None and ring[-1-i] is not None]
        ring = [ring[0], ring[-1], *ring[1:-1]]


def activate(stage, entrants):
    if stage["entrants"] is not None:
        return
    entrants = unique_names(entrants)
    if len(entrants) != stage["count"]:
        raise PlanError("Entrant count differs from the approved plan.")
    stage["entrants"] = entrants
    if stage["kind"] == "league":
        pools = [[] for _ in range(stage["groups"])]
        # Balanced assignment, in the order confirmed in setup (seed order).
        for i, team in enumerate(entrants):
            pools[i % len(pools)].append(team)
        stage["pools"] = pools
        for g, pool in enumerate(pools, 1):
            rounds = list(round_robin(pool))
            for leg in range(stage["legs"]):
                for i, pairs in enumerate(rounds, 1):
                    for a, b in pairs:
                        append_match(stage, i + leg * len(rounds), a if leg == 0 else b,
                                     b if leg == 0 else a, g)
        return
    # Give the highest seeds preliminary byes when the field is not a power of two.
    n = len(entrants)
    bracket_size = 1 << (n-1).bit_length()
    byes = bracket_size - n
    stage["bye_teams"] = entrants[:byes]
    playing = entrants[byes:]
    for i in range(len(playing)//2):
        append_match(stage, 1, playing[i], playing[-1-i])


def stage_points(stage):
    """(win, loss) points of a stage; plans saved before settings existed use 2 and 0."""
    p = stage.get("points") or {}
    return int(p.get("win", 2)), int(p.get("loss", 0))


def set_points(plan, competition, win, loss):
    """Change win/loss points of a competition's stages that have not qualified teams yet.

    Qualified (completed) stages are never touched: their official order stays as it was.
    Returns the stage ids changed.
    """
    if type(win) is not int or type(loss) is not int or not 0 <= loss < win <= 20:
        raise PlanError("A win must be worth more than a loss (0 to 20 points).")
    changed = []
    for stage in plan["stages"]:
        if (stage["kind"] == "league" and stage["competition"].casefold() == competition.casefold()
                and stage["qualified"] is None and stage_points(stage) != (win, loss)):
            stage["points"] = {"win": win, "loss": loss}
            stage["tie_orders"] = {}   # confirmed orders belonged to the previous points
            changed.append(stage["id"])
    if changed:
        refresh(plan)
    return changed


def stage_method(stage):
    """Ranking method of a stage; stages saved before RPWR existed use the old system."""
    return ranking.normalize(stage.get("ranking")) if stage["kind"] == "league" else ranking.TIEBREAK


def table_method(stage):
    """Display choice for completed leagues; qualification uses stage_method."""
    if stage["kind"] == "league" and stage["qualified"] is not None:
        return ranking.normalize(stage.get("table_ranking", stage_method(stage)))
    return stage_method(stage)


def table_ranking_label(stage):
    label = ranking.METHODS[table_method(stage)][0]
    if table_method(stage) != stage_method(stage):
        label += " (alternate table; qualification unchanged)"
    return label


def metric_method(stage):
    """'rpwr' / 'nrr' when the stage ranks by a statistic after points, else None."""
    method = stage_method(stage)
    return method if method in (ranking.RPWR, ranking.NRR) else None


def metric_values(stage, group, method=None):
    """{team: exact value | None} of RPWR or NRR from the stage's recorded match statistics.

    A value exists only when *every* decided match of the team in this group has
    valid statistics recorded; otherwise it is unavailable (None).
    """
    method = method or metric_method(stage)
    teams = stage["pools"][group-1]
    matches, played = [], Counter()
    for f in stage["fixtures"]:
        if f["group"] != group or f["winner"] is None:
            continue
        played.update((f["a"], f["b"]))
        score, stats = f.get("score"), f.get("stats")
        if score:
            # A staff-recorded scorecard replaces the raw-statistics import of the same fixture.
            totals = match_scores.match_totals(match_scores.from_payload(score))
            if totals and set(totals) == {f["a"], f["b"]}:
                matches.append(totals)
        elif stats and set(stats["teams"]) == {f["a"], f["b"]}:
            matches.append(stats["teams"])
    total = ranking.accumulate(matches)
    return {t: ranking.metric_value(method, total.get(t), played[t]) for t in teams}


def rpwr_values(stage, group):
    return metric_values(stage, group, ranking.RPWR)


def standings(stage, group):
    if stage["kind"] != "league" or not stage["entrants"] or not 1 <= group <= len(stage["pools"]):
        raise PlanError("Unknown league group.")
    teams = stage["pools"][group-1]
    wins = Counter()
    played = Counter()
    for f in stage["fixtures"]:
        if f["group"] == group and f["winner"] is not None:
            played.update((f["a"], f["b"]))
            wins[f["winner"]] += 1
    tie_order = stage["tie_orders"].get(str(group), [])
    order = {v: i for i,v in enumerate(tie_order)}
    pw, pl = stage_points(stage)
    pts = {t: wins[t]*pw + (played[t]-wins[t])*pl for t in teams}
    metric = metric_method(stage)
    use_rpwr = metric is not None
    rp = metric_values(stage, group, metric) if use_rpwr else {}
    def key(t):
        # Points first, then RPWR (exact), then the staff-confirmed order, then seed.
        if use_rpwr:
            kind, value = ranking.sort_key(rp[t])
            return (-pts[t], -kind, _neg(value), order.get(t, len(teams)), teams.index(t))
        return (-pts[t], order.get(t, len(teams)), teams.index(t))
    ranked = sorted(teams, key=key)
    rows = [{"team": t, "played": played[t], "wins": wins[t],
             "losses": played[t]-wins[t], "points": pts[t]} for t in ranked]
    if use_rpwr:
        for row in rows:
            row[metric] = rp[row["team"]]
    return rows


def _neg(value):
    return -value


def tie_key(stage, row):
    """What must be equal for two teams to need a manual tie-break confirmation."""
    metric = metric_method(stage)
    if metric:
        kind, value = ranking.sort_key(row[metric])
        return (row["points"], kind, value)
    return (row["points"],)


def missing_rpwr(stage, group, rows=None):
    """Teams level on points with an unavailable RPWR/NRR where it is needed to order them."""
    metric = metric_method(stage)
    if metric is None:
        return []
    rows = rows or standings(stage, group)
    relevant = {r["points"] for r in rows[:stage["top"]]}
    shared = [r for r in rows if r["points"] in relevant
              and sum(o["points"] == r["points"] for o in rows) > 1]
    return [r["team"] for r in shared if r[metric] is None]


def group_waiting(stage, group, rows=None):
    """True when this group's qualifiers cannot be fixed without staff action."""
    rows = rows or standings(stage, group)
    relevant = {tie_key(stage, r) for r in rows[:stage["top"]]}
    tied = any(sum(tie_key(stage, o) == k for o in rows) > 1 for k in relevant)
    if str(group) in stage["tie_orders"]:
        return False
    return tied or bool(missing_rpwr(stage, group, rows))


def waiting_reason(stage):
    """Human-readable reason why a finished league stage has not qualified teams."""
    reasons = []
    for g in range(1, stage["groups"]+1):
        rows = standings(stage, g)
        if str(g) in stage["tie_orders"]:
            continue
        missing = missing_rpwr(stage, g, rows)
        if missing:
            label = ranking.METHODS[metric_method(stage)][0]
            reasons.append(f"Group {g}: {label} statistics missing for {', '.join(missing)}")
        elif group_waiting(stage, g, rows):
            reasons.append(f"Group {g}: teams are tied and need a confirmed order")
    return reasons


def finish_stage(stage):
    if stage["qualified"] is not None or stage["entrants"] is None or not stage["fixtures"]:
        return False
    if any(f["winner"] is None for f in stage["fixtures"]):
        return False
    if stage["kind"] == "league":
        ranked_groups = [standings(stage, g) for g in range(1, stage["groups"]+1)]
        for g, rows in enumerate(ranked_groups, 1):
            # Require an explicit ranked order for tied qualifying seeds (and, for
            # RPWR, never qualify automatically while RPWR statistics are missing).
            if group_waiting(stage, g, rows):
                return False
        # Interleave equal seed positions from different groups.
        stage["qualified"] = [rows[i]["team"] for i in range(stage["top"]) for rows in ranked_groups]
    else:
        last_round = max(f["round"] for f in stage["fixtures"])
        current = [f for f in stage["fixtures"] if f["round"] == last_round]
        advance = (stage["bye_teams"] if last_round == 1 else []) + [f["winner"] for f in current]
        if len(advance) > 1:
            for i in range(len(advance)//2):
                append_match(stage, last_round+1, advance[i], advance[-1-i])
            return True
        stage["qualified"] = advance
    stage["eliminated"] = [t for t in stage["entrants"] if t not in stage["qualified"]]
    return True


def refresh(plan):
    """Activate only stages with resolved entrants, and create the next KO round."""
    for stage in plan["stages"]:
        source = stage["source"]
        if stage["entrants"] is None:
            if source == "all":
                entrants = plan["teams"]
            elif isinstance(source,dict):
                entrants = source["teams"]
            else:
                entrants = plan["stages"][source[0]-1][source[1]]
            if entrants is not None:
                activate(stage, entrants)
        finish_stage(stage)


def find_match(plan, fixture_id):
    for stage in plan["stages"]:
        for f in stage["fixtures"]:
            if f["id"].casefold() == str(fixture_id).strip().casefold():
                return stage, f
    raise PlanError("Match ID not found in this tournament.")


def record_result(plan, fixture_id, side):
    stage, f = find_match(plan, fixture_id)
    if f["winner"] is not None:
        raise PlanError("That match already has an official result.")
    if side not in ("a", "b"):
        raise PlanError("Pick team A or team B.")
    f["winner"] = f[side]
    refresh(plan)


def record_stats(plan, fixture_id, source, totals):
    """Attach one match's validated team totals to its fixture (idempotent).

    Returns True when stored/updated, False when another source is already
    recorded (the first import wins, so a match is never counted twice).
    """
    _, f = find_match(plan, fixture_id)
    if set(totals) != {f["a"], f["b"]}:
        raise PlanError("Statistics teams do not match this fixture.")
    for t in totals.values():
        if set(t) not in ({"rs", "wl", "rc", "wt"}, {"rs", "wl", "rc", "wt", "bf", "bb"}) \
                or any(type(v) is not int or v < 0 for v in t.values()):
            raise PlanError("Invalid match statistics.")
    current = f.get("stats")
    if current and current["source"] != int(source):
        return False
    f["stats"] = {"source": int(source), "teams": {k: dict(v) for k, v in totals.items()}}
    refresh(plan)
    return True


def record_score(plan, fixture_id, payload):
    """Attach a staff-recorded scorecard to a fixture (replaces any earlier one: one per match).

    The scorecard supersedes the raw-statistics totals of that fixture for RPWR/NRR, so the
    match is never counted twice.  Returns (stage, fixture).
    """
    stage, f = find_match(plan, fixture_id)
    try:
        rec = match_scores.validate(match_scores.from_payload(payload))
    except (match_scores.ScoreError, KeyError, TypeError, IndexError) as exc:
        raise PlanError(str(exc)) from exc
    if {rec.team_a, rec.team_b} != {f["a"], f["b"]}:
        raise PlanError("Scorecard teams do not match this fixture.")
    f["score"] = match_scores.payload(rec)
    refresh(plan)
    return stage, f


def set_ranking(plan, competition, method):
    """Change the method of a competition's league stages that have not qualified teams yet.

    Completed stages, fixtures and recorded results are never touched, so
    history is preserved. Returns the stage ids changed.
    """
    ranking.require_selectable(method)
    changed = []
    for stage in plan["stages"]:
        if (stage["kind"] == "league" and stage["competition"].casefold() == competition.casefold()
                and stage["qualified"] is None and stage_method(stage) != method):
            stage["ranking"] = method
            stage["tie_orders"] = {}   # confirmed orders belonged to the previous method
            changed.append(stage["id"])
    if changed:
        refresh(plan)
    return changed


def set_table_ranking(plan, competition, method):
    """Change active ranking and the displayed metric in finalized league tables.

    Never change a completed stage's official ranking, tie orders, qualifiers,
    fixtures or dependent entrants just to change its display.
    """
    ranking.require_selectable(method)
    completed = [s for s in plan["stages"] if s["kind"] == "league"
                 and s["competition"].casefold() == competition.casefold()
                 and s["qualified"] is not None]
    changed = set()
    for stage in plan["stages"]:
        if (stage["kind"] == "league" and stage["competition"].casefold() == competition.casefold()
                and stage["qualified"] is None and "table_ranking" in stage):
            del stage["table_ranking"]
            changed.add(stage["id"])
    changed.update(set_ranking(plan, competition, method))
    for stage in completed:
        if table_method(stage) != method:
            stage["table_ranking"] = method
            changed.add(stage["id"])
    return sorted(changed)


def can_correct(plan, stage, fixture):
    if fixture["winner"] is None:
        return False
    if any(isinstance(st["source"],list) and st["source"][0] == stage["id"]
           and st["entrants"] is not None for st in plan["stages"]):
        return False
    if stage["kind"] == "knockout" and any(f["round"] > fixture["round"] for f in stage["fixtures"]):
        return False
    return True


def correct_result(plan, fixture_id, side):
    stage, f = find_match(plan, fixture_id)
    if side not in ("a", "b"):
        raise PlanError("Pick team A or team B.")
    if not can_correct(plan, stage, f):
        raise PlanError("This result cannot be changed safely because a later round or stage has been generated.")
    if f["winner"] == f[side]:
        raise PlanError("That team is already the recorded winner.")
    f["winner"] = f[side]
    f.pop("result_evidence",None)
    stage["qualified"] = None
    stage["eliminated"] = None
    stage["tie_orders"] = {}
    refresh(plan)


def resolve_tie(plan, stage_id, group, ordered):
    if not 1 <= stage_id <= len(plan["stages"]):
        raise PlanError("Unknown stage.")
    stage = plan["stages"][stage_id-1]
    if stage["qualified"] is not None or stage["entrants"] is None:
        raise PlanError("This stage is not awaiting qualification.")
    if any(f["winner"] is None for f in stage["fixtures"]):
        raise PlanError("Finish all group matches before confirming ties.")
    rows = standings(stage, group)
    canonical = {r["team"].casefold(): r for r in rows}
    try:
        ordered = [canonical[t.strip().casefold()]["team"] for t in ordered]
    except KeyError as exc:
        raise PlanError("Use the exact names from this group.") from exc
    if len(ordered) != len(rows) or len(set(ordered)) != len(rows):
        raise PlanError("Rank every team in the group exactly once.")
    values = [tie_key(stage, canonical[t.casefold()]) for t in ordered]
    if values != sorted(values, reverse=True):
        method = metric_method(stage)
        raise PlanError("Only teams tied on points"
                        + (f" and {ranking.METHODS[method][0]}" if method else "") + " can be reordered.")
    stage["tie_orders"][str(group)] = ordered
    refresh(plan)


def stage_state(stage):
    if stage["entrants"] is None:
        return "Waiting for entrants"
    if stage["qualified"] is not None:
        return "Completed"
    if stage["fixtures"] and all(f["winner"] is not None for f in stage["fixtures"]):
        return "Waiting for tie-break confirmation"
    return "In progress"


def source_label(plan, stage):
    source = stage["source"]
    if source == "all":
        return "Selected teams"
    if isinstance(source,dict):
        return "Selected subset of registered teams"
    previous = plan["stages"][source[0]-1]
    return f"{previous['competition']} / {previous['name']} ({source[1]})"


class TournamentStore:
    """Independent storage; old seasons and legacy databases are untouched."""
    def __init__(self, path="tournament_planner.db"):
        self.path = str(path)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS seasons (id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS active (guild_id INTEGER PRIMARY KEY, season_id INTEGER NOT NULL)")
            # Season ids must never be reused after a reset: automation rows
            # (jobs, posts, releases) are keyed by season id.
            db.execute("CREATE TABLE IF NOT EXISTS planner_season_counter (id INTEGER PRIMARY KEY CHECK (id=1), last INTEGER NOT NULL)")

    def current(self, guild):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT s.id,s.revision,s.body FROM seasons s JOIN active a ON a.season_id=s.id AND a.guild_id=s.guild_id WHERE a.guild_id=?", (guild,)).fetchone()
        return (row[0], row[1], json.loads(row[2])) if row else None

    def season_history(self, guild):
        """Read saved plans, including the current season, newest first."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT s.body, a.season_id IS NOT NULL FROM seasons s "
                "LEFT JOIN active a ON a.season_id=s.id AND a.guild_id=s.guild_id "
                "WHERE s.guild_id=? ORDER BY s.id DESC", (guild,),
            ).fetchall()
        return [(json.loads(body), bool(active)) for body, active in rows]

    def create(self, guild, plan, expected=None, *, previous_links=None):
        refresh(plan)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT s.id,s.revision FROM active a JOIN seasons s ON s.id=a.season_id WHERE a.guild_id=?", (guild,)).fetchone()
            if row != expected:
                raise PlanError("The active tournament changed. Open setup again.")
            if row and previous_links is not None:
                body = db.execute("SELECT body FROM seasons WHERE id=? AND guild_id=?", (row[0], guild)).fetchone()[0]
                previous = json.loads(body)
                if "stats_competitions" not in previous:
                    previous["stats_competitions"] = previous_links
                    db.execute("UPDATE seasons SET body=?, revision=revision+1 WHERE id=? AND guild_id=?",
                               (json.dumps(previous, ensure_ascii=False), row[0], guild))
            counter = db.execute("SELECT last FROM planner_season_counter WHERE id=1").fetchone()
            highest = db.execute("SELECT COALESCE(MAX(id),0) FROM seasons").fetchone()[0]
            season_id = max(counter[0] if counter else 0, highest) + 1
            db.execute("INSERT INTO seasons(id,guild_id,body) VALUES(?,?,?)", (season_id,guild,json.dumps(plan,ensure_ascii=False)))
            db.execute("INSERT INTO planner_season_counter(id,last) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET last=excluded.last", (season_id,))
            db.execute("INSERT INTO active VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET season_id=excluded.season_id", (guild,season_id))

    def save(self, guild, season_id, revision, plan):
        with closing(sqlite3.connect(self.path)) as db, db:
            cur = db.execute("UPDATE seasons SET body=?,revision=revision+1 WHERE guild_id=? AND id=? AND revision=? AND id=(SELECT season_id FROM active WHERE guild_id=?)",
                             (json.dumps(plan,ensure_ascii=False),guild,season_id,revision,guild))
            if cur.rowcount != 1:
                raise PlanError("Tournament data changed. Open it again before saving.")


def structure_image(plan, brand=None, now=None):
    """Render the tournament as a bracket-style progression image (PNG).

    The drawing is derived entirely from the plan, so it reflects entrants,
    recorded results and qualification every time it is rendered.
    """
    from cogs.rendering.tournament_bracket import render_bracket
    return render_bracket(plan, brand=brand, now=now)
