"""+recordscore: staff-only official scorecards (one command; also used for corrections).

Staff pick a match, fill one short form (both innings, scheduled overs, all-out flags and
the official result) and confirm.  The scorecard replaces raw-statistics totals of the same
match for RPWR / NRR, so a match is never counted twice.  Re-opening a recorded match is the
correction path: it is shown with its previous values and needs an explicit confirmation.

* Tournament fixtures (+auto planner): the scorecard is stored on the fixture, the official
  winner is recorded (or, when unchanged, left alone) and standings are recalculated.
  Confirmed qualification is never changed here.
* Legacy +points stages: the scorecard feeds RPWR / NRR and tie / no-result counts.  Wins and
  losses of legacy tables are still changed with the existing result commands.
"""
from __future__ import annotations

import sqlite3

import discord
from discord.ext import commands

from cogs.tournaments import comp_settings
from cogs.matches import match_scores as ms
from cogs.standings import ranking
from cogs.tournaments import tournament_bridge as bridge, tournament_planner as planner
from cogs.tournaments.tournament_admin import staff

MENTIONS = discord.AllowedMentions.none()


# ------------------------------------------------------------------ match lists

def planner_matches(admin, gid):
    """[{kind, id, a, b, label, detail, competition_key, stage}] of the active tournament."""
    state = admin.store.current(gid)
    if not state:
        return []
    _sid, _rev, plan = state
    numbers = {}
    try:
        from cogs.tournaments import tournament_flow as flow
        numbers = flow.match_numbers(plan)
    except Exception:       # numbering is cosmetic
        numbers = {}
    out = []
    for stage in plan["stages"]:
        for f in stage["fixtures"]:
            score = f.get("score")
            out.append({"kind": "planner", "id": f["id"], "a": f["a"], "b": f["b"], "stage": stage["name"],
                        "label": f"Match {numbers.get(f['id'], f['id'])} · {f['a']} vs {f['b']}",
                        "detail": f"{stage['competition']} / {stage['name']}"
                                  + (" | scored" if score else (" | result only" if f["winner"] else "")),
                        "competition_key": admin.stats_key_for(gid, stage["competition"]),
                        "competition": stage["competition"], "recorded": bool(score)})
    return out


def legacy_matches(bot, gid):
    """Fixtures of the active legacy +points stage."""
    points = bot.get_cog("PointsTable")
    if points is None:
        return []
    import sys
    mod = sys.modules[type(points).__module__]
    stage = mod.get_active_stage(gid)
    if not stage:
        return []
    out, seen = [], {}
    conn = sqlite3.connect(mod.GROUP_DB)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT group_key,team_one,team_two,day_no FROM generated_fixtures WHERE guild_id=? "
                            "AND instr(group_key,?)=1 ORDER BY day_no,id", (gid, stage[0] + "::")).fetchall()
    finally:
        conn.close()
    competition = points._stage_competition(gid, stage[0] + "::")
    score_stage = points._stage_link(gid, stage[0])[1]
    for number, row in enumerate(rows, start=1):
        pair = (row["group_key"], *sorted((ranking._key(row["team_one"]), ranking._key(row["team_two"]))))
        seen[pair] = seen.get(pair, 0) + 1
        score_group = score_stage + "::" + row["group_key"].split("::", 1)[-1]
        key = ms.legacy_match_key(score_group, row["team_one"], row["team_two"], seen[pair])
        recorded = competition is not None and ms.get(bot.db, gid, competition, ms.legacy_scope(score_stage), key) is not None
        out.append({"kind": "legacy", "id": key, "a": row["team_one"], "b": row["team_two"], "stage": stage[1],
                    "label": f"Day {row['day_no']} · {row['team_one']} vs {row['team_two']}",
                    "detail": f"{stage[1]}" + (" | scored" if recorded else ""),
                    "competition_key": competition, "competition": stage[1], "recorded": recorded,
                    "scope": ms.legacy_scope(score_stage)})
    return out


# -------------------------------------------------------------------- applying

