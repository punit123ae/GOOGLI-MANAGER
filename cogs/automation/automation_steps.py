"""The automation pipeline: what each step does and when it must stop and ask staff.

No Discord imports here. Every action that touches the rest of the bot goes through a `services`
object (implemented by cogs/automation/automation.py, faked in the tests), so the decisions below can be
tested on their own: idempotence, corrections, "never guess", competition isolation.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from cogs.tournaments import tournament_core as tc

MAIN = "MAIN TOURNAMENT"


@dataclass
class Outcome:
    state: str          # done / skipped / waiting / awaiting_approval
    note: str = ""


def done(note=""):
    return Outcome("done", note)


def skip(note=""):
    return Outcome("skipped", note)


def wait(note=""):
    return Outcome("waiting", note)


def ask_staff(note=""):
    return Outcome("awaiting_approval", note)


class StepError(RuntimeError):
    """A problem staff must look at (the job is retried a few times, then shown as failed with this text)."""


def approved(job) -> bool:
    return str(job["note"] or "").startswith("approved by staff")


class Pipeline:
    def __init__(self, core: tc.Core, services):
        self.core = core
        self.svc = services

    async def run(self, job) -> Outcome:
        match = self.core.match(job["match_uid"])
        if match is None:
            return skip("match no longer exists")
        if match["status"] == "cancelled" and job["step"] in tc.RESULT_STEPS:
            return skip("match was cancelled")
        handler = getattr(self, "step_" + job["step"])
        return await handler(match, job)

    # ---------------------------------------------------------------- result pipeline
    def _names(self, match):
        win = match["team_a"] if match["winner_key"] == match["team_a_key"] else match["team_b"]
        lose = match["team_b"] if win == match["team_a"] else match["team_a"]
        return win, lose

    async def step_results(self, match, job):
        if job["revision"] > 1:
            return skip("correction: the original result post is kept; use +rebuildresults to re-post")
        if not match["winner_key"]:
            raise StepError("no verified winner on record")
        win, lose = self._names(match)
        note = await self.svc.publish_result(match, win, lose)
        return done(note or "result posted")

    async def step_points_table(self, match, job):
        if not match["winner_key"]:
            raise StepError("no verified winner on record")
        win, lose = self._names(match)
        status, detail = await self.svc.record_points(match, win, lose, resync=job["revision"] > 1)
        if status in ("new", "corrected", "unchanged"):
            await self.svc.refresh_points_images(match["guild_id"])
            return done({"new": "points recorded", "corrected": "points corrected",
                         "unchanged": "points already correct"}[status])
        if status == "duplicate":
            stored = await self.svc.stored_points_winner(match)
            if stored is not None and stored != match["winner_key"]:
                raise StepError("the points table already holds a DIFFERENT winner for this match; "
                                "fix it with +editresult or approve a correction, then retry")
            return done("already in the points table")
        raise StepError(detail or f"points table refused the result ({status})")

    async def step_stats_import(self, match, job):
        source = match["stats_source_id"]
        if source and await self.svc.stats_imported(match["guild_id"], source):
            return done("statistics already imported")
        if not source:
            return wait("waiting for the raw statistics message of this match")
        competition = self.svc.stats_competition(match)
        if not await self.svc.competition_exists(match["guild_id"], competition):
            raise StepError(f"competition {competition} is not available in this server")
        if not approved(job):
            ok, why = await self.svc.stats_identity_ok(match, source)
            if not ok:
                return ask_staff(f"cannot confirm this stats message belongs to the match: {why}")
            if self.core.config(match["guild_id"], "competition") is None:
                return ask_staff(f"no automation competition is set; will import into "
                                 f"{await self.svc.competition_label(match['guild_id'], competition)}")
        note = await self.svc.import_stats(match, source, competition)
        return done(note or "statistics imported")

    async def step_fielding(self, match, job):
        source = match["stats_source_id"]
        if not source:
            return skip("no imported match to sync")
        if await self.svc.channel_live_tracked(match["channel_id"]):
            return skip("this stadium was live-tracked, catches are already counted")
        rows = await self.svc.fielding_rows(match["guild_id"], source)
        if not rows:
            return skip("no catch records were imported for this match")
        applied = await self.svc.apply_fielding(match["guild_id"], source, rows)
        return done("fielding synchronized" if applied else "fielding was already synchronized")

    async def step_leaderboards(self, match, job):
        return done(await self.svc.refresh_leaderboards(match["guild_id"]) or "leaderboards refreshed")

    async def step_predictions_score(self, match, job):
        number = match["prediction_number"] or await self.svc.find_prediction(match)
        if number is None:
            return skip("this match has no prediction entry")
        if match["prediction_number"] != number:
            self.core.attach(match["match_uid"], prediction_number=number)
        note = await self.svc.score_predictions(match, number)
        return done(note or "prediction results published")

    async def step_qualification(self, match, job):
        return done(await self.svc.refresh_qualification(match) or "qualification recalculated")

    async def step_match_report(self, match, job):
        return done(await self.svc.post_report(match) or "report posted")

    # ---------------------------------------------------------------- lifecycle steps
    async def step_predictions_open(self, match, job):
        if match["status"] in ("completed", "cancelled"):
            return skip(f"match is {match['status']}")
        if match["prediction_number"]:
            return done("prediction entry already exists")
        number = await self.svc.open_prediction(match)
        if number is None:
            return skip("a team is not registered, so no prediction entry was made")
        self.core.attach(match["match_uid"], prediction_number=number)
        return done(f"prediction entry #{number} created")

    async def step_predictions_close(self, match, job):
        if not match["prediction_number"]:
            return skip("no prediction entry")
        await self.svc.close_prediction(match, match["prediction_number"])
        return done("predictions closed")

    async def step_announce_status(self, match, job):
        return done(await self.svc.announce_status(match) or "announced")


# ---------------------------------------------------------------- reading the existing schedule
def read_fixtures(guild_id: int, group_db: str = "groups_schedule.db", reserve_path: str | Path | None = None,
                  reserve_numbers: dict | None = None) -> list[dict]:
    """Regular fixtures (numbered exactly like +schedule) and reserved matches, as registry input.

    Match numbers come from the same stage blocks +schedule uses, so the numbers can never disagree.
    """
    from cogs.matches.matchnumbers import stage_blocks   # lazy: matchnumbers needs discord
    out: list[dict] = []
    if not Path(group_db).is_file():
        return out
    conn = sqlite3.connect(group_db)
    conn.row_factory = sqlite3.Row
    try:
        stadium = {tc.norm(r["team_name"]): int(r["channel_id"]) for r in conn.execute(
            "SELECT team_name, channel_id FROM team_home_stadiums WHERE guild_id=?", (guild_id,))}
        for stage_key, stage_name, start, _count, _reserve_ids in stage_blocks(conn, guild_id):
            rows = conn.execute(
                "SELECT f.group_key, f.day_no, f.team_one, f.team_two FROM generated_fixtures f "
                "JOIN group_styles g ON g.guild_id=f.guild_id AND g.group_key=f.group_key "
                "WHERE f.guild_id=? AND instr(f.group_key, ?)=1 ORDER BY f.day_no, g.position, f.id",
                (guild_id, stage_key + "::")).fetchall()
            for offset, r in enumerate(rows):
                out.append(dict(kind="regular", stage_key=stage_key, stage_name=stage_name, group_key=r["group_key"],
                                round_no=int(r["day_no"]), match_no=start + offset,
                                team_a=r["team_one"], team_b=r["team_two"],
                                team_a_key=tc.norm(r["team_one"]), team_b_key=tc.norm(r["team_two"]),
                                channel_id=stadium.get(tc.norm(r["team_one"]))))
        if reserve_path and Path(reserve_path).is_file():
            numbers = reserve_numbers or {}
            res = sqlite3.connect(reserve_path)
            try:
                for rid, a, b, stage in res.execute(
                        "SELECT id, reserving_team, opposing_team, stage_name FROM reservations ORDER BY id"):
                    out.append(dict(kind="reserve", stage_key=tc.norm(stage), stage_name=stage, group_key="",
                                    round_no=0, match_no=numbers.get(int(rid)), team_a=a, team_b=b,
                                    team_a_key=tc.norm(a), team_b_key=tc.norm(b), reservation_id=int(rid),
                                    channel_id=stadium.get(tc.norm(a))))
            except sqlite3.Error:
                pass
            finally:
                res.close()
    finally:
        conn.close()
    return out


# ---------------------------------------------------------------- the worker's single unit of work
async def execute(core: tc.Core, pipeline: Pipeline, job) -> str:
    """Run one claimed job and record the outcome. Returns the final state (or 'retry')."""
    try:
        outcome = await pipeline.run(job)
    except Exception as exc:                       # any failure is recorded; successful steps are never redone
        text = f"{type(exc).__name__}: {exc}" if not isinstance(exc, StepError) else str(exc)
        return core.fail(job["job_id"], text)
    core.finish(job["job_id"], outcome.state, outcome.note)
    return outcome.state


async def drain(core: tc.Core, pipeline: Pipeline, limit: int = 200) -> int:
    """Run every runnable job (used by the worker loop and the tests)."""
    ran = 0
    while ran < limit:
        job = core.claim()
        if job is None:
            break
        await execute(core, pipeline, job)
        ran += 1
    return ran
