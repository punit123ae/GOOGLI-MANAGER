"""Shared tournament lifecycle service for GOOGLI MANAGER (no Discord imports).

One small SQLite database (automation.db) holds:
  * tc_matches   - one row per scheduled match with a STABLE internal id (match_uid)
  * tc_events    - append-only event log (match scheduled / started / completed ...)
  * tc_jobs      - persistent automation queue, one row per (match, step, result revision)
  * tc_settings  - per-server automation mode for each feature (disabled / approval / automatic)
  * tc_config    - per-server options (log channel, competition, ...)

Everything is keyed by guild_id, so one server's automation can never touch another's.
Existing cogs keep their own tables; this module only links them together.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing

DB_PATH = "automation.db"

# ---------------------------------------------------------------- vocabulary
FEATURES = {
    "results": "Automatic results",
    "stats_import": "Automatic statistics import",
    "fielding": "Automatic fielding sync",
    "points_table": "Automatic points-table updates",
    "leaderboards": "Automatic leaderboards",
    "predictions": "Automatic predictions",
    "qualification": "Automatic qualification updates",
    "match_reports": "Automatic match reports",
    "announcements": "Automatic announcements",
}
MODES = ("disabled", "approval", "automatic")
DEFAULT_MODE = "disabled"          # nothing changes for a server until staff opt in

STATUSES = ("upcoming", "reserved", "live", "completed", "postponed", "cancelled")
_ALLOWED = {
    "upcoming": {"reserved", "live", "completed", "postponed", "cancelled"},
    "reserved": {"upcoming", "live", "completed", "postponed", "cancelled"},
    "live": {"completed", "postponed", "cancelled", "reserved", "upcoming"},
    "postponed": {"upcoming", "reserved", "live", "completed", "cancelled"},
    "completed": {"upcoming", "reserved", "live", "cancelled"},   # a verified correction may reopen
    "cancelled": {"upcoming", "reserved"},
}

# step -> (feature, steps that must be done/skipped first)
RESULT_STEPS = {
    "results": ("results", ()),
    "points_table": ("points_table", ("results",)),
    "stats_import": ("stats_import", ()),
    "fielding": ("fielding", ("stats_import",)),
    "leaderboards": ("leaderboards", ("points_table", "stats_import")),
    "predictions_score": ("predictions", ("stats_import",)),
    "qualification": ("qualification", ("points_table",)),
    "match_report": ("match_reports", ("points_table", "stats_import")),
}
LIFECYCLE_STEPS = {
    "predictions_open": ("predictions", ()),
    "predictions_close": ("predictions", ()),
    "announce_status": ("announcements", ()),
}
STEP_INFO = {**RESULT_STEPS, **LIFECYCLE_STEPS}
STEP_LABEL = {
    "results": "Result published",
    "points_table": "Points table updated",
    "stats_import": "Statistics imported",
    "fielding": "Fielding synchronized",
    "leaderboards": "Leaderboard refreshed",
    "predictions_score": "Prediction results published",
    "qualification": "Qualification scenarios updated",
    "match_report": "Match report posted",
    "predictions_open": "Prediction entry created",
    "predictions_close": "Predictions closed",
    "announce_status": "Status announcement posted",
}
STEP_ORDER = list(RESULT_STEPS) + list(LIFECYCLE_STEPS)

DONE_STATES = ("done", "skipped")
OPEN_STATES = ("pending", "running", "waiting", "awaiting_approval")
MAX_ATTEMPTS = 3
BACKOFF = (30, 120, 600)           # seconds before attempt 2, 3 and the last retry
LEASE_SECONDS = 300


def norm(value) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def connect(path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS tc_matches (
    match_uid TEXT PRIMARY KEY,
    guild_id INTEGER NOT NULL,
    fixture_key TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'regular',
    stage_key TEXT NOT NULL DEFAULT '',
    stage_name TEXT NOT NULL DEFAULT '',
    group_key TEXT NOT NULL DEFAULT '',
    round_no INTEGER NOT NULL DEFAULT 0,
    match_no INTEGER,
    team_a TEXT NOT NULL,
    team_b TEXT NOT NULL,
    team_a_key TEXT NOT NULL,
    team_b_key TEXT NOT NULL,
    channel_id INTEGER,
    reservation_id INTEGER,
    competition TEXT NOT NULL DEFAULT 'MAIN TOURNAMENT',
    season TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'upcoming',
    winner_key TEXT,
    result_revision INTEGER NOT NULL DEFAULT 0,
    result_source_id INTEGER,
    result_text TEXT,
    stats_source_id INTEGER,
    prediction_number INTEGER,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    UNIQUE (guild_id, fixture_key)
);
CREATE INDEX IF NOT EXISTS tc_matches_no ON tc_matches (guild_id, match_no);
CREATE INDEX IF NOT EXISTS tc_matches_channel ON tc_matches (guild_id, channel_id, status);
CREATE TABLE IF NOT EXISTS tc_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    match_uid TEXT,
    event TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tc_events_match ON tc_events (guild_id, match_uid, id);
CREATE TABLE IF NOT EXISTS tc_jobs (
    job_id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    match_uid TEXT NOT NULL,
    step TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0,
    lease_until REAL,
    note TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    UNIQUE (guild_id, match_uid, step, revision)
);
CREATE INDEX IF NOT EXISTS tc_jobs_state ON tc_jobs (state, next_try);
CREATE TABLE IF NOT EXISTS tc_settings (
    guild_id INTEGER NOT NULL, feature TEXT NOT NULL, mode TEXT NOT NULL,
    PRIMARY KEY (guild_id, feature)
);
CREATE TABLE IF NOT EXISTS tc_config (
    guild_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (guild_id, key)
);
"""