def apply_planner(admin, gid, sid, revision, fixture_id, rec, user_id=None):
    """Record/correct a tournament fixture's scorecard. Returns a list of notes. Raises PlanError."""
    state = admin.require_active(gid)
    if (state[0], state[1]) != (sid, revision):
        raise planner.PlanError("The tournament changed. Run +recordscore again.")
    plan = state[2]
    stage, f = planner.find_match(plan, fixture_id)
    if rec.result not in (ms.A, ms.B):
        raise planner.PlanError("Tournament matches need a winner, so Tie / No result cannot be recorded here. "
                                "Use the tournament's existing rules for abandoned matches.")
    if (rec.team_a, rec.team_b) != (f["a"], f["b"]):
        raise planner.PlanError("Scorecard teams do not match this fixture.")
    side = "a" if rec.result == ms.A else "b"
    notes, new_winner = [], False
    if f["winner"] is None:
        planner.record_result(plan, fixture_id, side)
        new_winner = True
        notes.append(f"Official result recorded: **{f[side]}** won.")
    elif f["winner"] != f[side]:
        if stage["qualified"] is not None:
            raise planner.PlanError(
                "This stage already has confirmed qualification. Correct the winner with the existing result "
                "correction first (it asks before reopening qualification), then record the score again.")
        planner.correct_result(plan, fixture_id, side)
        new_winner = True
        notes.append(f"Official winner corrected to **{f[side]}**.")
    planner.record_score(plan, fixture_id, ms.payload(rec))
    _, saved = planner.find_match(plan, fixture_id)
    features = [key for key in (("results", "points") if new_winner else ("points",))
                if admin.flow.mode(gid, key) != "stopped"]
    if features:
        saved["flow_event"] = {"revision": revision + 1, "features": features}
    admin.store.save(gid, sid, revision, plan)
    admin.wake.set()
    if stage["qualified"] is not None:
        notes.append("Confirmed qualification for this stage was **not** changed; tables show the corrected figures.")
    return notes


def apply_legacy(db, gid, match, rec, user_id, *, correct, source=None):
    """Record/correct a legacy-stage scorecard. Returns ('new'|'unchanged'|'corrected', notes)."""
    if match["competition_key"] is None:
        raise ms.ScoreError("This legacy stage has no verified competition. Use +competition linkstage first.")
    status = ms.record(db, gid, match["competition_key"], match["scope"], match["id"], rec, user_id,
                       correct=correct, source=source)
    notes = []
    if source is not None:
        notes.append("Linked to the statistics import of this match, so it is counted once.")
    if rec.result in (ms.A, ms.B):
        notes.append("Wins and losses of legacy tables still use the existing result commands.")
    return status, notes


# ------------------------------------------------------------------------ UI

class ScoreForm(discord.ui.Modal):
    def __init__(self, panel, match, existing):
        super().__init__(title=("Correct score" if existing else "Record score")[:45], timeout=600)
        self.panel, self.match = panel, match
        rec = existing
        settings = (comp_settings.get(panel.cog.bot.db, panel.guild_id, match["competition_key"])
                    if match["competition_key"] else None)

        def innings(inn):
            return f"{inn.runs}/{inn.wickets} {ms.balls_text(inn.balls)}" if inn else ""
        if rec:
            flags = {(True, True): "both", (True, False): "A", (False, True): "B"}.get(
                (rec.a.all_out, rec.b.all_out), "none")
            overs = "" if rec.scheduled_overs is None else str(rec.scheduled_overs)
            result = {ms.A: "A", ms.B: "B", ms.TIE: "tie", ms.NR: "nr"}[rec.result]
        else:
            flags, result = "none", ""
            overs = "" if not settings or settings.scheduled_overs is None else str(settings.scheduled_overs)
        self.a = discord.ui.TextInput(label=f"A · {match['a']}"[:45], placeholder="runs/wickets overs, e.g. 142/6 20.0",
                                      default=innings(rec.a if rec else None), max_length=24)
        self.b = discord.ui.TextInput(label=f"B · {match['b']}"[:45], placeholder="runs/wickets overs, e.g. 131/10 18.3",
                                      default=innings(rec.b if rec else None), max_length=24)
        self.overs = discord.ui.TextInput(label="Scheduled overs (empty if unknown)", default=overs,
                                          required=False, max_length=3)
        self.all_out = discord.ui.TextInput(label="All out? none / A / B / both", default=flags,
                                            required=False, max_length=4)
        self.result = discord.ui.TextInput(label="Official result: A / B / tie / nr", default=result, max_length=9)
        for item in (self.a, self.b, self.overs, self.all_out, self.result):
            self.add_item(item)

    async def on_submit(self, interaction):
        try:
            rec = ms.parse_form(self.match["a"], self.match["b"], self.a.value, self.b.value,
                                self.overs.value, self.all_out.value, self.result.value)
        except ms.ScoreError as exc:
            await interaction.response.send_message(f"❌ {exc}\nOpen the match again to retry.", ephemeral=True)
            return
        await self.panel.review(interaction, self.match, rec)


