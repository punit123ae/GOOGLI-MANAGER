"""Official match scorecards recorded by staff (pure logic + sqlite; no Discord).

A record holds both innings (runs, wickets, balls faced, all-out flag), the
scheduled overs and the official result.  It is stored once per match
(``UNIQUE(guild_id, competition, scope, match_key)``), so recording the same
match twice is refused unless the caller explicitly marks it as a correction,
and every change is written to an audit log.

Ranking statistics derived from a record
----------------------------------------
* RPWR inputs per team: runs scored, wickets lost, runs conceded (= the
  opponent's runs) and wickets taken (= the opponent's wickets lost).
* NRR overs: a team's overs faced are its actual balls, **except that an
  all-out innings counts the full scheduled quota** (the standard NRR rule).
  The opposing side's overs bowled follow the same figure.  A successful chase
  therefore uses the actual balls.
* If a team was all out but the scheduled overs are unknown, the NRR inputs are
  left out (never guessed) so NRR shows N/A, while RPWR is still available.
* A *no result* match is not counted for either statistic.  A tie is counted.

A record may be linked to the raw statistics import of the same match.  The
linked import is then ignored by ``ranking.legacy_team_totals``, so a match is
never counted twice.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sqlite3
import time

from cogs.standings import ranking

A, B, TIE, NR = "A", "B", "TIE", "NR"
RESULTS = (A, B, TIE, NR)
LEGACY_SCOPE = "stage:"
PLANNER_SCOPE = "season:"

_LINE = re.compile(r"^\s*(\d{1,4})\s*[/\-]\s*(\d{1,2})\s*(?:in\s+)?\(?\s*(\d{1,3}(?:\.\d)?)\s*(?:ov(?:ers?)?)?\s*\)?\s*$",
                   re.IGNORECASE)


class ScoreError(ValueError):
    pass


class DuplicateScore(ScoreError):
    """The match already has a recorded scorecard (use the correction path)."""


@dataclass(frozen=True)
class Innings:
    runs: int
    wickets: int
    balls: int
    all_out: bool = False


@dataclass(frozen=True)
class ScoreRecord:
    team_a: str
    team_b: str
    a: Innings
    b: Innings
    scheduled_overs: int | None
    result: str


def parse_innings(text, *, all_out=False):
    """'142/6 20.0' (also '142-6 (18.3)', '142/6 in 18.3 ov') -> Innings.

    The figure after the point is balls (0-5), never a decimal fraction.
    """
    m = _LINE.match(str(text))
    if not m:
        raise ScoreError("Use runs/wickets and overs, for example `142/6 20.0`.")
    try:
        balls = ranking.overs_to_balls(m.group(3))
    except ranking.RankingError as exc:
        raise ScoreError(str(exc)) from None
    return Innings(int(m.group(1)), int(m.group(2)), balls, bool(all_out))


def balls_text(balls):
    return ranking.balls_to_overs(balls)


def validate(rec):
    """Raise ScoreError for impossible or self-contradicting scorecards."""
    if rec.result not in RESULTS:
        raise ScoreError("Choose a result: Team A won, Team B won, Tie or No result.")
    if ranking._key(rec.team_a) == ranking._key(rec.team_b):
        raise ScoreError("A team cannot play itself.")
    if rec.scheduled_overs is not None and not 1 <= rec.scheduled_overs <= 100:
        raise ScoreError("Scheduled overs must be 1 to 100.")
    sched = None if rec.scheduled_overs is None else rec.scheduled_overs * ranking.BALLS_PER_OVER
    for label, inn in (("Team A", rec.a), ("Team B", rec.b)):
        if min(inn.runs, inn.wickets, inn.balls) < 0:
            raise ScoreError(f"{label}: values cannot be negative.")
        if sched is not None and inn.balls > sched:
            raise ScoreError(f"{label}: {balls_text(inn.balls)} overs exceeds the scheduled {rec.scheduled_overs}.")
        if rec.result != NR and inn.balls <= 0:
            raise ScoreError(f"{label}: balls faced are required for a completed match.")
    if rec.result == A and rec.a.runs < rec.b.runs:
        raise ScoreError("Team A is recorded as the winner but scored fewer runs. Check the scores or the result.")
    if rec.result == B and rec.b.runs < rec.a.runs:
        raise ScoreError("Team B is recorded as the winner but scored fewer runs. Check the scores or the result.")
    if rec.result == TIE and rec.a.runs != rec.b.runs:
        raise ScoreError("A tie needs equal runs. Check the scores or the result.")
    return rec


def match_totals(rec):
    """``{team: {rs,wl,rc,wt[,bf,bb]}}`` for the ranking maths, or ``None`` for no result.

    ``bf``/``bb`` (balls faced/bowled) are present only when they can be known:
    an all-out innings with unknown scheduled overs leaves them out, which makes
    NRR unavailable instead of invented.
    """
    if rec.result == NR:
        return None
    sched = None if rec.scheduled_overs is None else rec.scheduled_overs * ranking.BALLS_PER_OVER

    def charged(inn):
        return sched if inn.all_out else inn.balls

    fa, fb = charged(rec.a), charged(rec.b)
    ta = {"rs": rec.a.runs, "wl": rec.a.wickets, "rc": rec.b.runs, "wt": rec.b.wickets}
    tb = {"rs": rec.b.runs, "wl": rec.b.wickets, "rc": rec.a.runs, "wt": rec.a.wickets}
    if fa is not None and fb is not None:
        ta.update(bf=fa, bb=fb)
        tb.update(bf=fb, bb=fa)
    return {rec.team_a: ta, rec.team_b: tb}


def winner_loser(rec):
    """(winner, loser) names, or ``None`` for a tie / no result."""
    if rec.result == A:
        return rec.team_a, rec.team_b
    if rec.result == B:
        return rec.team_b, rec.team_a
    return None


_RESULT_WORDS = {"a": A, "team a": A, "b": B, "team b": B, "tie": TIE, "tied": TIE, "draw": TIE,
                 "nr": NR, "no result": NR, "noresult": NR, "abandoned": NR}
_ALL_OUT_WORDS = {"": (False, False), "none": (False, False), "no": (False, False), "-": (False, False),
                  "a": (True, False), "b": (False, True), "both": (True, True), "ab": (True, True)}


def parse_form(team_a, team_b, a_text, b_text, overs_text, all_out_text, result_text):
    """Turn the +recordscore form fields into a validated ScoreRecord (ScoreError on any problem)."""
    result = _RESULT_WORDS.get(" ".join(str(result_text).split()).casefold())
    if result is None:
        raise ScoreError("Result must be A, B, Tie or NR (no result).")
    flags = _ALL_OUT_WORDS.get(str(all_out_text).strip().casefold())
    if flags is None:
        raise ScoreError("All out must be none, A, B or both.")
    overs_text = str(overs_text).strip()
    if overs_text in ("", "-", "n/a", "na"):
        overs = None
    elif overs_text.isdigit():
        overs = int(overs_text)
    else:
        raise ScoreError("Scheduled overs must be a whole number, or empty if unknown.")
    rec = ScoreRecord(team_a, team_b, parse_innings(a_text, all_out=flags[0]),
                      parse_innings(b_text, all_out=flags[1]), overs, result)
    return validate(rec)


def legacy_scope(stage_key):
    """Storage scope of one legacy stage (the trailing | keeps 'stage 1' apart from 'stage 10')."""
    return f"{LEGACY_SCOPE}{stage_key}|"


def legacy_match_key(group_key, team_a, team_b, occurrence):
    """Stable key of a legacy fixture: group + sorted team pair + n-th meeting (survives re-generation)."""
    first, second = sorted((ranking._key(team_a), ranking._key(team_b)))
    return f"{group_key}|{first}|{second}|{int(occurrence)}"


def describe(rec):
    """Compact, human-readable scorecard text."""
    def side(name, inn):
        return f"{name} {inn.runs}/{inn.wickets} ({balls_text(inn.balls)} ov{', all out' if inn.all_out else ''})"
    outcome = {A: f"{rec.team_a} won", B: f"{rec.team_b} won", TIE: "Tie", NR: "No result"}[rec.result]
    sched = "scheduled overs not set" if rec.scheduled_overs is None else f"{rec.scheduled_overs} scheduled overs"
    return f"{side(rec.team_a, rec.a)}  vs  {side(rec.team_b, rec.b)}\n{outcome} · {sched}"


# --------------------------------------------------------------------- storage

def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS recorded_scores (
        id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, competition TEXT NOT NULL,
        scope TEXT NOT NULL, match_key TEXT NOT NULL, team_a TEXT NOT NULL, team_b TEXT NOT NULL,
        a_runs INTEGER NOT NULL, a_wkts INTEGER NOT NULL, a_balls INTEGER NOT NULL, a_all_out INTEGER NOT NULL,
        b_runs INTEGER NOT NULL, b_wkts INTEGER NOT NULL, b_balls INTEGER NOT NULL, b_all_out INTEGER NOT NULL,
        scheduled_overs INTEGER, result TEXT NOT NULL, source_message_id INTEGER,
        revision INTEGER NOT NULL DEFAULT 1, recorded_by INTEGER, recorded_at REAL,
        updated_by INTEGER, updated_at REAL,
        UNIQUE (guild_id, competition, scope, match_key))""")
    db.execute("""CREATE TABLE IF NOT EXISTS recorded_score_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, competition TEXT NOT NULL,
        scope TEXT NOT NULL, match_key TEXT NOT NULL, action TEXT NOT NULL,
        old_json TEXT, new_json TEXT, actor_id INTEGER, at REAL)""")