class Core:
    """All state changes go through here; every write is one short IMMEDIATE transaction."""

    def __init__(self, path: str | None = None):
        self.path = path or DB_PATH
        with closing(connect(self.path)) as db:
            db.executescript(SCHEMA)

    # ------------------------------------------------------------ plumbing
    def _tx(self):
        return _Tx(self.path)

    def _row(self, sql, args=()):
        with closing(connect(self.path)) as db:
            return db.execute(sql, args).fetchone()

    def _rows(self, sql, args=()):
        with closing(connect(self.path)) as db:
            return db.execute(sql, args).fetchall()

    # ------------------------------------------------------------ settings / config
    def mode(self, guild_id: int, feature: str) -> str:
        row = self._row("SELECT mode FROM tc_settings WHERE guild_id=? AND feature=?", (int(guild_id), feature))
        return row["mode"] if row and row["mode"] in MODES else DEFAULT_MODE

    def modes(self, guild_id: int) -> dict:
        saved = {r["feature"]: r["mode"] for r in
                 self._rows("SELECT feature, mode FROM tc_settings WHERE guild_id=?", (int(guild_id),))}
        return {f: (saved.get(f) if saved.get(f) in MODES else DEFAULT_MODE) for f in FEATURES}

    def set_mode(self, guild_id: int, feature: str, mode: str) -> None:
        if feature not in FEATURES or mode not in MODES:
            raise ValueError("unknown feature or mode")
        with self._tx() as db:
            db.execute("INSERT INTO tc_settings (guild_id, feature, mode) VALUES (?,?,?) "
                       "ON CONFLICT(guild_id, feature) DO UPDATE SET mode=excluded.mode",
                       (int(guild_id), feature, mode))

    def config(self, guild_id: int, key: str, default=None):
        row = self._row("SELECT value FROM tc_config WHERE guild_id=? AND key=?", (int(guild_id), key))
        return row["value"] if row else default

    def set_config(self, guild_id: int, key: str, value) -> None:
        with self._tx() as db:
            if value is None:
                db.execute("DELETE FROM tc_config WHERE guild_id=? AND key=?", (int(guild_id), key))
            else:
                db.execute("INSERT INTO tc_config (guild_id, key, value) VALUES (?,?,?) "
                           "ON CONFLICT(guild_id, key) DO UPDATE SET value=excluded.value",
                           (int(guild_id), key, str(value)))

    # ------------------------------------------------------------ match registry
    @staticmethod
    def fixture_key(kind, stage_key, group_key, round_no, team_a_key, team_b_key, reservation_id=None) -> str:
        if kind == "reserve" and reservation_id is not None:
            return f"reserve|{int(reservation_id)}"
        pair = "|".join(sorted((norm(team_a_key), norm(team_b_key))))
        return f"{norm(stage_key)}|{norm(group_key)}|{int(round_no)}|{pair}"

    def register_fixtures(self, guild_id: int, fixtures: list[dict], competition: str = "MAIN TOURNAMENT",
                          season: str = "") -> dict:
        """Create or refresh registry rows. Never duplicates: the fixture key is unique per server.

        Returns {'created': [uid...], 'updated': n, 'unchanged': n}.  Known matches keep their uid,
        status and results; only the derived fields (number, venue, teams' display names) are refreshed.
        """
        now = time.time()
        created, updated, unchanged = [], 0, 0
        with self._tx() as db:
            for f in fixtures:
                key = self.fixture_key(f.get("kind", "regular"), f.get("stage_key", ""), f.get("group_key", ""),
                                       f.get("round_no", 0), f["team_a_key"], f["team_b_key"], f.get("reservation_id"))
                old = db.execute("SELECT * FROM tc_matches WHERE guild_id=? AND fixture_key=?",
                                 (int(guild_id), key)).fetchone()
                values = (f.get("match_no"), f["team_a"], f["team_b"], f.get("channel_id"),
                          f.get("reservation_id"), f.get("stage_name", ""))
                if old is None:
                    uid = uuid.uuid4().hex
                    status = "reserved" if f.get("kind") == "reserve" else "upcoming"
                    db.execute(
                        "INSERT INTO tc_matches (match_uid, guild_id, fixture_key, kind, stage_key, stage_name, group_key,"
                        " round_no, match_no, team_a, team_b, team_a_key, team_b_key, channel_id, reservation_id,"
                        " competition, season, status, created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (uid, int(guild_id), key, f.get("kind", "regular"), f.get("stage_key", ""),
                         f.get("stage_name", ""), f.get("group_key", ""), int(f.get("round_no", 0)), f.get("match_no"),
                         f["team_a"], f["team_b"], norm(f["team_a_key"]), norm(f["team_b_key"]), f.get("channel_id"),
                         f.get("reservation_id"), competition, season, status, now, now))
                    db.execute("INSERT INTO tc_events (guild_id, match_uid, event, payload, created) VALUES (?,?,?,?,?)",
                               (int(guild_id), uid, "match_reserved" if status == "reserved" else "match_scheduled",
                                json.dumps({"match_no": f.get("match_no")}), now))
                    created.append(uid)
                elif (old["match_no"], old["team_a"], old["team_b"], old["channel_id"], old["reservation_id"],
                      old["stage_name"]) != values:
                    db.execute("UPDATE tc_matches SET match_no=?, team_a=?, team_b=?, channel_id=?, reservation_id=?,"
                               " stage_name=?, updated=? WHERE match_uid=?", (*values, now, old["match_uid"]))
                    updated += 1
                else:
                    unchanged += 1
        return {"created": created, "updated": updated, "unchanged": unchanged}

    def match(self, match_uid: str):
        return self._row("SELECT * FROM tc_matches WHERE match_uid=?", (match_uid,))

    def find_by_number(self, guild_id: int, match_no: int, stage_key: str | None = None):
        sql = "SELECT * FROM tc_matches WHERE guild_id=? AND match_no=? AND status!='cancelled'"
        args = [int(guild_id), int(match_no)]
        if stage_key:
            sql += " AND stage_key=?"
            args.append(norm(stage_key))
        return self._rows(sql + " ORDER BY match_uid", args)

    def find_by_teams(self, guild_id: int, team_a_key: str, team_b_key: str, open_only: bool = True):
        pair = sorted((norm(team_a_key), norm(team_b_key)))
        rows = self._rows("SELECT * FROM tc_matches WHERE guild_id=? AND status!='cancelled' ORDER BY match_no",
                          (int(guild_id),))
        out = [r for r in rows if sorted((r["team_a_key"], r["team_b_key"])) == pair]
        if open_only:
            out = [r for r in out if r["status"] != "completed"]
        return out

    def open_matches_in_channel(self, guild_id: int, channel_id: int):
        return self._rows("SELECT * FROM tc_matches WHERE guild_id=? AND channel_id=? "
                          "AND status IN ('upcoming','reserved','live') ORDER BY match_no", (int(guild_id), int(channel_id)))

    def matches(self, guild_id: int, status: str | None = None, limit: int = 50):
        if status:
            return self._rows("SELECT * FROM tc_matches WHERE guild_id=? AND status=? ORDER BY match_no LIMIT ?",
                              (int(guild_id), status, limit))
        return self._rows("SELECT * FROM tc_matches WHERE guild_id=? ORDER BY match_no LIMIT ?", (int(guild_id), limit))

    def set_status(self, match_uid: str, status: str, reason: str = "") -> bool:
        """Move a match to a new status. Returns True when it changed; illegal moves raise ValueError."""
        if status not in STATUSES:
            raise ValueError("unknown status")
        with self._tx() as db:
            row = db.execute("SELECT guild_id, status FROM tc_matches WHERE match_uid=?", (match_uid,)).fetchone()
            if row is None:
                raise KeyError(match_uid)
            if row["status"] == status:
                return False
            if status not in _ALLOWED[row["status"]]:
                raise ValueError(f"a {row['status']} match cannot become {status}")
            now = time.time()
            db.execute("UPDATE tc_matches SET status=?, updated=? WHERE match_uid=?", (status, now, match_uid))
            db.execute("INSERT INTO tc_events (guild_id, match_uid, event, payload, created) VALUES (?,?,?,?,?)",
                       (row["guild_id"], match_uid, f"match_{status}", json.dumps({"reason": reason}), now))
        return True

    def attach(self, match_uid: str, **fields) -> None:
        allowed = {"stats_source_id", "prediction_number", "result_source_id", "channel_id", "competition", "season"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot attach {sorted(bad)}")
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._tx() as db:
            db.execute(f"UPDATE tc_matches SET {sets}, updated=? WHERE match_uid=?",
                       (*fields.values(), time.time(), match_uid))

    # ------------------------------------------------------------ results
    def record_result(self, match_uid: str, winner_key: str, source_id: int | None = None, text: str | None = None):
        """Register a verified result. Returns (revision, kind) with kind in new / corrected / unchanged.

        The same winner twice is 'unchanged' (no second pipeline). A different winner bumps the revision,
        which gives every dependent step a fresh job so nothing is counted twice or left stale.
        """
        with self._tx() as db:
            row = db.execute("SELECT * FROM tc_matches WHERE match_uid=?", (match_uid,)).fetchone()
            if row is None:
                raise KeyError(match_uid)
            winner = norm(winner_key)
            if winner not in (row["team_a_key"], row["team_b_key"]):
                raise ValueError("winner is not one of this match's teams")
            now = time.time()
            if row["result_revision"] and row["winner_key"] == winner:
                if source_id and not row["result_source_id"]:
                    db.execute("UPDATE tc_matches SET result_source_id=? WHERE match_uid=?", (source_id, match_uid))
                return row["result_revision"], "unchanged"
            revision = int(row["result_revision"]) + 1
            kind = "new" if revision == 1 else "corrected"
            db.execute("UPDATE tc_matches SET winner_key=?, result_revision=?, status='completed', result_source_id=COALESCE(?,result_source_id),"
                       " result_text=COALESCE(?,result_text), updated=? WHERE match_uid=?",
                       (winner, revision, source_id, text, now, match_uid))
            if kind == "corrected":     # older, unfinished work must not run on the old result
                db.execute("UPDATE tc_jobs SET state='cancelled', note='superseded by a result correction', updated=? "
                           "WHERE match_uid=? AND revision<? AND revision>0 AND state IN ('pending','waiting','awaiting_approval')",
                           (now, match_uid, revision))
            ev = "result_verified" if kind == "new" else "result_corrected"
            db.execute("INSERT INTO tc_events (guild_id, match_uid, event, payload, created) VALUES (?,?,?,?,?)",
                       (row["guild_id"], match_uid, ev, json.dumps({"winner": winner, "revision": revision}), now))
            return revision, kind

    # ------------------------------------------------------------ events
    def log_event(self, guild_id: int, match_uid: str | None, event: str, payload: dict | None = None) -> None:
        with self._tx() as db:
            db.execute("INSERT INTO tc_events (guild_id, match_uid, event, payload, created) VALUES (?,?,?,?,?)",
                       (int(guild_id), match_uid, event, json.dumps(payload or {}), time.time()))

    def events(self, guild_id: int, match_uid: str | None = None, limit: int = 30):
        if match_uid:
            return self._rows("SELECT * FROM tc_events WHERE guild_id=? AND match_uid=? ORDER BY id DESC LIMIT ?",
                              (int(guild_id), match_uid, limit))
        return self._rows("SELECT * FROM tc_events WHERE guild_id=? ORDER BY id DESC LIMIT ?", (int(guild_id), limit))

    # ------------------------------------------------------------ jobs
    def enqueue(self, guild_id: int, match_uid: str, step: str, revision: int = 0, mode: str | None = None) -> tuple:
        """Create the job for one step. Safe to call twice: the unique key returns the existing job.

        Returns (job_id, created). The first state follows the server's mode for the step's feature:
        disabled -> skipped, approval -> awaiting_approval, automatic -> pending.
        """
        if step not in STEP_INFO:
            raise ValueError(f"unknown step {step}")
        feature = STEP_INFO[step][0]
        mode = mode or self.mode(guild_id, feature)
        state = {"disabled": "skipped", "approval": "awaiting_approval"}.get(mode, "pending")
        note = "automation disabled for this step" if state == "skipped" else ""
        now = time.time()
        with self._tx() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO tc_jobs (guild_id, match_uid, step, revision, state, note, created, updated) "
                "VALUES (?,?,?,?,?,?,?,?)", (int(guild_id), match_uid, step, int(revision), state, note, now, now))
            created = cur.rowcount == 1
            row = db.execute("SELECT job_id FROM tc_jobs WHERE guild_id=? AND match_uid=? AND step=? AND revision=?",
                             (int(guild_id), match_uid, step, int(revision))).fetchone()
        return row["job_id"], created

    def enqueue_result_pipeline(self, guild_id: int, match_uid: str, revision: int) -> list[int]:
        ids = []
        for step in RESULT_STEPS:
            job_id, _ = self.enqueue(guild_id, match_uid, step, revision)
            ids.append(job_id)
        return ids

    def job(self, job_id: int):
        return self._row("SELECT * FROM tc_jobs WHERE job_id=?", (int(job_id),))

    def jobs_for(self, guild_id: int, match_uid: str, revision: int | None = None):
        if revision is None:
            return self._rows("SELECT * FROM tc_jobs WHERE guild_id=? AND match_uid=? ORDER BY revision, job_id",
                              (int(guild_id), match_uid))
        return self._rows("SELECT * FROM tc_jobs WHERE guild_id=? AND match_uid=? AND (revision=? OR revision=0) "
                          "ORDER BY job_id", (int(guild_id), match_uid, int(revision)))

    def _deps_ok(self, db, job) -> bool:
        deps = RESULT_STEPS.get(job["step"], ((), ()))[1]
        for dep in deps:
            row = db.execute("SELECT state FROM tc_jobs WHERE guild_id=? AND match_uid=? AND step=? AND revision=?",
                             (job["guild_id"], job["match_uid"], dep, job["revision"])).fetchone()
            if row is None or row["state"] not in DONE_STATES:
                return False
        return True

    def claim(self, now: float | None = None):
        """Take the next runnable job (pending, due, dependencies satisfied). One runner per match at a time."""
        now = now or time.time()
        with self._tx() as db:
            rows = db.execute("SELECT * FROM tc_jobs WHERE state='pending' AND next_try<=? ORDER BY job_id", (now,)).fetchall()
            for job in rows:
                busy = db.execute("SELECT 1 FROM tc_jobs WHERE match_uid=? AND guild_id=? AND state='running'",
                                  (job["match_uid"], job["guild_id"])).fetchone()
                if busy or not self._deps_ok(db, job):
                    continue
                db.execute("UPDATE tc_jobs SET state='running', attempts=attempts+1, lease_until=?, updated=? WHERE job_id=?",
                           (now + LEASE_SECONDS, now, job["job_id"]))
                return db.execute("SELECT * FROM tc_jobs WHERE job_id=?", (job["job_id"],)).fetchone()
        return None

    def finish(self, job_id: int, state: str, note: str = "") -> None:
        if state not in ("done", "skipped", "waiting", "awaiting_approval", "cancelled"):
            raise ValueError("bad finish state")
        with self._tx() as db:
            db.execute("UPDATE tc_jobs SET state=?, note=?, lease_until=NULL, updated=? WHERE job_id=?",
                       (state, note[:500], time.time(), int(job_id)))

    def fail(self, job_id: int, error: str, now: float | None = None) -> str:
        """Record a failure. Retries automatically with backoff, then stays 'failed' for staff."""
        now = now or time.time()
        with self._tx() as db:
            row = db.execute("SELECT attempts FROM tc_jobs WHERE job_id=?", (int(job_id),)).fetchone()
            attempts = int(row["attempts"]) if row else MAX_ATTEMPTS
            if attempts < MAX_ATTEMPTS:
                db.execute("UPDATE tc_jobs SET state='pending', next_try=?, note=?, lease_until=NULL, updated=? WHERE job_id=?",
                           (now + BACKOFF[min(attempts - 1, len(BACKOFF) - 1)], error[:500], now, int(job_id)))
                return "retry"
            db.execute("UPDATE tc_jobs SET state='failed', note=?, lease_until=NULL, updated=? WHERE job_id=?",
                       (error[:500], now, int(job_id)))
            return "failed"

    def retry(self, job_id: int) -> bool:
        """Staff retry: only a failed / waiting / cancelled-by-error step is re-run; done steps are never repeated."""
        with self._tx() as db:
            cur = db.execute("UPDATE tc_jobs SET state='pending', attempts=0, next_try=0, note='retry requested', updated=? "
                             "WHERE job_id=? AND state IN ('failed','waiting')", (time.time(), int(job_id)))
            return cur.rowcount == 1

    def approve(self, job_id: int) -> bool:
        with self._tx() as db:
            cur = db.execute("UPDATE tc_jobs SET state='pending', next_try=0, note='approved by staff', updated=? "
                             "WHERE job_id=? AND state='awaiting_approval'", (time.time(), int(job_id)))
            return cur.rowcount == 1

    def reject(self, job_id: int) -> bool:
        with self._tx() as db:
            cur = db.execute("UPDATE tc_jobs SET state='skipped', note='rejected by staff', updated=? "
                             "WHERE job_id=? AND state IN ('awaiting_approval','waiting','failed')", (time.time(), int(job_id)))
            return cur.rowcount == 1

    def wake(self, guild_id: int, match_uid: str, step: str) -> int:
        """Move a waiting step (e.g. 'waiting for raw stats') back to pending."""
        with self._tx() as db:
            cur = db.execute("UPDATE tc_jobs SET state='pending', next_try=0, updated=? WHERE guild_id=? AND match_uid=? "
                             "AND step=? AND state='waiting'", (time.time(), int(guild_id), match_uid, step))
            return cur.rowcount

    def recover(self, now: float | None = None) -> int:
        """After a restart: jobs that were 'running' go back to pending (their lease died with the process)."""
        now = now or time.time()
        with self._tx() as db:
            cur = db.execute("UPDATE tc_jobs SET state='pending', next_try=0, note='resumed after restart', lease_until=NULL, "
                             "updated=? WHERE state='running'", (now,))
            return cur.rowcount

    def counts(self, guild_id: int) -> dict:
        return {r["state"]: r["n"] for r in self._rows(
            "SELECT state, COUNT(*) n FROM tc_jobs WHERE guild_id=? GROUP BY state", (int(guild_id),))}

    def next_due(self):
        """Time of the earliest pending job that can actually run.

        A job behind a failed, waiting or unapproved dependency stays 'pending' with a past next_try.
        Counting it would make the worker wake every second until staff act (which wakes it anyway).
        """
        with closing(connect(self.path)) as db:
            for job in db.execute("SELECT * FROM tc_jobs WHERE state='pending' ORDER BY next_try"):
                if self._deps_ok(db, job):
                    return job["next_try"]
        return None

    def has_runnable(self) -> bool:
        return self._row("SELECT 1 FROM tc_jobs WHERE state='pending' LIMIT 1") is not None


