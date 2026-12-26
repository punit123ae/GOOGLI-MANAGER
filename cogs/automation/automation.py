"""Automation: connects schedules, results, statistics, points, predictions and analytics.

Staff commands:   +automation  (dashboard)   +automation sync | matches | log | retry | approve | skip |
                  result | status | competition | catchhours | channel
Everything is per server and OFF until staff switch a feature to "approval" or "automatic".
Existing commands keep working exactly as before; this cog listens to them and to the match events.

Design: tournament_core.py (registry + persistent queue)  <-  automation_steps.py (what each step does)
        <-  this file (Discord glue, dashboard, listeners).  No other cog imports this one.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
import time
import types
from pathlib import Path

import discord
from discord.ext import commands

from cogs.tournaments import competitions as comps
from cogs.tournaments import comp_settings
from cogs.tournaments import tournament_core as tc
from cogs.automation.automation_steps import Pipeline, StepError, drain, read_fixtures
from cogs.admin.utility import owner_or_whitelisted

log = logging.getLogger(__name__)

HANDCRICKET_BOT_ID = 753191385296928808
TEAM_DB = "team_registration.db"
RESULT_COMMANDS = {"result", "addresult", "syncresult", "editresult", "editteams", "editmatchno", "autoresult",
                   "rebuildresults", "resetpt", "setpt"}
SCHEDULE_COMMANDS = {"generateschedule", "creatematchups", "setteamgroups", "createnewstage", "deletegroupteams",
                     "reservenumbers"}
LIVE_PROBE_SECONDS = 600
MODE_ICON = {"disabled": "⚪", "approval": "🟡", "automatic": "🟢"}
STATE_ICON = {"done": "✓", "skipped": "–", "failed": "✗", "pending": "…", "running": "…", "waiting": "⏳",
              "awaiting_approval": "✋", "cancelled": "⊘"}


def _norm(value):
    return tc.norm(value)


def _short_key(key: str) -> str:
    return _norm(str(key).split("::", 1)[-1])


async def is_staff(ctx_or_member_ctx) -> bool:
    ctx = ctx_or_member_ctx
    perms = getattr(getattr(ctx, "author", None), "guild_permissions", None)
    if perms is not None and (perms.manage_guild or perms.administrator):
        return True
    try:
        return bool(await owner_or_whitelisted(ctx, command_name="automation", app_owner=True))
    except Exception:
        return False


# ======================================================================= services used by the pipeline
class BotServices:
    """Every call into the rest of the bot lives here, so the pipeline itself stays testable."""

    def __init__(self, cog: "Automation"):
        self.cog = cog
        self.bot = cog.bot

    # ---- helpers
    def guild(self, guild_id):
        guild = self.bot.get_guild(int(guild_id))
        if guild is None:
            raise StepError("the bot is not in this server right now")
        return guild

    def results_channel(self, guild):
        cog = self.bot.get_cog("ResultsCog")
        channel_id = (cog.result_channels.get(str(guild.id)) if cog else None)
        channel = guild.get_channel(int(channel_id)) if channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    def channel_for(self, guild, key):
        configured = self.cog.core.config(guild.id, key)
        channel = guild.get_channel(int(configured)) if configured else None
        return channel if isinstance(channel, discord.TextChannel) else self.results_channel(guild)

    @staticmethod
    def result_body(match, win, lose):
        margin = (match["result_text"] or "won the match").strip()
        return f"# __Match {match['match_no']}__\n**{win} vs {lose}**\n\n> ***{win} {margin}***"

    @staticmethod
    def synthetic_source(match) -> int:
        """Stable publication id for results with no scorecard message (never clashes with real snowflakes)."""
        return match["result_source_id"] or -int(match["match_uid"][:14], 16)

    # ---- results & points
    async def publish_result(self, match, win, lose):
        guild = self.guild(match["guild_id"])
        channel = self.results_channel(guild)
        if channel is None:
            raise StepError("no results channel configured: use +setresultchannel #channel")
        if match["match_no"] is None:
            raise StepError("this match has no match number yet")
        from cogs.matches.result_identity import publisher_for
        sent = await publisher_for(self.bot).publish(
            guild.id, self.synthetic_source(match), match["match_no"], channel, self.bot.user.id,
            self.result_body(match, win, lose), allowed_mentions=discord.AllowedMentions.none())
        return f"posted in {channel.mention}" if sent is not None else "this result was already posted"

    def _points_cog(self):
        cog = self.bot.get_cog("PointsTable")
        if cog is None:
            raise StepError("the points table is not loaded")
        return cog, sys.modules[type(cog).__module__]

    async def record_points(self, match, win, lose, resync):
        cog, mod = self._points_cog()
        stage = mod.get_active_stage(match["guild_id"])
        if not stage or _norm(stage[0]) != _norm(match["stage_key"]):
            want = match["stage_name"] or match["stage_key"]
            return "error", (f"the active points stage is {stage[1] if stage else 'not set'}, but this match belongs to "
                             f"{want}. Run `+pointsstage {want}` and retry")
        text = self.result_body(match, win, lose)
        status, _no, _w, _l, detail = cog._process_result_text(match["guild_id"], self.bot.user.id, text, resync)
        return ("error" if status == "skip" else status), detail

    async def stored_points_winner(self, match):
        cog, mod = self._points_cog()
        conn = mod.connect_points_db()
        try:
            row = conn.execute("SELECT winner_team_key FROM imported_match_results WHERE guild_id=? AND "
                               "stage_scope IN ('',?) AND match_no=? ORDER BY stage_scope DESC LIMIT 1",
                               (match["guild_id"], match["stage_key"], str(match["match_no"]))).fetchone()
        finally:
            conn.close()
        return _short_key(row["winner_team_key"]) if row else None

    async def refresh_points_images(self, guild_id):
        cog, _ = self._points_cog()
        await cog._sync_points_images(int(guild_id))

    # ---- statistics
    async def stats_imported(self, guild_id, source):
        return self.bot.db.execute("SELECT 1 FROM stats_imports WHERE source_message_id=? AND guild_id=?",
                                   (int(source), int(guild_id))).fetchone() is not None

    async def competition_exists(self, guild_id, competition):
        return competition in comps.catalog(self.bot.db, int(guild_id))

    async def competition_label(self, guild_id, competition):
        return comps.label(self.bot.db, int(guild_id), competition)

    def stats_competition(self, match):
        points = self.bot.get_cog("PointsTable")
        stage = match["stage_key"]
        if stage and points is not None:
            key = points._stage_competition(match["guild_id"], stage)
            if key is None:
                raise StepError("This legacy stage has no active verified competition. Use +competition linkstage.")
            return key
        return match["competition"]

    def rosters(self, guild_id, team_keys):
        """{normalized team name: set(user ids)} from the approved team registrations."""
        out = {}
        if not Path(TEAM_DB).is_file():
            return out
        conn = sqlite3.connect(TEAM_DB)
        conn.row_factory = sqlite3.Row
        try:
            for team in conn.execute("SELECT id, name, captain_id, vice_captain_id FROM registered_teams "
                                     "WHERE guild_id=? AND LOWER(status)='approved'", (int(guild_id),)):
                key = _norm(team["name"])
                if key not in team_keys:
                    continue
                ids = {int(team["captain_id"])}
                if team["vice_captain_id"]:
                    ids.add(int(team["vice_captain_id"]))
                ids |= {int(r[0]) for r in conn.execute("SELECT user_id FROM team_players WHERE team_id=?", (team["id"],))}
                out[key] = ids
        finally:
            conn.close()
        return out

    async def _stats_message(self, match, source):
        guild = self.guild(match["guild_id"])
        channel = guild.get_channel(int(match["channel_id"] or 0))
        if channel is None:
            raise StepError("the match's stadium channel is gone")
        try:
            return await channel.fetch_message(int(source))
        except discord.NotFound:
            raise StepError("the raw statistics message was deleted")

    async def stats_identity_ok(self, match, source):
        from cogs.statistics.stats import parse_raw_stats
        message = await self._stats_message(match, source)
        try:
            rows = parse_raw_stats(message.content)
        except ValueError as exc:
            return False, str(exc)
        rosters = self.rosters(match["guild_id"], {match["team_a_key"], match["team_b_key"]})
        found, why = tc.identify_by_players([match], rosters, [r[0] for r in rows])
        return (found is not None), (why or "")

    async def import_stats(self, match, source, competition):
        from cogs.statistics.stats import parse_raw_stats
        stats = self.bot.get_cog("Stats")
        if stats is None:
            raise StepError("the statistics cog is not loaded")
        try:
            settings = comp_settings.require(self.bot.db, match["guild_id"], competition)
        except comp_settings.NotConfigured as exc:
            raise StepError(str(exc)) from exc
        message = await self._stats_message(match, source)
        rows = parse_raw_stats(message.content)
        guild = self.guild(match["guild_id"])
        catch_points, catch_counts, catch_opp, note = {}, {}, {}, "catch points not included (set +automation catchhours)"
        hours = int(self.cog.core.config(guild.id, "catch_hours", "0") or 0)
        if hours > 0 and settings.fielding_enabled:
            shim = types.SimpleNamespace(channel=message.channel, guild=guild)
            catch_points, catch_counts, catch_opp = await stats.scan_recent_catches(shim, hours)
            note = f"catch sync {hours}h included"
        if not settings.fielding_enabled:
            note = ""
        snapshot = stats._match_team_snapshot(guild.id, [r[0] for r in rows])
        try:
            stats.store_import(int(source), guild.id, self.bot.user.id, competition, rows, catch_counts, catch_opp, snapshot)
        except comp_settings.NotConfigured as exc:
            raise StepError(str(exc)) from exc
        except sqlite3.IntegrityError:
            return "already imported"
        imported = f"{len(rows)} players imported into {comps.label(self.bot.db, guild.id, competition)}"
        return f"{imported}; {note}" if note else imported

    # ---- fielding
    async def channel_live_tracked(self, channel_id):
        tracker = self.bot.get_cog("CatchTracker")
        return bool(tracker and channel_id in tracker.enabled_channels)

    async def fielding_rows(self, guild_id, source):
        tracker = self.bot.get_cog("CatchTracker")
        if tracker is None or tracker._is_match_synced(source):
            return []
        return tracker._match_fielding_rows(guild_id, source)

    async def apply_fielding(self, guild_id, source, rows):
        return bool(self.bot.get_cog("CatchTracker")._apply_match_sync(guild_id, source, rows))

    # ---- leaderboards / qualification / reports
    async def refresh_leaderboards(self, guild_id):
        db = self.bot.db
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS lb_stats_revision (guild_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 0)")
            db.execute("INSERT INTO lb_stats_revision (guild_id, revision) VALUES (?,1) "
                       "ON CONFLICT(guild_id) DO UPDATE SET revision=revision+1", (int(guild_id),))
        return "leaderboard data refreshed (rankings are read live from the updated statistics)"

    async def refresh_qualification(self, match):
        qualify = self.bot.get_cog("Qualify")
        if qualify is None or qualify.compare is None:
            return "qualification not loaded; nothing to update"
        guild = self.guild(match["guild_id"])
        shim = types.SimpleNamespace(guild=guild)
        parts = []
        for name in (match["team_a"], match["team_b"]):
            try:
                data = await qualify._data(shim, {"name": name}, want_team=False)
            except Exception as exc:
                parts.append(f"{name}: unavailable ({type(exc).__name__})")
                continue
            if data is None:
                parts.append(f"{name}: not in a group of the active stage")
                continue
            row = next((r for r in data["table"] if r["name"] == name), None)
            if row:
                parts.append(f"{name}: {row['status'][0].title()} ({row['chance'] * 100:.0f}%)")
        return "; ".join(parts) or "no qualification data"

    async def post_report(self, match):
        guild = self.guild(match["guild_id"])
        channel = self.channel_for(guild, "report_channel")
        if channel is None:
            raise StepError("no report or results channel configured")
        win = match["team_a"] if match["winner_key"] == match["team_a_key"] else match["team_b"]
        embed = discord.Embed(title=f"Match {match['match_no']} · {match['team_a']} vs {match['team_b']}",
                              description=f"🏆 **{win}** {match['result_text'] or 'won the match'}",
                              color=discord.Color.gold())
        stats = await self._top_lines(match)
        if stats:
            embed.add_field(name="Top performers", value=stats, inline=False)
        imported = self.bot.db.execute("SELECT competition FROM stats_imports WHERE guild_id=? AND source_message_id=?",
                                       (guild.id, match["stats_source_id"])).fetchone()
        label = comps.label(self.bot.db, guild.id, imported[0] or comps.MAIN) if imported else None
        embed.set_footer(text=f"{label} · automated report" if label else "Automated report")
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        return f"posted in {channel.mention}"

    async def _top_lines(self, match):
        preds = self.bot.get_cog("Predictions")
        if preds is None or not match["stats_source_id"]:
            return ""
        a, b = self._team_rows(match)
        if not a or not b:
            return ""
        ra, rb = preds._roster(a), preds._roster(b)
        _sid, stats = preds._stats_for_match(match["guild_id"], ra, rb, int(match["stats_source_id"]))
        if not stats:
            return ""
        _tops, ranked = preds.rank_tops(stats, set(ra), set(rb))
        lines = []
        for cat, title in (("runs", "Runs"), ("wickets", "Wickets"), ("fantasy", "Fantasy")):
            if ranked.get(cat):
                uid, value = ranked[cat][0]
                lines.append(f"**{title}:** <@{uid}> ({value:g})")
        return "\n".join(lines)

    # ---- predictions
    def _team_rows(self, match):
        preds = self.bot.get_cog("Predictions")
        if preds is None or preds.compare is None:
            return None, None
        rows = preds.compare.core.db.execute(
            "SELECT * FROM registered_teams WHERE guild_id=? AND LOWER(status)='approved'", (match["guild_id"],)).fetchall()
        by = {_norm(r["name"]): r for r in rows}
        return by.get(match["team_a_key"]), by.get(match["team_b_key"])

    async def find_prediction(self, match):
        a, b = self._team_rows(match)
        if not a or not b:
            return None
        pair = sorted((int(a["id"]), int(b["id"])))
        taken = {r["prediction_number"] for r in self.cog.core._rows(
            "SELECT prediction_number FROM tc_matches WHERE guild_id=? AND prediction_number IS NOT NULL "
            "AND match_uid!=?", (match["guild_id"], match["match_uid"]))}
        for row in self.bot.db.execute("SELECT * FROM predict_matches WHERE guild_id=? ORDER BY number",
                                       (match["guild_id"],)):
            if int(row["number"]) not in taken and sorted((int(row["team_a_id"]), int(row["team_b_id"]))) == pair:
                return int(row["number"])        # the oldest entry of this pairing that no other fixture owns
        return None

    async def open_prediction(self, match):
        preds = self.bot.get_cog("Predictions")
        a, b = self._team_rows(match)
        if preds is None or not a or not b:
            return None
        db = self.bot.db
        number = db.execute("SELECT COALESCE(MAX(number),0) FROM predict_matches WHERE guild_id=?",
                            (match["guild_id"],)).fetchone()[0] + 1
        db.execute("INSERT INTO predict_matches (guild_id, number, team_a_id, team_b_id, added_by) VALUES (?,?,?,?,?)",
                   (match["guild_id"], number, int(a["id"]), int(b["id"]), self.bot.user.id))
        db.commit()
        guild = self.guild(match["guild_id"])
        row = db.execute("SELECT * FROM predict_matches WHERE guild_id=? AND number=?", (guild.id, number)).fetchone()
        fallback = self.channel_for(guild, "predict_channel")
        try:
            await preds._thread_for(guild, row, fallback)
        except Exception:
            log.warning("prediction thread could not be created for match %s", match["match_no"], exc_info=True)
        return number

    async def close_prediction(self, match, number):
        self.bot.db.execute("UPDATE predict_matches SET closed=1 WHERE guild_id=? AND number=?",
                            (match["guild_id"], int(number)))
        self.bot.db.commit()

    async def score_predictions(self, match, number):
        preds = self.bot.get_cog("Predictions")
        guild = self.guild(match["guild_id"])
        row = self.bot.db.execute("SELECT * FROM predict_matches WHERE guild_id=? AND number=?",
                                  (guild.id, int(number))).fetchone()
        a, b = self._team_rows(match)
        if preds is None or row is None or not a or not b:
            raise StepError("prediction entry or teams are unavailable")
        # The prediction entry may list the teams in the other order than the fixture.
        row_a = preds._team_by_id(row["team_a_id"])
        row_b = preds._team_by_id(row["team_b_id"])
        winner_team = _norm(match["winner_key"])
        winner = 0 if _norm(row_a["name"]) == winner_team else 1 if _norm(row_b["name"]) == winner_team else None
        if winner is None:
            raise StepError("the prediction entry's teams do not match this fixture")
        ra, rb = preds._roster(row_a), preds._roster(row_b)
        from cogs import predictions as predmod
        tops = {cat: [] for cat, _t, _l in predmod.CATS}
        if match["stats_source_id"]:
            _sid, stats = preds._stats_for_match(guild.id, ra, rb, int(match["stats_source_id"]))
            if stats:
                tops, _ranked = preds.rank_tops(stats, set(ra), set(rb))
        fallback = self.channel_for(guild, "predict_channel")
        if fallback is None:
            raise StepError("no prediction or results channel configured")
        job, board = preds.store_result(guild.id, row, row_a, row_b, int(number),
                                        {"winner": winner, "tops": tops}, fallback.id)
        return f"{len(board)} predictions scored; result card queued"

    async def announce_status(self, match):
        guild = self.guild(match["guild_id"])
        channel = self.channel_for(guild, "announce_channel")
        if channel is None:
            raise StepError("no announcement or results channel configured")
        icons = {"cancelled": "❌ cancelled", "postponed": "⏸️ postponed", "live": "🔴 is live",
                 "upcoming": "🗓️ is back on the schedule", "reserved": "📌 has been reserved"}
        text = icons.get(match["status"])
        if not text:
            return "nothing to announce"
        await channel.send(f"**Match {match['match_no']}** · {match['team_a']} vs {match['team_b']} {text}.",
                           allowed_mentions=discord.AllowedMentions.none())
        return f"announced in {channel.mention}"


# ======================================================================= the cog
class Automation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.core = tc.Core()
        self.services = BotServices(self)
        self.pipeline = Pipeline(self.core, self.services)
        self.wake = asyncio.Event()
        self.task = None
        self.stadiums: dict[int, set[int]] = {}      # guild -> stadium channel ids with open matches
        self.active: set[int] = set()                # guilds where any feature is switched on
        self.probe: dict[int, float] = {}            # channel -> last live-identification attempt
        self.touched: set[tuple[int, str, int]] = set()
        self.subscribers: dict[str, list] = {}

    # ------------------------------------------------------------ lifecycle
    async def cog_load(self):
        self.task = asyncio.create_task(self._worker())

    def cog_unload(self):
        if self.task:
            self.task.cancel()

    def subscribe(self, event: str, callback):
        """Other cogs can react to lifecycle events without importing each other: callback(guild_id, match_uid, payload)."""
        self.subscribers.setdefault(event, []).append(callback)

    async def emit(self, guild_id, match_uid, event, payload=None, record=True):
        if record:
            self.core.log_event(guild_id, match_uid, event, payload)
        for callback in self.subscribers.get(event, []):
            try:
                result = callback(guild_id, match_uid, payload or {})
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                log.exception("automation subscriber for %s failed", event)

    def _refresh_caches(self, guild_id=None):
        guilds = [guild_id] if guild_id else [g.id for g in self.bot.guilds]
        for gid in guilds:
            if any(m != "disabled" for m in self.core.modes(gid).values()):
                self.active.add(gid)
            else:
                self.active.discard(gid)
            self.stadiums[gid] = {r["channel_id"] for r in self.core._rows(
                "SELECT DISTINCT channel_id FROM tc_matches WHERE guild_id=? AND status IN ('upcoming','reserved','live') "
                "AND channel_id IS NOT NULL", (gid,))}

    @commands.Cog.listener()
    async def on_ready(self):
        if getattr(self, "_started", False):
            return
        self._started = True
        recovered = self.core.recover()
        if recovered:
            log.info("automation: %s interrupted jobs resumed", recovered)
        for guild in self.bot.guilds:
            try:
                await self.sync_fixtures(guild.id)
                await self.reconcile_results(guild.id)
            except Exception:
                log.exception("automation startup sync failed for %s", guild.id)
        self._refresh_caches()
        self.wake.set()

    # ------------------------------------------------------------ worker
    async def _worker(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                await drain(self.core, self.pipeline)
                await self._post_logs()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("automation worker error")
            due = self.core.next_due()
            delay = 300 if due is None else max(1.0, min(300.0, due - time.time()))
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    # ------------------------------------------------------------ registry sync
    async def sync_fixtures(self, guild_id) -> dict:
        from cogs.storage.reserve_storage import reserve_db_path
        try:
            from cogs.matches.matchnumbers import reserve_numbers_for
            numbers = reserve_numbers_for(guild_id)
        except Exception:
            numbers = {}
        fixtures = await asyncio.to_thread(read_fixtures, guild_id, "groups_schedule.db", reserve_db_path(guild_id), numbers)
        competition = self.core.config(guild_id, "competition") or comps.default(self.bot.db, guild_id)
        result = self.core.register_fixtures(guild_id, fixtures, competition=competition)
        for uid in result["created"]:
            match = self.core.match(uid)
            await self.emit(guild_id, uid, "match_reserved" if match["status"] == "reserved" else "match_scheduled",
                            {"match_no": match["match_no"]}, record=False)    # the registry already logged it
            self.core.enqueue(guild_id, uid, "predictions_open")
        self._refresh_caches(guild_id)
        if result["created"]:
            self.wake.set()
        return result

    # ------------------------------------------------------------ results
    def _announce(self, match):
        """One announcement job per status change (the time-based revision keeps them distinct)."""
        self.core.enqueue(match["guild_id"], match["match_uid"], "announce_status", revision=int(time.time()))

    def find_match(self, guild_id, number: int, stage: str | None = None):
        rows = self.core.find_by_number(guild_id, number, _norm(stage) if stage else None)
        return rows

    async def verify_result(self, match, winner_key, *, published: bool, text=None, source_id=None) -> str:
        """The single entry point for 'this match has a verified result'. Idempotent."""
        revision, kind = self.core.record_result(match["match_uid"], winner_key, source_id, text)
        if kind == "unchanged":
            return kind
        ids = self.core.enqueue_result_pipeline(match["guild_id"], match["match_uid"], revision)
        if published:                       # a staff command already posted/entered it: don't post a second time
            for job_id in ids:
                job = self.core.job(job_id)
                if job["step"] == "results" and job["state"] in ("pending", "awaiting_approval"):
                    self.core.finish(job_id, "skipped", "result already published by staff")
        self.core.enqueue(match["guild_id"], match["match_uid"], "predictions_close")
        await self.emit(match["guild_id"], match["match_uid"], "match_completed", {"revision": revision})
        self.touched.add((match["guild_id"], match["match_uid"], revision))
        self._refresh_caches(match["guild_id"])
        self.wake.set()
        return kind

    async def reconcile_results(self, guild_id) -> int:
        """Pick up results staff entered with the existing commands (+result, +addresult, +editresult ...)."""
        pts = self.bot.get_cog("PointsTable")
        if pts is None or not self.core.matches(guild_id, limit=1):
            return 0
        mod = sys.modules[type(pts).__module__]
        conn = mod.connect_points_db()
        try:
            rows = conn.execute("SELECT stage_scope, match_no, winner_team_key FROM imported_match_results WHERE guild_id=?",
                                (int(guild_id),)).fetchall()
        finally:
            conn.close()
        changed = 0
        for row in rows:
            if not str(row["stage_scope"]):
                continue                                   # legacy rows with no stage: never guessed
            try:
                number = int(row["match_no"])
            except (TypeError, ValueError):
                continue
            hits = self.core.find_by_number(guild_id, number, row["stage_scope"])
            if len(hits) != 1:
                continue
            match, winner = hits[0], _short_key(row["winner_team_key"])
            if winner not in (match["team_a_key"], match["team_b_key"]):
                self.core.log_event(guild_id, match["match_uid"], "result_unmatched", {"winner": winner})
                continue
            if match["result_revision"] and match["winner_key"] == winner:
                continue
            if await self.verify_result(match, winner, published=True) != "unchanged":
                changed += 1
        return changed

    # ------------------------------------------------------------ listeners on existing commands
    @commands.Cog.listener()
    async def on_command_completion(self, ctx):
        if ctx.guild is None or ctx.command is None:
            return
        name = ctx.command.qualified_name
        try:
            if name in SCHEDULE_COMMANDS:
                await self.sync_fixtures(ctx.guild.id)
            elif name in RESULT_COMMANDS:
                await self.sync_fixtures(ctx.guild.id)
                await self.reconcile_results(ctx.guild.id)
            elif name in ("as", "addstats"):
                await self.link_stats(ctx)
        except Exception:
            log.exception("automation hook for +%s failed", name)

    async def link_stats(self, ctx):
        ref = ctx.message.reference
        if ref is None or ref.message_id is None:
            return
        source = int(ref.message_id)
        imp = self.bot.db.execute("SELECT competition FROM stats_imports WHERE source_message_id=? AND guild_id=?",
                                  (source, ctx.guild.id)).fetchone()
        if imp is None:
            return                                          # the import did not happen (error, duplicate, cancelled)
        names = [r[0] for r in self.bot.db.execute("SELECT DISTINCT team_name FROM match_teams WHERE source_message_id=?", (source,))]
        if len(names) != 2:
            self.core.log_event(ctx.guild.id, None, "stats_unlinked", {"source": source, "why": "teams not clear"})
            return
        hits = self.core.find_by_teams(ctx.guild.id, names[0], names[1], open_only=False)
        hits = [m for m in hits if m["channel_id"] in (None, ctx.channel.id) and not m["stats_source_id"]]
        if len(hits) != 1:
            self.core.log_event(ctx.guild.id, None, "stats_unlinked", {"source": source, "candidates": len(hits)})
            return
        match = hits[0]
        self.core.attach(match["match_uid"], stats_source_id=source, competition=imp["competition"])   # staff's choice wins
        self.core.wake(ctx.guild.id, match["match_uid"], "stats_import")
        await self.emit(ctx.guild.id, match["match_uid"], "statistics_imported", {"source": source})
        self.wake.set()

    # ------------------------------------------------------------ listeners on game messages
    @commands.Cog.listener()
    async def on_message(self, message):
        guild = message.guild
        if guild is None or guild.id not in self.active:
            return
        channels = self.stadiums.get(guild.id)
        if not channels or message.channel.id not in channels:
            return
        trusted = message.author.id == HANDCRICKET_BOT_ID or (
            isinstance(message.author, discord.Member) and message.author.guild_permissions.manage_guild
            and message.author.id != self.bot.user.id)
        if not trusted:
            return
        try:
            if "raw statistics of the match" in (message.content or "").lower():
                await self._raw_stats_seen(message)
            elif message.author.id == HANDCRICKET_BOT_ID:
                await self._maybe_live(message)
                if message.attachments or message.embeds:
                    await self._maybe_scorecard(message)
        except Exception:
            log.exception("automation message handler failed")

    async def _raw_stats_seen(self, message):
        from cogs.statistics.stats import parse_raw_stats
        try:
            rows = parse_raw_stats(message.content)
        except ValueError:
            return
        candidates = self.core.open_matches_in_channel(message.guild.id, message.channel.id)
        candidates += [m for m in self.core.matches(message.guild.id, "completed", 500)
                       if m["channel_id"] == message.channel.id and not m["stats_source_id"]]
        keys = {k for m in candidates for k in (m["team_a_key"], m["team_b_key"])}
        match, why = tc.identify_by_players(candidates, self.services.rosters(message.guild.id, keys), [r[0] for r in rows])
        if match is None:
            self.core.log_event(message.guild.id, None, "stats_unidentified", {"message": message.id, "why": why})
            return
        if match["stats_source_id"]:
            return
        self.core.attach(match["match_uid"], stats_source_id=message.id)
        self.core.wake(message.guild.id, match["match_uid"], "stats_import")
        await self.emit(message.guild.id, match["match_uid"], "statistics_detected", {"message": message.id})
        self.wake.set()

    async def _maybe_live(self, message):
        now = time.monotonic()
        if now - self.probe.get(message.channel.id, -1e9) < LIVE_PROBE_SECONDS:
            return
        mentioned = [u.id for u in message.mentions]
        if len(mentioned) < 1:
            return
        self.probe[message.channel.id] = now
        candidates = [m for m in self.core.open_matches_in_channel(message.guild.id, message.channel.id)
                      if m["status"] in ("upcoming", "reserved")]
        if not candidates:
            return
        keys = {k for m in candidates for k in (m["team_a_key"], m["team_b_key"])}
        match, _why = tc.identify_by_players(candidates, self.services.rosters(message.guild.id, keys), mentioned, 0.6)
        if match is None:
            return
        if self.core.set_status(match["match_uid"], "live", "first game message seen"):
            self.core.enqueue(message.guild.id, match["match_uid"], "predictions_close")
            self._announce(match)
            await self.emit(message.guild.id, match["match_uid"], "match_started", {})
            self.wake.set()

    async def _maybe_scorecard(self, message):
        guild = message.guild
        if self.core.mode(guild.id, "results") == "disabled":
            return
        import os
        api_key = os.getenv("OCR_SPACE_API_KEY")
        auto = self.bot.get_cog("AutoResults")
        if not api_key or auto is None:
            return
        from cogs.matches.results import _scorecard_image_candidates
        candidates = _scorecard_image_candidates(message)
        if not candidates or self.core.config(guild.id, f"scorecard:{message.id}"):
            return
        self.core.set_config(guild.id, f"scorecard:{message.id}", "seen")
        open_matches = self.core.open_matches_in_channel(guild.id, message.channel.id)[:6]
        if not open_matches:
            return
        from cogs.automation.autoresults import _analyse
        url, filename = candidates[0]
        async with auto._new_session() as session:
            body = await auto._download(session, url)
            text = await auto._ocr(session, api_key, body, filename) if body else None
        if not text:
            return
        hits = []
        for match in open_matches:
            found = _analyse(text, match["team_a"], match["team_b"])
            if found:
                hits.append((match, found))
        if len(hits) != 1:
            self.core.log_event(guild.id, None, "scorecard_unidentified", {"message": message.id, "matches": len(hits)})
            return
        match, (winner, _loser, margin) = hits[0]
        winner_key = _norm(winner)
        if winner_key not in (match["team_a_key"], match["team_b_key"]):
            return
        mode = self.core.mode(guild.id, "results")
        if mode == "automatic":
            await self.verify_result(match, winner_key, published=False, text=margin, source_id=message.id)
            return
        self.core.set_config(guild.id, f"detect:{match['match_uid']}", f"{winner_key}|{margin}|{message.id}")
        await self._post_detection_prompt(guild, match, winner, margin, message)

    async def _post_detection_prompt(self, guild, match, winner, margin, message):
        channel = self.services.channel_for(guild, "log_channel")
        if channel is None:
            return
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Confirm result", style=discord.ButtonStyle.success,
                                        custom_id=f"auto:detect:ok:{match['match_uid']}"))
        view.add_item(discord.ui.Button(label="Reject", style=discord.ButtonStyle.secondary,
                                        custom_id=f"auto:detect:no:{match['match_uid']}"))
        await channel.send(f"🔎 **Result detected · Match {match['match_no']}** — {match['team_a']} vs {match['team_b']}\n"
                           f"🏆 **{winner}** {margin} · [scorecard]({message.jump_url})\nConfirm to run the automation.",
                           view=view, allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------ automation log messages
    def log_text(self, match, revision):
        jobs = [j for j in self.core.jobs_for(match["guild_id"], match["match_uid"], revision) if j["revision"] in (0, revision)]
        order = {s: i for i, s in enumerate(tc.STEP_ORDER)}
        jobs.sort(key=lambda j: order.get(j["step"], 99))
        lines = [f"**Match #{match['match_no']} — {match['team_a']} vs {match['team_b']}**"
                 + (f" · result v{revision}" if revision > 1 else "")]
        for job in jobs:
            icon = STATE_ICON.get(job["state"], "?")
            label = tc.STEP_LABEL.get(job["step"], job["step"])
            note = f" — {job['note']}" if job["note"] and job["state"] not in ("done",) else ""
            lines.append(f"{icon} {label}{note}"[:200])
        return "\n".join(lines)[:1900]

    def _log_view(self, match, revision, jobs):
        view = discord.ui.View(timeout=None)
        states = {j["state"] for j in jobs}
        base = f"{match['match_uid']}:{revision}"
        if "awaiting_approval" in states:
            view.add_item(discord.ui.Button(label="Approve", style=discord.ButtonStyle.success, custom_id=f"auto:approve:{base}"))
            view.add_item(discord.ui.Button(label="Reject", style=discord.ButtonStyle.secondary, custom_id=f"auto:reject:{base}"))
        if states & {"failed", "waiting"}:
            view.add_item(discord.ui.Button(label="Retry", style=discord.ButtonStyle.primary, custom_id=f"auto:retry:{base}"))
        return view if view.children else None

    async def _post_logs(self):
        touched, self.touched = self.touched, set()
        pending = {(g, u, r) for g, u, r in touched}
        for job in self.core._rows("SELECT DISTINCT guild_id, match_uid, revision FROM tc_jobs WHERE updated>? AND revision>0",
                                   (time.time() - 60,)):
            pending.add((job["guild_id"], job["match_uid"], job["revision"]))
        for guild_id, uid, revision in sorted(pending):
            match = self.core.match(uid)
            guild = self.bot.get_guild(guild_id)
            if match is None or guild is None:
                continue
            jobs = self.core.jobs_for(guild_id, uid, revision)
            if any(j["state"] in ("pending", "running") and j["revision"] == revision for j in jobs):
                self.touched.add((guild_id, uid, revision))       # still working; log when it settles
                continue
            channel = self.services.channel_for(guild, "log_channel")
            if channel is None or all(j["state"] == "skipped" for j in jobs):
                continue
            text, view = self.log_text(match, revision), self._log_view(match, revision, jobs)
            key = f"logmsg:{uid}:{revision}"
            known = self.core.config(guild_id, key)
            try:
                if known:
                    msg = await channel.fetch_message(int(known))
                    await msg.edit(content=text, view=view, allowed_mentions=discord.AllowedMentions.none())
                else:
                    msg = await channel.send(text, view=view, allowed_mentions=discord.AllowedMentions.none())
                    self.core.set_config(guild_id, key, msg.id)
            except discord.NotFound:
                self.core.set_config(guild_id, key, None)
            except discord.HTTPException:
                log.warning("automation log could not be posted for match %s", match["match_no"], exc_info=True)

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        data = interaction.data or {}
        cid = str(data.get("custom_id") or "")
        if not cid.startswith("auto:") or interaction.guild is None:
            return
        member = interaction.user
        perms = getattr(member, "guild_permissions", None)
        allowed = bool(perms and (perms.manage_guild or perms.administrator))
        if not allowed:
            fake = types.SimpleNamespace(bot=self.bot, author=member, command=None, guild=interaction.guild)
            allowed = await owner_or_whitelisted(fake, command_name="automation", app_owner=True)
        if not allowed:
            return await interaction.response.send_message("Only staff can use this.", ephemeral=True)
        parts = cid.split(":")
        guild_id = interaction.guild.id
        if parts[1] == "detect" and len(parts) == 4:
            match = self.core.match(parts[3])
            saved = self.core.config(guild_id, f"detect:{parts[3]}")
            if match is None or match["guild_id"] != guild_id or not saved:
                return await interaction.response.send_message("This detection has expired.", ephemeral=True)
            if parts[2] == "ok":
                winner, margin, source = saved.split("|")
                await self.verify_result(match, winner, published=False, text=margin, source_id=int(source))
            self.core.set_config(guild_id, f"detect:{parts[3]}", None)
            await interaction.response.edit_message(content=interaction.message.content + f"\n{'✅ Confirmed' if parts[2]=='ok' else '🚫 Rejected'} by {member.display_name}", view=None)
            return
        if len(parts) != 4:
            return
        action, uid, revision = parts[1], parts[2], int(parts[3])
        match = self.core.match(uid)
        if match is None or match["guild_id"] != guild_id:
            return await interaction.response.send_message("Unknown match.", ephemeral=True)
        changed = 0
        for job in self.core.jobs_for(guild_id, uid, revision):
            if job["revision"] not in (0, revision):
                continue
            if action == "approve" and job["state"] == "awaiting_approval":
                changed += self.core.approve(job["job_id"])
            elif action == "reject" and job["state"] == "awaiting_approval":
                changed += self.core.reject(job["job_id"])
            elif action == "retry" and job["state"] in ("failed", "waiting"):
                changed += self.core.retry(job["job_id"])
        self.touched.add((guild_id, uid, revision))
        self.wake.set()
        await interaction.response.send_message(f"{action.title()}: {changed} step(s).", ephemeral=True)

    # ------------------------------------------------------------ commands
    async def cog_check(self, ctx):
        return ctx.guild is not None

    async def _guard(self, ctx):
        if await is_staff(ctx):
            return True
        await ctx.reply("Only staff (Manage Server, the bot owner or a whitelisted role) can manage automation.",
                        mention_author=False)
        return False

    def dashboard_embed(self, guild):
        modes = self.core.modes(guild.id)
        embed = discord.Embed(title="⚙️ Tournament automation", color=discord.Color.blurple(),
                              description="One dashboard for tournament automation. Choose a feature and set its mode. "
                                          "Use **Matches** to handle results, status, approvals, retries and logs; "
                                          "use **Settings** for channels, competition and catch scanning.")
        for feature, label in tc.FEATURES.items():
            embed.add_field(name=label, value=f"{MODE_ICON[modes[feature]]} {modes[feature].title()}", inline=True)
        counts = self.core.counts(guild.id)
        embed.set_footer(text="Queue: " + (", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "empty"))
        return embed

    @commands.group(name="automation", aliases=["auto"], invoke_without_command=True)
    @commands.guild_only()
    async def automation(self, ctx):
        """Open the automation dashboard."""
        if not await self._guard(ctx):
            return
        view = DashboardView(self, ctx.author.id, ctx.guild.id)
        view.message = await ctx.reply(embed=self.dashboard_embed(ctx.guild), view=view, mention_author=False)

    @automation.command(name="sync", hidden=True)
    async def automation_sync(self, ctx):
        """Register the generated schedule and reserved matches."""
        if not await self._guard(ctx):
            return
        result = await self.sync_fixtures(ctx.guild.id)
        got = await self.reconcile_results(ctx.guild.id)
        await ctx.reply(f"✅ {len(result['created'])} new, {result['updated']} updated, {result['unchanged']} unchanged "
                        f"matches; {got} existing result(s) linked.", mention_author=False)

    @automation.command(name="matches", hidden=True)
    async def automation_matches(self, ctx, status: str = ""):
        """List registered matches (optionally by status)."""
        if not await self._guard(ctx):
            return
        status = status.lower()
        rows = self.core.matches(ctx.guild.id, status if status in tc.STATUSES else None, 40)
        if not rows:
            return await ctx.reply("No matches registered yet. Run `+automation sync` after generating a schedule.", mention_author=False)
        lines = [f"`#{r['match_no']}` {r['team_a']} vs {r['team_b']} · {r['status']}" for r in rows]
        await ctx.reply("\n".join(lines)[:1900], mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    def _pick(self, guild_id, number, stage):
        hits = self.find_match(guild_id, number, stage)
        if len(hits) == 1:
            return hits[0], None
        if not hits:
            return None, f"No registered match #{number}."
        return None, "That number exists in several stages: add the stage, e.g. `+automation log 24 Stage 1`."

    @automation.command(name="log", hidden=True)
    async def automation_log(self, ctx, number: int, *, stage: str = ""):
        """Show what the automation did for one match."""
        if not await self._guard(ctx):
            return
        match, err = self._pick(ctx.guild.id, number, stage)
        if err:
            return await ctx.reply(err, mention_author=False)
        revision = max(1, match["result_revision"])
        await ctx.reply(self.log_text(match, revision), mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    async def _bulk(self, ctx, number, stage, states, func, verb):
        if not await self._guard(ctx):
            return
        match, err = self._pick(ctx.guild.id, number, stage)
        if err:
            return await ctx.reply(err, mention_author=False)
        n = sum(bool(func(j["job_id"])) for j in self.core.jobs_for(ctx.guild.id, match["match_uid"]) if j["state"] in states)
        self.touched.add((ctx.guild.id, match["match_uid"], max(1, match["result_revision"])))
        self.wake.set()
        await ctx.reply(f"{verb} {n} step(s) for match #{number}.", mention_author=False)

    @automation.command(name="retry", hidden=True)
    async def automation_retry(self, ctx, number: int, *, stage: str = ""):
        """Retry failed or waiting steps (finished steps are never repeated)."""
        await self._bulk(ctx, number, stage, ("failed", "waiting"), self.core.retry, "Retrying")

    @automation.command(name="approve", hidden=True)
    async def automation_approve(self, ctx, number: int, *, stage: str = ""):
        """Approve the steps that are waiting for staff."""
        await self._bulk(ctx, number, stage, ("awaiting_approval",), self.core.approve, "Approved")

    @automation.command(name="skip", hidden=True)
    async def automation_skip(self, ctx, number: int, *, stage: str = ""):
        """Skip the steps that are failed, waiting or awaiting approval."""
        await self._bulk(ctx, number, stage, ("failed", "waiting", "awaiting_approval"), self.core.reject, "Skipped")

    @automation.command(name="result", hidden=True)
    async def automation_result(self, ctx, number: int, *, winner: str):
        """Staff-verified result: +automation result <match no> <winning team>. Runs the whole pipeline."""
        if not await self._guard(ctx):
            return
        match, err = self._pick(ctx.guild.id, number, "")
        if err:
            return await ctx.reply(err, mention_author=False)
        key = _norm(winner)
        if key not in (match["team_a_key"], match["team_b_key"]):
            return await ctx.reply(f"The winner must be **{match['team_a']}** or **{match['team_b']}**.", mention_author=False,
                                   allowed_mentions=discord.AllowedMentions.none())
        kind = await self.verify_result(match, key, published=False, source_id=ctx.message.id)
        await ctx.reply({"new": "✅ Result verified; the automation has started.",
                         "corrected": "✅ Correction recorded; dependent steps will re-run once.",
                         "unchanged": "That result is already recorded; nothing to do."}[kind], mention_author=False)

    @automation.command(name="status", hidden=True)
    async def automation_status(self, ctx, number: int, new_status: str):
        """Set a match to upcoming / reserved / live / postponed / cancelled."""
        if not await self._guard(ctx):
            return
        match, err = self._pick(ctx.guild.id, number, "")
        if err:
            return await ctx.reply(err, mention_author=False)
        try:
            changed = self.core.set_status(match["match_uid"], new_status.lower(), f"set by {ctx.author.id}")
        except ValueError as exc:
            return await ctx.reply(f"❌ {exc}", mention_author=False)
        if changed and new_status.lower() in ("cancelled", "postponed", "live", "upcoming", "reserved"):
            self._announce(match)
            if new_status.lower() in ("live", "cancelled"):
                self.core.enqueue(ctx.guild.id, match["match_uid"], "predictions_close", revision=0)
            await self.emit(ctx.guild.id, match["match_uid"], f"match_{new_status.lower()}", {})
            self._refresh_caches(ctx.guild.id)
            self.wake.set()
        await ctx.reply("✅ Updated." if changed else "It already had that status.", mention_author=False)

    @automation.command(name="competition", hidden=True)
    async def automation_competition(self, ctx, *, name: str = ""):
        """Competition new matches and imports belong to (from the competition list)."""
        if not await self._guard(ctx):
            return
        if not name:
            current = self.core.config(ctx.guild.id, "competition")
            return await ctx.reply(f"Automation competition: **{comps.label(self.bot.db, ctx.guild.id, current) if current else 'not set'}**.",
                                   mention_author=False)
        key = comps.resolve(self.bot.db, ctx.guild.id, name)
        if key is None:
            return await ctx.reply("Unknown competition. See `+competition list`.", mention_author=False)
        self.core.set_config(ctx.guild.id, "competition", key)
        await ctx.reply(f"✅ Automation now files statistics under **{comps.label(self.bot.db, ctx.guild.id, key)}**. "
                        "Matches already registered keep their own competition.", mention_author=False)

    @automation.command(name="catchhours", hidden=True)
    async def automation_catchhours(self, ctx, hours: int):
        """Hours of channel history scanned for catches during automatic imports (0 = off)."""
        if not await self._guard(ctx):
            return
        if not 0 <= hours <= 24:
            return await ctx.reply("Use a whole number from 0 to 24.", mention_author=False)
        self.core.set_config(ctx.guild.id, "catch_hours", hours)
        await ctx.reply(f"✅ Catch scan window: {hours}h." if hours else "✅ Catch scanning turned off for automatic imports.",
                        mention_author=False)

    @automation.command(name="channel", hidden=True)
    async def automation_channel(self, ctx, kind: str, channel: discord.TextChannel = None):
        """Set a channel: log, report, announce or predict (omit the channel to clear)."""
        if not await self._guard(ctx):
            return
        keys = {"log": "log_channel", "report": "report_channel", "announce": "announce_channel", "predict": "predict_channel"}
        if kind.lower() not in keys:
            return await ctx.reply("Choose one of: log, report, announce, predict.", mention_author=False)
        if channel is not None and channel.guild.id != ctx.guild.id:
            return await ctx.reply("Choose a channel from this server.", mention_author=False)
        self.core.set_config(ctx.guild.id, keys[kind.lower()], channel.id if channel else None)
        await ctx.reply(f"✅ {kind.lower()} channel " + (f"set to {channel.mention}." if channel else "cleared (results channel is used)."),
                        mention_author=False)


class DashboardView(discord.ui.View):
    """Dropdown to pick a feature + buttons to set its mode. Only the person who opened it can use it."""

    def __init__(self, cog, owner_id, guild_id):
        super().__init__(timeout=300)
        self.cog, self.owner_id, self.guild_id = cog, owner_id, guild_id
        self.selected = next(iter(tc.FEATURES))
        self.message = None
        select = discord.ui.Select(placeholder="Choose an automation…", options=[
            discord.SelectOption(label=label, value=feature, default=(feature == self.selected))
            for feature, label in tc.FEATURES.items()])
        select.callback = self._pick
        self.add_item(select)
        for mode, style in (("disabled", discord.ButtonStyle.secondary), ("approval", discord.ButtonStyle.primary),
                            ("automatic", discord.ButtonStyle.success)):
            button = discord.ui.Button(label=mode.title(), style=style)
            button.callback = self._setter(mode)
            self.add_item(button)
        for label, mode in (("All automatic", "automatic"), ("All off", "disabled")):
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=2)
            button.callback = self._all(mode)
            self.add_item(button)

        for label, action, style in (
            ("Matches", self._open_matches, discord.ButtonStyle.primary),
            ("Settings", self._open_settings, discord.ButtonStyle.secondary),
            ("Sync", self._sync, discord.ButtonStyle.secondary),
        ):
            button = discord.ui.Button(label=label, style=style, row=3)
            button.callback = action
            self.add_item(button)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the person who opened this can change it.", ephemeral=True)
            return False
        return True

    def _embed(self):
        embed = self.cog.dashboard_embed(self.cog.bot.get_guild(self.guild_id))
        embed.description += f"\n\n**Selected:** {tc.FEATURES[self.selected]}"
        return embed

    async def _pick(self, interaction):
        self.selected = interaction.data["values"][0]
        for option in self.children[0].options:
            option.default = option.value == self.selected
        await interaction.response.edit_message(embed=self._embed(), view=self)

    def _setter(self, mode):
        async def callback(interaction):
            self.cog.core.set_mode(self.guild_id, self.selected, mode)
            self.cog._refresh_caches(self.guild_id)
            await interaction.response.edit_message(embed=self._embed(), view=self)
        return callback

    async def _open_matches(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.cog.sync_fixtures(self.guild_id)
            await self.cog.reconcile_results(self.guild_id)
            view = MatchManagerView(self.cog, self.owner_id, self.guild_id)
            await interaction.followup.send(embed=view.embed(), view=view, ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            log.exception("automation dashboard could not load matches")
            await interaction.followup.send("Could not load matches. Check the bot logs.", ephemeral=True)

    async def _open_settings(self, interaction):
        view = AutomationSettingsView(self.cog, self.owner_id, self.guild_id)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    async def _sync(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self.cog.sync_fixtures(self.guild_id)
            linked = await self.cog.reconcile_results(self.guild_id)
            await interaction.followup.send(
                f"Schedule synced: {len(result['created'])} new, {result['updated']} updated, "
                f"{result['unchanged']} unchanged; {linked} results linked.", ephemeral=True)
        except Exception:
            log.exception("automation dashboard sync failed")
            await interaction.followup.send("Sync failed. Check the bot logs.", ephemeral=True)

    def _all(self, mode):
        async def callback(interaction):
            for feature in tc.FEATURES:
                self.cog.core.set_mode(self.guild_id, feature, mode)
            self.cog._refresh_caches(self.guild_id)
            await interaction.response.edit_message(embed=self._embed(), view=self)
        return callback

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class DashboardSubView(discord.ui.View):
    """Only the staff member who opened the ephemeral panel may operate it."""

    def __init__(self, cog, owner_id, guild_id):
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.guild_id = guild_id

    async def interaction_check(self, interaction):
        if interaction.guild is None or interaction.guild.id != self.guild_id or interaction.user.id != self.owner_id:
            await interaction.response.send_message("This panel belongs to another staff member.", ephemeral=True)
            return False
        return True


class ConfirmWinnerView(DashboardSubView):
    """Avoid a stray tap creating or correcting an official result."""

    def __init__(self, cog, owner_id, guild_id, match_uid, winner_key, expected_revision):
        super().__init__(cog, owner_id, guild_id)
        self.match_uid = match_uid
        self.winner_key = winner_key
        self.expected_revision = expected_revision
        confirm = discord.ui.Button(label="Confirm result", style=discord.ButtonStyle.success)
        confirm.callback = self.confirm
        self.add_item(confirm)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        cancel.callback = self.cancel
        self.add_item(cancel)

    async def confirm(self, interaction):
        match = self.cog.core.match(self.match_uid)
        if not match or match["guild_id"] != self.guild_id:
            return await interaction.response.edit_message(content="Match no longer available.", view=None)
        if self.winner_key not in (match["team_a_key"], match["team_b_key"]):
            return await interaction.response.edit_message(content="That team no longer belongs to this fixture.", view=None)
        if match["status"] == "cancelled":
            return await interaction.response.edit_message(content="This match is cancelled. Reopen it first.", view=None)
        if match["result_revision"] != self.expected_revision:
            return await interaction.response.edit_message(
                content="This match result changed after you opened the confirmation. "
                        "Reopen Matches and review the current result.", view=None)
        try:
            kind = await self.cog.verify_result(match, self.winner_key, published=False)
        except Exception:
            log.exception("dashboard result verification failed")
            return await interaction.response.edit_message(content="Could not verify the result. Check bot logs.", view=None)
        msg = {"new": "Result verified; automation queued.",
               "corrected": "Result corrected; dependent steps queued.",
               "unchanged": "This result is already recorded."}[kind]
        await interaction.response.edit_message(content=msg, view=None)

    async def cancel(self, interaction):
        await interaction.response.edit_message(content="Result not changed.", view=None)


class MatchManagerView(DashboardSubView):
    """Choose a fixture by its stable ID, even when match numbers repeat between stages."""

    PAGE_SIZE = 25

    def __init__(self, cog, owner_id, guild_id):
        super().__init__(cog, owner_id, guild_id)
        self.page = 0
        self.selected_uid = None
        self._load()

        self.match_select = discord.ui.Select(placeholder="Select a match", row=0,
                                              options=[discord.SelectOption(label="Loading", value="none")])
        self.match_select.callback = self._pick
        self.add_item(self.match_select)

        self.status_select = discord.ui.Select(placeholder="Change match status", row=1,
                                               options=[discord.SelectOption(label="Upcoming", value="upcoming")])
        self.status_select.callback = self._status
        self.add_item(self.status_select)

        self.winner_a = discord.ui.Button(label="Team A wins", style=discord.ButtonStyle.success, row=2)
        self.winner_a.callback = self._winner(0)
        self.add_item(self.winner_a)
        self.winner_b = discord.ui.Button(label="Team B wins", style=discord.ButtonStyle.success, row=2)
        self.winner_b.callback = self._winner(1)
        self.add_item(self.winner_b)
        self.logs_button = discord.ui.Button(label="Log", style=discord.ButtonStyle.secondary, row=2)
        self.logs_button.callback = self._log
        self.add_item(self.logs_button)

        for title, action, states, method in (
            ("Approve", "Approved", ("awaiting_approval",), self.cog.core.approve),
            ("Retry", "Retrying", ("failed", "waiting"), self.cog.core.retry),
            ("Skip", "Skipped", ("failed", "waiting", "awaiting_approval"), self.cog.core.reject),
        ):
            button = discord.ui.Button(label=title, style=discord.ButtonStyle.secondary, row=3)
            button.callback = self._bulk(action, states, method)
            self.add_item(button)

        prev_button = discord.ui.Button(label="Previous", style=discord.ButtonStyle.secondary, row=4)
        prev_button.callback = self._navigate(-1)
        self.add_item(prev_button)
        self.prev_button = prev_button
        next_button = discord.ui.Button(label="Next", style=discord.ButtonStyle.secondary, row=4)
        next_button.callback = self._navigate(1)
        self.add_item(next_button)
        self.next_button = next_button
        refresh_button = discord.ui.Button(label="Refresh", style=discord.ButtonStyle.secondary, row=4)
        refresh_button.callback = self._refresh
        self.add_item(refresh_button)
        self._update()

    def _load(self):
        self.matches = list(self.cog.core._rows(
            "SELECT * FROM tc_matches WHERE guild_id=? ORDER BY updated DESC, match_no DESC LIMIT 500",
            (self.guild_id,)))

    def _pages(self):
        return max(1, (len(self.matches) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)

    def _current(self):
        return self.cog.core.match(self.selected_uid) if self.selected_uid else None

    def _update(self):
        self.page = max(0, min(self.page, self._pages() - 1))
        group = self.matches[self.page * self.PAGE_SIZE:(self.page + 1) * self.PAGE_SIZE]
        uids = {m["match_uid"] for m in group}
        if self.selected_uid not in uids:
            self.selected_uid = group[0]["match_uid"] if group else None
        self.match_select.options = [
            discord.SelectOption(
                label=(f"#{m['match_no'] if m['match_no'] is not None else '?'} "
                       f"{m['team_a']} vs {m['team_b']}")[:100],
                description=(f"{m['stage_name'] or 'No stage'} · {m['status']}")[:100],
                value=m["match_uid"], default=m["match_uid"] == self.selected_uid)
            for m in group] or [discord.SelectOption(label="No matches", value="none")]
        self.match_select.disabled = not bool(group)
        match = self._current()
        self.status_select.options = [
            discord.SelectOption(label=name.title(), value=name,
                                 default=bool(match and match["status"] == name))
            for name in ("upcoming", "reserved", "live", "postponed", "cancelled")]
        self.status_select.disabled = match is None
        self.winner_a.label = ((match["team_a"][:62] + " wins") if match else "Team A wins")
        self.winner_b.label = ((match["team_b"][:62] + " wins") if match else "Team B wins")
        self.winner_a.disabled = self.winner_b.disabled = match is None or match["status"] == "cancelled"
        self.logs_button.disabled = match is None
        self.prev_button.disabled = self.page == 0
        self.next_button.disabled = self.page + 1 >= self._pages()

    def embed(self):
        match = self._current()
        embed = discord.Embed(title="Match manager", color=discord.Color.blurple())
        if not match:
            embed.description = "No generated matches found. Generate a schedule, then use Sync."
            return embed
        winner = (match["team_a"] if match["winner_key"] == match["team_a_key"]
                  else match["team_b"] if match["winner_key"] == match["team_b_key"] else "Not recorded")
        embed.description = (f"**#{match['match_no']} · {match['team_a']} vs {match['team_b']}**\n"
                             f"Stage: {match['stage_name'] or 'Unspecified'}\n"
                             f"Status: **{match['status']}** · Winner: **{winner}**\n"
                             f"Select a fixture, choose a winner or update its status. "
                             f"Use Log for detailed step outcomes.")
        jobs = self.cog.core.jobs_for(self.guild_id, match["match_uid"],
                                      max(1, match["result_revision"]))
        if jobs:
            states = {}
            for job in jobs:
                states[job["state"]] = states.get(job["state"], 0) + 1
            embed.add_field(name="Automation jobs",
                            value=", ".join(f"{n} {state}" for state, n in sorted(states.items())),
                            inline=False)
        embed.set_footer(text=f"Page {self.page + 1} of {self._pages()}")
        return embed

    async def _pick(self, interaction):
        selected = self.match_select.values[0]
        if selected != "none":
            self.selected_uid = selected
        self._update()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    def _winner(self, side):
        async def callback(interaction):
            match = self._current()
            if not match or match["status"] == "cancelled":
                return await interaction.response.send_message("Choose an active match first.", ephemeral=True)
            name = match["team_a"] if side == 0 else match["team_b"]
            key = match["team_a_key"] if side == 0 else match["team_b_key"]
            view = ConfirmWinnerView(self.cog, self.owner_id, self.guild_id, match["match_uid"], key,
                                     match["result_revision"])
            warning = ("This will correct the recorded result." if match["result_revision"]
                       and match["winner_key"] != key else "This will register the official match result.")
            await interaction.response.send_message(
                f"Confirm **{name}** as winner of match #{match['match_no']}?\n{warning}",
                view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        return callback

    async def _status(self, interaction):
        match = self._current()
        if not match:
            return await interaction.response.send_message("No match selected.", ephemeral=True)
        target = self.status_select.values[0]
        try:
            changed = self.cog.core.set_status(match["match_uid"], target,
                                               f"dashboard update by {interaction.user.id}")
        except ValueError as exc:
            self._update()
            return await interaction.response.send_message(str(exc), ephemeral=True)
        if changed:
            updated = self.cog.core.match(match["match_uid"])
            self.cog._announce(updated)
            if target in ("live", "cancelled"):
                self.cog.core.enqueue(self.guild_id, match["match_uid"], "predictions_close")
            await self.cog.emit(self.guild_id, match["match_uid"], f"match_{target}", {})
            self.cog._refresh_caches(self.guild_id)
            self.cog.wake.set()
        self._load()
        self._update()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _log(self, interaction):
        match = self._current()
        if not match:
            return await interaction.response.send_message("No match selected.", ephemeral=True)
        revision = max(1, match["result_revision"])
        msg = self.cog.log_text(match, revision)
        await interaction.response.send_message(msg, ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())

    def _bulk(self, verb, states, operation):
        async def callback(interaction):
            match = self._current()
            if not match:
                return await interaction.response.send_message("No match selected.", ephemeral=True)
            revision = max(1, match["result_revision"])
            count = 0
            for job in self.cog.core.jobs_for(self.guild_id, match["match_uid"], revision):
                if job["state"] in states and job["revision"] in (0, revision):
                    count += bool(operation(job["job_id"]))
            self.cog.touched.add((self.guild_id, match["match_uid"], revision))
            self.cog.wake.set()
            self._update()
            await interaction.response.edit_message(embed=self.embed(), view=self)
            await interaction.followup.send(f"{verb} {count} step(s).", ephemeral=True)
        return callback

    def _navigate(self, direction):
        async def callback(interaction):
            self.page += direction
            self.selected_uid = None
            self._update()
            await interaction.response.edit_message(embed=self.embed(), view=self)
        return callback

    async def _refresh(self, interaction):
        self._load()
        self._update()
        await interaction.response.edit_message(embed=self.embed(), view=self)


class AutomationSettingsView(DashboardSubView):
    """Configurable options with menus instead of typed command arguments."""

    CHANNELS = {"log": "log_channel", "report": "report_channel",
                "announce": "announce_channel", "predict": "predict_channel"}

    def __init__(self, cog, owner_id, guild_id):
        super().__init__(cog, owner_id, guild_id)
        self.channel_kind = "log"
        selected = cog.core.config(guild_id, "competition") or comps.default(cog.bot.db, guild_id)
        self.competition_select = comps.CompetitionMenu(cog.bot.db, guild_id, selected=selected,
                                                         placeholder="Competition for new matches", row=0)
        self.competition_select.callback = self._competition
        self.add_item(self.competition_select)

        self.purpose_select = discord.ui.Select(placeholder="Choose channel purpose", row=1,
            options=[discord.SelectOption(label=key.title(), value=key, default=key == self.channel_kind)
                     for key in self.CHANNELS])
        self.purpose_select.callback = self._purpose
        self.add_item(self.purpose_select)

        self.channel_select = discord.ui.ChannelSelect(placeholder="Choose a text channel", row=2,
                                                       channel_types=[discord.ChannelType.text])
        self.channel_select.callback = self._channel
        self.add_item(self.channel_select)

        saved_hours = str(cog.core.config(guild_id, "catch_hours", "0") or "0")
        hour_options = sorted(set(["0", "1", "2", "3", "6", "12", "24", saved_hours]), key=int)
        self.hours_select = discord.ui.Select(placeholder="Catch scan history", row=3,
            options=[discord.SelectOption(label=(value + " hours" if value != "1" else "1 hour")
                                          if value != "0" else "Off",
                                          value=value, default=value == saved_hours)
                     for value in hour_options])
        self.hours_select.callback = self._hours
        self.add_item(self.hours_select)

        clear = discord.ui.Button(label="Clear selected channel", style=discord.ButtonStyle.secondary, row=4)
        clear.callback = self._clear
        self.add_item(clear)

    def embed(self):
        guild = self.cog.bot.get_guild(self.guild_id)
        current_comp = self.cog.core.config(self.guild_id, "competition") or comps.default(
            self.cog.bot.db, self.guild_id)
        channel_id = self.cog.core.config(self.guild_id, self.CHANNELS[self.channel_kind])
        channel = guild.get_channel(int(channel_id)) if guild and channel_id else None
        mention = channel.mention if channel else "Results channel (fallback)"
        hours = self.cog.core.config(self.guild_id, "catch_hours", "0")
        return discord.Embed(
            title="Automation settings", color=discord.Color.blurple(),
            description=(f"**Competition:** {comps.label(self.cog.bot.db, self.guild_id, current_comp)}\n"
                         f"**{self.channel_kind.title()} channel:** {mention}\n"
                         f"**Catch scan:** {hours} hours\n\n"
                         "Choose a competition, channel purpose and destination. "
                         "Already registered matches keep their competition."))

    async def _competition(self, interaction):
        if await self.competition_select.navigate(interaction):
            return
        selected = self.competition_select.values[0]
        if selected not in comps.catalog(self.cog.bot.db, self.guild_id):
            return await interaction.response.send_message("Competition is unavailable.", ephemeral=True)
        self.cog.core.set_config(self.guild_id, "competition", selected)
        self.competition_select.selected = selected
        self.competition_select.options = comps.options(
            self.cog.bot.db, self.guild_id, selected, self.competition_select.competition_page)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _purpose(self, interaction):
        self.channel_kind = self.purpose_select.values[0]
        for option in self.purpose_select.options:
            option.default = option.value == self.channel_kind
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _channel(self, interaction):
        # ChannelSelect may supply a partial AppCommandChannel without .guild.
        # Resolve it against this guild's cached text channels before saving.
        selected = self.channel_select.values[0]
        guild = self.cog.bot.get_guild(self.guild_id)
        channel = guild.get_channel(int(selected.id)) if guild else None
        if not isinstance(channel, discord.TextChannel):
            return await interaction.response.send_message("Choose a server text channel.", ephemeral=True)
        self.cog.core.set_config(self.guild_id, self.CHANNELS[self.channel_kind], channel.id)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _hours(self, interaction):
        hours = int(self.hours_select.values[0])
        if not 0 <= hours <= 24:
            return await interaction.response.send_message("Choose 0–24 hours.", ephemeral=True)
        self.cog.core.set_config(self.guild_id, "catch_hours", hours)
        for option in self.hours_select.options:
            option.default = option.value == str(hours)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _clear(self, interaction):
        self.cog.core.set_config(self.guild_id, self.CHANNELS[self.channel_kind], None)
        await interaction.response.edit_message(embed=self.embed(), view=self)


async def setup(bot):
    await bot.add_cog(Automation(bot))
