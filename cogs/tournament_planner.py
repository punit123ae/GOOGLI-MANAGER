"""Standalone, server-scoped cricket tournament planning and match records.

This module deliberately has no dependency on the old automation pipeline or
its database. All mutations are versioned; previewing a plan never writes it.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from io import BytesIO
import json
import sqlite3
from contextlib import closing

from PIL import Image, ImageDraw, ImageFont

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
                 "eliminated": None, "tie_orders": {}}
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
    ranked = sorted(teams, key=lambda t: (-wins[t], order.get(t, len(teams)), teams.index(t)))
    return [{"team": t, "played": played[t], "wins": wins[t],
             "losses": played[t]-wins[t], "points": 2*wins[t]} for t in ranked]


def finish_stage(stage):
    if stage["qualified"] is not None or stage["entrants"] is None or not stage["fixtures"]:
        return False
    if any(f["winner"] is None for f in stage["fixtures"]):
        return False
    if stage["kind"] == "league":
        ranked_groups = [standings(stage, g) for g in range(1, stage["groups"]+1)]
        for g, rows in enumerate(ranked_groups, 1):
            top = stage["top"]
            # Require an explicit ranked order for tied qualifying seeds, including the cut.
            relevant = [r["points"] for r in rows[:top]]
            tied = any(sum(other["points"] == p for other in rows) > 1 for p in relevant)
            if tied and str(g) not in stage["tie_orders"]:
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
    values = [canonical[t.casefold()]["points"] for t in ordered]
    if values != sorted(values, reverse=True):
        raise PlanError("Only teams tied on points can be reordered.")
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

    def current(self, guild):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT s.id,s.revision,s.body FROM seasons s JOIN active a ON a.season_id=s.id AND a.guild_id=s.guild_id WHERE a.guild_id=?", (guild,)).fetchone()
        return (row[0], row[1], json.loads(row[2])) if row else None

    def create(self, guild, plan, expected=None):
        refresh(plan)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT s.id,s.revision FROM active a JOIN seasons s ON s.id=a.season_id WHERE a.guild_id=?", (guild,)).fetchone()
            if row != expected:
                raise PlanError("The active tournament changed. Open setup again.")
            cur = db.execute("INSERT INTO seasons(guild_id,body) VALUES(?,?)", (guild,json.dumps(plan,ensure_ascii=False)))
            db.execute("INSERT INTO active VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET season_id=excluded.season_id", (guild,cur.lastrowid))

    def save(self, guild, season_id, revision, plan):
        with closing(sqlite3.connect(self.path)) as db, db:
            cur = db.execute("UPDATE seasons SET body=?,revision=revision+1 WHERE guild_id=? AND id=? AND revision=? AND id=(SELECT season_id FROM active WHERE guild_id=?)",
                             (json.dumps(plan,ensure_ascii=False),guild,season_id,revision,guild))
            if cur.rowcount != 1:
                raise PlanError("Tournament data changed. Open it again before saving.")


def structure_image(plan):
    """Render a readable stage flow, including both qualifier and elimination routes."""
    width, row_h, header_h = 1200, 148, 128
    im = Image.new("RGB", (width, header_h+row_h*len(plan["stages"])+36), "#101827")
    d = ImageDraw.Draw(im)
    def font(size, bold=False):
        try:
            return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)
        except OSError:
            return ImageFont.load_default(size=size)
    def fit(text, max_w, size, bold=False):
        while size > 15 and d.textlength(text, font=font(size,bold)) > max_w:
            size -= 1
        f = font(size,bold)
        while d.textlength(text, font=f) > max_w and len(text)>1:
            text = text[:-2] + "…"
        return text, f
    def label(x,y,text,size,color,max_w,bold=False):
        t,f = fit(text,max_w,size,bold)
        d.text((x,y),t,font=f,fill=color)
    label(34,20,plan["name"],42,"#f3f7ff",width-68,True)
    label(34,76,f"{len(plan['teams'])} teams  •  {len(plan['stages'])} stages  •  {sum(map(fixture_count,plan['stages']))} matches",26,"#a9bfd9",width-68)
    for i, s in enumerate(plan["stages"]):
        y = header_h + i*row_h
        d.rounded_rectangle((30,y,1170,y+row_h-12),radius=14,fill="#1d2c42")
        d.rounded_rectangle((45,y+18,111,y+84),radius=12,fill="#346a80")
        label(59,y+34,f"{s['id']:02d}",25,"#ffffff",48,True)
        label(130,y+12,f"{s['competition']}  /  {s['name']}",29,"#f3f7ff",1000,True)
        label(130,y+49,f"From: {source_label(plan,s)}   •   {s['count']} entrants",21,"#b7cceb",1010)
        fmt = (f"{s['groups']} groups • {s['legs']} meeting(s) • top {s['top']} per group" if s["kind"]=="league" else "Single elimination • seeded preliminary byes")
        label(130,y+79,f"{fmt}  |  {fixture_count(s)} matches  |  {s['qualifiers']} advance, {s['count']-s['qualifiers']} eliminated",20,"#a2e6dc",1010)
        label(130,y+106, (f"Start {s['start']} • every {s['interval']} day(s)" if s["start"] else "Round-based schedule (dates not assigned)"),18,"#b7cceb",1010)
    out = BytesIO()
    im.save(out,format="PNG")
    out.seek(0)
    return out