class _Tx:
    """BEGIN IMMEDIATE ... COMMIT around a short write; rolls back on any error."""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        self.db = connect(self.path)
        self.db.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db.close()
        return False


# ---------------------------------------------------------------- identity helpers (pure)
def identify_by_players(candidates, rosters: dict, user_ids, min_share: float = 0.6):
    """Decide which open match a group of players belongs to.

    candidates: registry rows. rosters: {team_key: set(user_ids)}.
    A match is accepted only when at least one player of EACH team appears and at least `min_share`
    of the known players belong to the two squads. Returns (match, reason): exactly one acceptable
    match gives (row, None); zero or several give (None, why) so staff can confirm instead of guessing.
    """
    ids = {int(u) for u in user_ids}
    if not ids:
        return None, "no players to identify the match from"
    good = []
    for row in candidates:
        a, b = rosters.get(row["team_a_key"], set()), rosters.get(row["team_b_key"], set())
        in_a, in_b = ids & a, ids & b
        if in_a and in_b and len(in_a | in_b) / len(ids) >= min_share:
            good.append(row)
    if len(good) == 1:
        return good[0], None
    if not good:
        return None, "the players do not match both squads of any open match in this channel"
    return None, "more than one open match fits these players: " + ", ".join(f"#{r['match_no']}" for r in good)