def _payload(rec, source=None):
    return {"team_a": rec.team_a, "team_b": rec.team_b,
            "a": [rec.a.runs, rec.a.wickets, rec.a.balls, int(rec.a.all_out)],
            "b": [rec.b.runs, rec.b.wickets, rec.b.balls, int(rec.b.all_out)],
            "overs": rec.scheduled_overs, "result": rec.result, "source": source}


payload = _payload


def from_payload(p):
    """Inverse of ``payload`` (used for scorecards stored inside a tournament plan)."""
    a, b = p["a"], p["b"]
    return ScoreRecord(p["team_a"], p["team_b"], Innings(int(a[0]), int(a[1]), int(a[2]), bool(a[3])),
                       Innings(int(b[0]), int(b[1]), int(b[2]), bool(b[3])), p.get("overs"), p["result"])


def _from_row(row):
    (team_a, team_b, ar, aw, ab, ao, br, bw, bb, bo, overs, result, source) = row
    return ScoreRecord(team_a, team_b, Innings(ar, aw, ab, bool(ao)), Innings(br, bw, bb, bool(bo)),
                       overs, result), source


_COLUMNS = ("team_a,team_b,a_runs,a_wkts,a_balls,a_all_out,b_runs,b_wkts,b_balls,b_all_out,"
            "scheduled_overs,result,source_message_id")