class ConfirmView(discord.ui.View):
    def __init__(self, panel, match, rec, existing, candidates):
        super().__init__(timeout=300)
        self.panel, self.match, self.rec, self.existing = panel, match, rec, existing
        self.source = None
        self.needs_link = len(candidates) > 1 and existing is None
        if self.needs_link:
            menu = discord.ui.Select(placeholder="Which statistics import is this match?", row=0, options=[
                discord.SelectOption(label="None: score only (no import)", value="none")] + [
                discord.SelectOption(label=f"Statistics import {src}", value=str(src)) for src in candidates[:24]])
            menu.callback = self.pick
            self.menu = menu
            self.add_item(menu)
            self.confirm.disabled = True
        elif len(candidates) == 1 and existing is None:
            self.source = candidates[0]

    async def interaction_check(self, interaction):
        return await self.panel.interaction_check(interaction)

    async def pick(self, interaction):
        value = self.menu.values[0]
        self.source = None if value == "none" else int(value)
        self.confirm.disabled = False
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, row=1)
    async def confirm(self, interaction, button):
        cog, gid, match, rec = self.panel.cog, self.panel.guild_id, self.match, self.rec
        try:
            if match["kind"] == "planner":
                admin = cog.bot.get_cog("TournamentAdmin")
                notes = apply_planner(admin, gid, self.panel.sid, self.panel.revision, match["id"], rec,
                                      interaction.user.id)
                text = "✅ Score saved. Standings recalculated.\n" + "\n".join(notes)
            else:
                status, notes = apply_legacy(cog.bot.db, gid, match, rec, interaction.user.id,
                                             correct=self.existing is not None, source=self.source)
                text = ("✅ Score already recorded exactly like this: nothing changed." if status == "unchanged"
                        else "✅ Score " + ("corrected" if status == "corrected" else "saved")
                        + ". Standings recalculate from the new totals.\n" + "\n".join(notes))
                legacy = cog.bot.get_cog("PointsTable")
                if status != "unchanged" and legacy is not None and hasattr(legacy, "_sync_points_images"):
                    await legacy._sync_points_images(gid)
        except (planner.PlanError, ms.ScoreError) as exc:
            text = f"❌ {exc}"
        except sqlite3.Error:
            text = "❌ Could not save the score. Please try again."
        self.stop()
        await interaction.response.edit_message(content=text, view=None, allowed_mentions=MENTIONS)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing was saved.", view=None)


