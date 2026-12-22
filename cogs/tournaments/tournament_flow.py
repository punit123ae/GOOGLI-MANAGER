"""Durable, opt-in tournament-only actions. No legacy automation worker is used."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime
import json
import sqlite3
import time
from zoneinfo import ZoneInfo
from cogs.tournaments import tournament_planner as planner

FEATURES = {
    "schedule": "Post schedule", "open": "Open matches",
    "lock": "Lock stadium after raw stats", "stats": "Import raw stats",
    "winner": "Detect winner from scorecard", "results": "Publish results", "points": "Publish points tables",
    "highest": "Highest Runs", "wickets": "Highest Wickets", "fantasy": "Most Fantasy Points",
}
MODES = ("automatic", "approval", "stopped")
# Read-only OCR work uses the winner toggle, not a separate user-facing mode.
def mode_feature(feature):
    return "winner" if feature=="winner_scan" else feature

def feature_label(feature):
    return "Read scorecard" if feature=="winner_scan" else FEATURES[feature]

CHANNELS = {
    "schedule": "Schedule", "stats": "Raw stats report", "results": "Results",
    "points": "Points tables", "leaderboards": "All leaderboard images", "highest": "Highest Runs", "wickets": "Highest Wickets",
    "fantasy": "Most Fantasy Points", "approvals": "Automation log / approvals",
}


def group_name(group):
    if group is None:
        return "Knockout"
    return chr(64+group) if group <= 26 else str(group)


def match_numbers(plan):
    """Absolute, stable match numbers in the old round/group order."""
    result={}
    offset=0
    for stage in plan["stages"]:
        ordered=sorted(stage["fixtures"],key=lambda f:(f["round"],f["group"] or 0,int(f["id"].split("-M")[-1])))
        result.update({f["id"]:offset+i for i,f in enumerate(ordered,1)})
        offset += planner.fixture_count(stage)
    return result


def match_no(plan, fixture_id):
    try:
        return match_numbers(plan)[fixture_id]
    except KeyError as exc:
        raise planner.PlanError("Unknown match.") from exc


def rounds(plan):
    return [(s, r) for s in plan["stages"] for r in sorted({f["round"] for f in s["fixtures"]})]


def current_rounds(plan, today=None):
    """Only the next uncompleted round per competition stage is released."""
    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    for stage in plan["stages"]:
        pending = [f for f in stage["fixtures"] if f["winner"] is None]
        if not pending:
            continue
        rnd = min(f["round"] for f in pending)
        due = next(f["date"] for f in pending if f["round"] == rnd)
        if due is None or date.fromisoformat(due) <= today:
            yield stage, rnd


def table_pages(stage, max_rows):
    """Rows for the exact existing +points image renderer, including form."""
    if stage["kind"] != "league" or stage["entrants"] is None:
        return []
    output = []
    for group in range(1, stage["groups"]+1):
        rows = []
        method = planner.table_method(stage)
        official = planner.standings(stage, group)
        # A finalized tournament can show the requested ranking as an alternate
        # view, but its official stage, qualifiers and downstream rounds do not change.
        if method != planner.stage_method(stage):
            alternate = dict(stage, ranking=method,
                             tie_orders={str(group): [r["team"] for r in official]})
            standings = planner.standings(alternate, group)
        else:
            standings = official
        for row in standings:
            history = ["W" if f["winner"]==row["team"] else "L"
                       for f in sorted(stage["fixtures"],key=lambda f:(f["round"],f["id"]))
                       if f["winner"] and row["team"] in (f["a"],f["b"])]
            item={"team_name":row["team"], "matches_won":row["wins"], "matches_lost":row["losses"],
                  "points":row["points"],"history":history[-5:]}
            for metric in ("rpwr","nrr"):
                if metric in row:
                    item[metric]=row[metric]
            rows.append(item)
        for i in range(0,len(rows),max_rows):
            label = group_name(group)
            if len(rows)>max_rows:
                label += f" ({i//max_rows+1}/{(len(rows)+max_rows-1)//max_rows})"
            output.append((group,i//max_rows,label,rows[i:i+max_rows]))
    return output


def identify_fixture(plan, released, channel_id, user_ids, rosters):
    """Fail closed on ambiguous repeats, unknown players, or only one team's roster.

    released is the list of fixture IDs and actual published home stadiums,
    excluding already linked raw-stat sources. Never infer a result from stats.
    """
    uids = {int(u) for u in user_ids}
    if len(uids) < 2:
        return None
    candidates = []
    for fid, cid in released:
        if cid != channel_id:
            continue
        try:
            stage, f = planner.find_match(plan,fid)
        except planner.PlanError:
            continue
        a = set(rosters.get(f["a"].casefold(),()))
        b = set(rosters.get(f["b"].casefold(),()))
        if uids <= a|b and uids&a and uids&b and not (a&b):
            candidates.append((stage,f))
    return candidates[0] if len(candidates)==1 else None


class FlowStore:
    """Server and season-scoped jobs; unique keys avoid repeated deliveries."""
    def __init__(self,path):
        self.path=str(path)
        with self.tx() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS planner_flow_config(
                    guild INTEGER,key TEXT,value TEXT NOT NULL,PRIMARY KEY(guild,key));
                CREATE TABLE IF NOT EXISTS planner_flow_jobs(
                    id INTEGER PRIMARY KEY,guild INTEGER,season INTEGER,feature TEXT,work_key TEXT,
                    payload TEXT,state TEXT,note TEXT DEFAULT '', UNIQUE(guild,season,feature,work_key));
                CREATE TABLE IF NOT EXISTS planner_flow_posts(
                    guild INTEGER,season INTEGER,post_key TEXT,channel INTEGER,message INTEGER,
                    PRIMARY KEY(guild,season,post_key));
                CREATE TABLE IF NOT EXISTS planner_flow_release(
                    guild INTEGER,season INTEGER,fixture TEXT,channel INTEGER,released_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(guild,season,fixture));
                CREATE TABLE IF NOT EXISTS planner_flow_raw(
                    guild INTEGER,season INTEGER,fixture TEXT,source INTEGER UNIQUE,channel INTEGER,
                    PRIMARY KEY(guild,season,fixture));
                CREATE TABLE IF NOT EXISTS planner_flow_scorecards(
                    guild INTEGER,season INTEGER,fixture TEXT,source INTEGER UNIQUE,digest TEXT,
                    UNIQUE(guild,digest));
            """)
            if "released_at" not in {r[1] for r in db.execute("PRAGMA table_info(planner_flow_release)")}:
                db.execute("ALTER TABLE planner_flow_release ADD COLUMN released_at REAL NOT NULL DEFAULT 0")
            # Interrupted remote sends must be reviewed, not replayed blindly.
            db.execute("UPDATE planner_flow_jobs SET state='error',note='Interrupted; verify Discord before retrying' WHERE state='running'")

    class Transaction:
        def __init__(self,path):
            self.path=path
        def __enter__(self):
            self.db=sqlite3.connect(self.path)
            self.db.row_factory=sqlite3.Row
            self.db.execute("BEGIN IMMEDIATE")
            return self.db
        def __exit__(self,typ,val,tb):
            try:
                self.db.rollback() if typ else self.db.commit()
            finally:
                self.db.close()
    def tx(self):
        return self.Transaction(self.path)
    def get(self,guild,key,default=None):
        with closing(sqlite3.connect(self.path)) as db:
            row=db.execute("SELECT value FROM planner_flow_config WHERE guild=? AND key=?",(guild,key)).fetchone()
        return json.loads(row[0]) if row else default
    def put(self,guild,key,value):
        with self.tx() as db:
            db.execute("INSERT INTO planner_flow_config VALUES(?,?,?) ON CONFLICT(guild,key) DO UPDATE SET value=excluded.value",(guild,key,json.dumps(value)))
    def mode(self,guild,feature):
        return self.get(guild,"mode:"+mode_feature(feature),"stopped")
    def set_mode(self,guild,feature,mode):
        if feature not in FEATURES or mode not in MODES:
            raise ValueError("Unknown automation setting.")
        with self.tx() as db:
            db.execute("INSERT INTO planner_flow_config VALUES(?,?,?) ON CONFLICT(guild,key) DO UPDATE SET value=excluded.value",(guild,"mode:"+feature,json.dumps(mode)))
            if mode != "automatic":
                # Switching away from auto stops all unstarted automatic work.
                db.execute("UPDATE planner_flow_jobs SET state=?,note='' WHERE guild=? AND feature=? AND state='pending' AND json_extract(payload,'$.manual') IS NOT 1",
                           ("approval" if mode=="approval" else "stopped",guild,feature))
            if mode=="stopped":
                db.execute("UPDATE planner_flow_jobs SET state='stopped' WHERE guild=? AND feature=? AND state='approval'",(guild,feature))
                if feature=="winner":
                    db.execute("UPDATE planner_flow_jobs SET state='stopped' WHERE guild=? AND feature='winner_scan' AND state='pending'",(guild,))
            elif mode=="automatic":
                db.execute("UPDATE planner_flow_jobs SET state='pending' WHERE guild=? AND feature=? AND state='approval'",(guild,feature))
    RESET_TABLES=("planner_flow_config","planner_flow_jobs","planner_flow_posts","planner_flow_release",
                  "planner_flow_raw","planner_flow_scorecards")
    def reset_summary(self,guild):
        """Row counts that Reset Automation would remove for one server."""
        with self.tx() as db:
            counts={t:db.execute(f"SELECT count(*) FROM {t} WHERE guild=?",(guild,)).fetchone()[0] for t in self.RESET_TABLES}
            counts["seasons"]=db.execute("SELECT count(*) FROM seasons WHERE guild_id=?",(guild,)).fetchone()[0]
        return counts
    def reset(self,guild):
        """Atomically delete one server's tournament and automation data.

        Tournament plans, modes, channels, competition mappings, jobs,
        approvals, published-message references, releases, raw-stat links and
        scorecard reservations go. Nothing is touched for other servers, and
        statistics, teams, roles and stadium settings live in other tables.
        The season counter is advanced first so a deleted season id is never
        reused by the next tournament.
        """
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS planner_season_counter (id INTEGER PRIMARY KEY CHECK (id=1), last INTEGER NOT NULL)")
            highest=db.execute("SELECT COALESCE(MAX(id),0) FROM seasons").fetchone()[0]
            db.execute("INSERT INTO planner_season_counter(id,last) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET last=MAX(last,excluded.last)",(highest,))
            removed={t:db.execute(f"DELETE FROM {t} WHERE guild=?",(guild,)).rowcount for t in self.RESET_TABLES}
            db.execute("DELETE FROM active WHERE guild_id=?",(guild,))
            removed["seasons"]=db.execute("DELETE FROM seasons WHERE guild_id=?",(guild,)).rowcount
        return removed
    @staticmethod
    def _retired(db,season):
        """True for a season id that existed once and was deleted by a reset."""
        try:
            last=db.execute("SELECT last FROM planner_season_counter WHERE id=1").fetchone()
            if not last or season>last[0]:
                return False
            return not db.execute("SELECT 1 FROM seasons WHERE id=?",(season,)).fetchone()
        except sqlite3.OperationalError:
            return False
    def enqueue(self,guild,season,feature,key,payload,manual=False):
        if mode_feature(feature) not in FEATURES:
            raise ValueError("Unknown feature.")
        payload=dict(payload,manual=manual)
        with self.tx() as db:
            # A reset or replacement may have retired this season while a worker
            # pass was still running; never create jobs for a dead season.
            if self._retired(db,season):
                return None
            row=db.execute("SELECT value FROM planner_flow_config WHERE guild=? AND key=?",(guild,"mode:"+mode_feature(feature))).fetchone()
            mode=json.loads(row[0]) if row else "stopped"
            if not manual and mode=="stopped":
                return None
            state="pending" if manual or mode=="automatic" or feature=="winner_scan" else "approval"
            db.execute("INSERT OR IGNORE INTO planner_flow_jobs(guild,season,feature,work_key,payload,state) VALUES(?,?,?,?,?,?)",
                       (guild,season,feature,key,json.dumps(payload),state))
            existing=db.execute("SELECT * FROM planner_flow_jobs WHERE guild=? AND season=? AND feature=? AND work_key=?",(guild,season,feature,key)).fetchone()
            if manual and existing["state"] in ("stopped","rejected","approval"):
                db.execute("UPDATE planner_flow_jobs SET state='pending',payload=?,note='' WHERE id=?",(json.dumps(payload),existing["id"]))
            return existing["id"]
    def rows(self,guild,season,states=None,limit=100):
        with self.tx() as db:
            query="SELECT * FROM planner_flow_jobs WHERE guild=? AND season=?"
            args=[guild,season]
            if states:
                query+=" AND state IN ("+",".join("?" for _ in states)+")"
                args+=list(states)
            return [dict(r) for r in db.execute(query+" ORDER BY id DESC LIMIT ?",(*args,limit))]
    def done(self,guild,season,feature,key):
        with self.tx() as db:
            return bool(db.execute("SELECT 1 FROM planner_flow_jobs WHERE guild=? AND season=? AND feature=? AND work_key=? AND state='done'",(guild,season,feature,key)).fetchone())
    def claim(self,guild,season):
        with self.tx() as db:
            row=db.execute("SELECT * FROM planner_flow_jobs WHERE guild=? AND season=? AND state='pending' AND (json_extract(payload,'$.due') IS NULL OR json_extract(payload,'$.due')<=?) ORDER BY id LIMIT 1",(guild,season,time.time())).fetchone()
            if not row:
                return None
            db.execute("UPDATE planner_flow_jobs SET state='running' WHERE id=?",(row["id"],))
            return dict(row)
    def finish(self,job,state,note=""):
        with self.tx() as db:
            db.execute("UPDATE planner_flow_jobs SET state=?,note=? WHERE id=? AND state='running'",(state,str(note)[:400],job["id"]))
    def decide(self,guild,season,job_id,approve):
        with self.tx() as db:
            return bool(db.execute("UPDATE planner_flow_jobs SET state=?,payload=json_set(payload,'$.approved',?) WHERE id=? AND guild=? AND season=? AND state='approval'",
                                   ("pending" if approve else "rejected",int(approve),job_id,guild,season)).rowcount)
    def defer_approval(self,job):
        with self.tx() as db:
            return bool(db.execute("UPDATE planner_flow_jobs SET state='approval',note='Mode changed; review detected winner' WHERE id=? AND state='running'",(job["id"],)).rowcount)

    def reserve_scorecard(self,guild,season,fixture,source,digest):
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO planner_flow_scorecards VALUES(?,?,?,?,?)",(guild,season,fixture,source,digest))
            row=db.execute("SELECT guild,season,fixture,digest FROM planner_flow_scorecards WHERE source=?",(source,)).fetchone()
            return bool(row and tuple(row)==(guild,season,fixture,digest))

    def scorecard_reserved(self,guild,season,fixture,source,digest):
        with self.tx() as db:
            return bool(db.execute("SELECT 1 FROM planner_flow_scorecards WHERE guild=? AND season=? AND fixture=? AND source=? AND digest=?",
                                   (guild,season,fixture,source,digest)).fetchone())

    def leaderboard_posts(self,guild,season):
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT post_key FROM planner_flow_posts WHERE guild=? AND season=? AND post_key LIKE 'lb:%'",(guild,season))]
    def retry(self,guild,season,job_id):
        # Only explicit operator action may retry a failed operation.
        with self.tx() as db:
            return bool(db.execute("UPDATE planner_flow_jobs SET state='pending',note='' WHERE id=? AND guild=? AND season=? AND state='error'",
                                   (job_id,guild,season)).rowcount)
    def post(self,guild,season,key):
        with self.tx() as db:
            row=db.execute("SELECT channel,message FROM planner_flow_posts WHERE guild=? AND season=? AND post_key=?",(guild,season,key)).fetchone()
            return tuple(row) if row else None
    def schedule_post(self,guild,season,channel,message):
        with self.tx() as db:
            row=db.execute("SELECT post_key FROM planner_flow_posts WHERE guild=? AND season=? AND channel=? AND message=? AND post_key LIKE 'schedule:%'",
                           (guild,season,channel,message)).fetchone()
            return row[0] if row else None

    def save_post(self,guild,season,key,channel,message):
        with self.tx() as db:
            db.execute("INSERT INTO planner_flow_posts VALUES(?,?,?,?,?) ON CONFLICT(guild,season,post_key) DO UPDATE SET channel=excluded.channel,message=excluded.message",
                       (guild,season,key,channel,message))
    def release(self,guild,season,fixtures):
        with self.tx() as db:
            db.executemany("INSERT OR IGNORE INTO planner_flow_release(guild,season,fixture,channel,released_at) VALUES(?,?,?,?,?)",
                           [(guild,season,fid,cid,time.time()) for fid,cid in fixtures])
            # A re-posted schedule may move a match to another stadium. Follow it
            # until raw statistics have been linked to the match.
            db.executemany("UPDATE planner_flow_release SET channel=? WHERE guild=? AND season=? AND fixture=? AND channel!=? "
                           "AND NOT EXISTS (SELECT 1 FROM planner_flow_raw b WHERE b.guild=? AND b.season=? AND b.fixture=?)",
                           [(cid,guild,season,fid,cid,guild,season,fid) for fid,cid in fixtures])
    def released_at(self,guild,season,fixture):
        with self.tx() as db:
            row=db.execute("SELECT released_at FROM planner_flow_release WHERE guild=? AND season=? AND fixture=?",(guild,season,fixture)).fetchone()
            return float(row[0]) if row else 0.0
    def released(self,guild,season,channel=None,unlinked=False):
        with self.tx() as db:
            query="SELECT r.fixture,r.channel FROM planner_flow_release r WHERE r.guild=? AND r.season=?"
            args=[guild,season]
            if channel is not None:
                query+=" AND r.channel=?"
                args.append(channel)
            if unlinked:
                query+=" AND NOT EXISTS (SELECT 1 FROM planner_flow_raw b WHERE b.guild=r.guild AND b.season=r.season AND b.fixture=r.fixture)"
            return [tuple(r) for r in db.execute(query,args)]
    def raw_binding(self,guild,season,fixture):
        with self.tx() as db:
            row=db.execute("SELECT source,channel FROM planner_flow_raw WHERE guild=? AND season=? AND fixture=?",
                           (guild,season,fixture)).fetchone()
            return tuple(row) if row else None

    def raw_fixture(self,guild,season,source):
        with self.tx() as db:
            row=db.execute("SELECT fixture FROM planner_flow_raw WHERE guild=? AND season=? AND source=?",
                           (guild,season,source)).fetchone()
            return row[0] if row else None

    def bind_raw(self,guild,season,fixture,source,channel):
        with self.tx() as db:
            # Stand-alone FlowStore tests lack a season table. In production,
            # never bind a source to a replaced or reset season.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='active'").fetchone():
                if not db.execute("SELECT 1 FROM active WHERE guild_id=? AND season_id=?",(guild,season)).fetchone():
                    return False
            return bool(db.execute("INSERT OR IGNORE INTO planner_flow_raw VALUES(?,?,?,?,?)",
                                   (guild,season,fixture,source,channel)).rowcount)