def get(db, guild_id, competition, scope, match_key):
    """``(ScoreRecord, source_message_id, revision)`` or ``None``."""
    ensure(db)
    row = db.execute(f"SELECT {_COLUMNS},revision FROM recorded_scores "
                     "WHERE guild_id=? AND competition=? AND scope=? AND match_key=?",
                     (int(guild_id), competition, scope, str(match_key))).fetchone()
    if row is None:
        return None
    rec, source = _from_row(row[:-1])
    return rec, source, row[-1]


def _check_source(db, guild_id, competition, scope, match_key, source):
    """A linked import must belong to this server+competition and to no other record."""
    imp = db.execute("SELECT guild_id,COALESCE(competition,'MAIN TOURNAMENT') FROM stats_imports "
                     "WHERE source_message_id=?", (int(source),)).fetchone()
    if imp is None or int(imp[0]) != int(guild_id) or imp[1] != competition:
        raise ScoreError("That statistics import does not belong to this competition.")
    other = db.execute("SELECT scope,match_key FROM recorded_scores WHERE guild_id=? AND source_message_id=?",
                       (int(guild_id), int(source))).fetchone()
    if other and (other[0], other[1]) != (scope, str(match_key)):
        raise ScoreError("That statistics import is already linked to another match.")


def record(db, guild_id, competition, scope, match_key, rec, user_id, *, correct=False, source=None):
    """Store a scorecard.  Returns 'new', 'unchanged' or 'corrected'.

    An existing match raises DuplicateScore unless ``correct=True`` (the caller
    must have checked staff permission).  Every change is logged.
    """
    validate(rec)
    ensure(db)
    match_key = str(match_key)
    with db:
        old = get(db, guild_id, competition, scope, match_key)
        if old is not None and not correct:
            raise DuplicateScore("This match already has a recorded score. Choose it again to correct it.")
        keep = old[1] if old is not None else None
        # +rs may have removed the linked import since; a dead link must not block corrections.
        if keep is not None and source is None and not db.execute(
                "SELECT 1 FROM stats_imports WHERE source_message_id=?", (int(keep),)).fetchone():
            keep = None
        link = source if source is not None else keep
        if link is not None:
            _check_source(db, guild_id, competition, scope, match_key, link)
        new_payload = _payload(rec, link)
        if old is not None and _payload(old[0], old[1]) == new_payload:
            return "unchanged"
        now = time.time()
        values = (rec.team_a, rec.team_b, rec.a.runs, rec.a.wickets, rec.a.balls, int(rec.a.all_out),
                  rec.b.runs, rec.b.wickets, rec.b.balls, int(rec.b.all_out),
                  rec.scheduled_overs, rec.result, link)
        if old is None:
            marks = ",".join("?" * (4 + len(values)))
            db.execute(f"INSERT INTO recorded_scores (guild_id,competition,scope,match_key,{_COLUMNS},"
                       f"revision,recorded_by,recorded_at,updated_by,updated_at) VALUES ({marks},1,?,?,?,?)",
                       (int(guild_id), competition, scope, match_key, *values, user_id, now, user_id, now))
            action = "record"
        else:
            db.execute("UPDATE recorded_scores SET team_a=?,team_b=?,a_runs=?,a_wkts=?,a_balls=?,a_all_out=?,"
                       "b_runs=?,b_wkts=?,b_balls=?,b_all_out=?,scheduled_overs=?,result=?,source_message_id=?,"
                       "revision=revision+1,updated_by=?,updated_at=? "
                       "WHERE guild_id=? AND competition=? AND scope=? AND match_key=?",
                       (*values, user_id, now, int(guild_id), competition, scope, match_key))
            action = "correct"
        db.execute("INSERT INTO recorded_score_log (guild_id,competition,scope,match_key,action,old_json,new_json,"
                   "actor_id,at) VALUES (?,?,?,?,?,?,?,?,?)",
                   (int(guild_id), competition, scope, match_key, action,
                    None if old is None else json.dumps(_payload(old[0], old[1])),
                    json.dumps(new_payload), user_id, now))
    return "new" if old is None else "corrected"