class ScorePanel(discord.ui.View):
    def __init__(self, cog, owner, gid, matches, sid=None, revision=None):
        super().__init__(timeout=300)
        self.cog, self.owner, self.guild_id, self.matches = cog, owner, gid, matches
        self.sid, self.revision = sid, revision
        self.page, self.pages = 0, max(1, (len(matches) + 24) // 25)
        self.menu = discord.ui.Select(placeholder="Choose a match", row=0)
        self.menu.callback = self.choose
        self.add_item(self.menu)
        self.fill()

    def fill(self):
        chunk = self.matches[self.page * 25:(self.page + 1) * 25]
        self.menu.options = [discord.SelectOption(label=m["label"][:100], description=m["detail"][:100], value=str(i))
                             for i, m in enumerate(chunk, start=self.page * 25)]
        self.previous.disabled = self.page == 0
        self.next_page.disabled = self.page + 1 >= self.pages

    def caption(self):
        return f"Choose the match to record or correct · page {self.page + 1}/{self.pages}"

    async def interaction_check(self, interaction):
        ok = (interaction.user.id == self.owner and interaction.guild_id == self.guild_id
              and await staff(self.cog.bot, interaction.user, interaction.guild, interaction.channel_id))
        if not ok:
            await interaction.response.send_message("You cannot use this panel.", ephemeral=True)
        return ok

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.fill()
        await interaction.response.edit_message(content=self.caption(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, row=1)
    async def next_page(self, interaction, button):
        self.page = min(self.pages - 1, self.page + 1)
        self.fill()
        await interaction.response.edit_message(content=self.caption(), view=self)

    def existing(self, match):
        """The previously recorded scorecard of the match, if any."""
        if match["kind"] == "planner":
            state = self.cog.bot.get_cog("TournamentAdmin").store.current(self.guild_id)
            if not state:
                return None
            try:
                _, f = planner.find_match(state[2], match["id"])
            except planner.PlanError:
                return None
            return ms.from_payload(f["score"]) if f.get("score") else None
        found = ms.get(self.cog.bot.db, self.guild_id, match["competition_key"], match["scope"], match["id"])
        return found[0] if found else None

    async def choose(self, interaction):
        match = self.matches[int(self.menu.values[0])]
        if match["kind"] == "legacy" and match["competition_key"] is None:
            return await interaction.response.send_message(
                "This legacy stage has no verified competition. Ask an admin to use +competition linkstage.",
                ephemeral=True)
        await interaction.response.send_modal(ScoreForm(self, match, self.existing(match)))

    async def review(self, interaction, match, rec):
        existing = self.existing(match)
        candidates = []
        if match["kind"] == "legacy":
            candidates = ms.candidate_imports(self.cog.bot.db, self.guild_id, match["competition_key"],
                                              match["a"], match["b"])
        view = ConfirmView(self, match, rec, existing, candidates)
        text = ("**Correcting an existing score.** Previous: " + ms.describe(existing).replace("\n", " · ") + "\n"
                if existing else "")
        text += "**New scorecard**\n" + ms.describe(rec)
        if match["kind"] == "legacy" and view.needs_link:
            text += ("\n\nSeveral unlinked statistics imports exist for these teams. Choose the one for this match "
                     "(or none) so it is not counted twice.")
        elif match["kind"] == "legacy" and view.source is not None:
            text += f"\n\nWill be linked to statistics import {view.source} so the match is counted once."
        await interaction.response.send_message(text, view=view, ephemeral=True, allowed_mentions=MENTIONS)


class RecordScore(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="recordscore", aliases=["score", "scorecard"])
    @commands.guild_only()
    async def record_score(self, ctx):
        """Staff: record or correct a match's official scorecard (feeds RPWR / NRR and standings)."""
        if not await staff(self.bot, ctx.author, ctx.guild, ctx.channel.id):
            return await ctx.reply("You need Manage Server permission to record scores.", mention_author=False)
        state = bridge.active(self.bot, ctx.guild.id)
        if state:
            admin, sid, revision, _plan = state
            matches, extra = planner_matches(admin, ctx.guild.id), dict(sid=sid, revision=revision)
        else:
            matches, extra = legacy_matches(self.bot, ctx.guild.id), {}
        if not matches:
            return await ctx.reply("No matches to score yet. Create a tournament (+auto) or generate fixtures first.",
                                   mention_author=False)
        view = ScorePanel(self, ctx.author.id, ctx.guild.id, matches, **extra)
        await ctx.reply(view.caption(), view=view, mention_author=False, allowed_mentions=MENTIONS)


async def setup(bot):
    await bot.add_cog(RecordScore(bot))