def history(db, guild_id, competition, scope, match_key):
    ensure(db)
    return db.execute("SELECT action,old_json,new_json,actor_id,at FROM recorded_score_log "
                      "WHERE guild_id=? AND competition=? AND scope=? AND match_key=? ORDER BY id",
                      (int(guild_id), competition, scope, str(match_key))).fetchall()


def records(db, guild_id, competition, scope_prefix=""):
    """[(scope, match_key, ScoreRecord, source)] of one competition of one server."""
    ensure(db)
    rows = db.execute(f"SELECT scope,match_key,{_COLUMNS} FROM recorded_scores "
                      "WHERE guild_id=? AND competition=? AND substr(scope,1,?)=? ORDER BY id",
                      (int(guild_id), competition, len(scope_prefix), scope_prefix)).fetchall()
    return [(r[0], r[1], *_from_row(r[2:])) for r in rows]


# ------------------------------------------------------- legacy (+points) support

def linked_sources(db, guild_id, competition):
    """Raw-statistics imports replaced by a recorded scorecard (never counted twice)."""
    try:
        ensure(db)
        return {int(r[0]) for r in db.execute(
            "SELECT source_message_id FROM recorded_scores WHERE guild_id=? AND competition=? "
            "AND source_message_id IS NOT NULL", (int(guild_id), competition))}
    except sqlite3.Error:
        return set()


def legacy_match_totals(db, guild_id, competition):
    """Per-match team totals (keys normalised) of recorded legacy-stage scorecards."""
    out = []
    try:
        recs = records(db, guild_id, competition, LEGACY_SCOPE)
    except sqlite3.Error:
        return out
    for _scope, _key, rec, _source in recs:
        totals = match_totals(rec)
        if totals is not None:
            out.append({ranking._key(name): t for name, t in totals.items()})
    return out


def legacy_extra_results(db, guild_id, competition, stage_key=None):
    """``{team key: {'ties': n, 'nr': n}}`` from recorded legacy scorecards (not stored as W/L).

    Pass ``stage_key`` to count only that stage: tie/no-result points belong to one table.
    """
    counts = {}
    try:
        recs = records(db, guild_id, competition, legacy_scope(stage_key) if stage_key else LEGACY_SCOPE)
    except sqlite3.Error:
        return counts
    for _scope, _key, rec, _source in recs:
        if rec.result in (TIE, NR):
            for name in (rec.team_a, rec.team_b):
                row = counts.setdefault(ranking._key(name), {"ties": 0, "nr": 0})
                row["ties" if rec.result == TIE else "nr"] += 1
    return counts


def legacy_drawn_pairs(db, guild_id, competition, stage_key):
    """[(team a, team b)] of one stage's ties and no results: played, but stored as nobody's win."""
    try:
        recs = records(db, guild_id, competition, legacy_scope(stage_key))
    except sqlite3.Error:
        return []
    return [(rec.team_a, rec.team_b) for _scope, _key, rec, _source in recs if rec.result in (TIE, NR)]


def candidate_imports(db, guild_id, competition, team_a, team_b):
    """Unlinked raw-statistics imports of this competition played between exactly these two teams."""
    linked = linked_sources(db, guild_id, competition)
    wanted = {ranking._key(team_a), ranking._key(team_b)}
    found = []
    try:
        sources = db.execute("SELECT source_message_id FROM stats_imports WHERE guild_id=? "
                             "AND COALESCE(competition,'MAIN TOURNAMENT')=? ORDER BY source_message_id",
                             (int(guild_id), competition)).fetchall()
        for (source,) in sources:
            if int(source) in linked:
                continue
            names = {ranking._key(t) for (t,) in db.execute(
                "SELECT DISTINCT team_name FROM match_teams WHERE source_message_id=?", (source,))}
            if names == wanted:
                found.append(int(source))
    except sqlite3.Error:
        return []
    return found
