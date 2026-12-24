"""+compsettings: the per-competition settings panel (per server).

One dropdown-based command configures a competition's ranking method, fielding &
catch tracking, match format / scheduled overs and points for match results.
Every value is stored under (server, competition), so changing one competition
never changes another competition or another server.
"""
from __future__ import annotations

from dataclasses import replace
import sqlite3
import sys

import discord
from discord.ext import commands

from cogs.tournaments import comp_settings
from cogs.tournaments import competitions as comps
from cogs.standings import ranking
from cogs.tournaments import tournament_planner as planner, tournament_bridge as bridge


def points_target(bot, gid):
    """Default to the competition the current +points stage actually uses."""
    current = bridge.active(bot, gid)
    if current:
        admin, season, _, _ = current
        try:
            stage = bridge.selected_stage(current, gid)
        except planner.PlanError:
            return None
        return (bridge.stage_label(stage), admin.stats_key_for(gid, stage["competition"]),
                season, stage["competition"], planner.table_method(stage))
    points = bot.get_cog("PointsTable")
    target = getattr(points, "ranking_target", lambda _: None)(gid)
    if target:
        name, key = target
        return name, key, None, None, ranking.get_method(bot.db, gid, key)
    return None


def method_options(current):
    options = []
    for key, (label, description, available) in ranking.METHODS.items():
        options.append(discord.SelectOption(
            label=("TBS" if key == ranking.TIEBREAK else label) + ("" if available else " — Coming Soon"),
            description=description[:100], value=key, default=key == current))
    return options


def fielding_options(enabled):
    return [
        discord.SelectOption(label="Fielding & catches: Enabled", value="on", default=enabled is True,
                             description="Catch statistics and leaderboards are shown"),
        discord.SelectOption(label="Fielding & catches: Disabled", value="off", default=enabled is False,
                             description="Fielding is hidden everywhere for this competition"),
    ]


def format_options(settings):
    options = [discord.SelectOption(label="Match format: not set", value="none",
                                    description="Scheduled overs unknown (all-out NRR shows N/A)",
                                    default=settings.scheduled_overs is None)]
    for overs in comp_settings.OVERS_PRESETS:
        options.append(discord.SelectOption(label=f"T{overs} · {overs} overs", value=str(overs),
                                            default=settings.scheduled_overs == overs))
    return options


def points_options(settings):
    options = []
    for key, (label, *_rest) in comp_settings.POINT_PRESETS.items():
        options.append(discord.SelectOption(label=label, value=key, default=key == settings.points_key))
    if settings.points_key not in comp_settings.POINT_PRESETS:      # a scheme saved some other way
        options[0:0] = [discord.SelectOption(label=settings.points_label()[:100], value=settings.points_key,
                                             default=True)]
    return options[:25]


class MethodSelect(discord.ui.Select):
    def __init__(self, current):
        super().__init__(placeholder="Ranking method", min_values=1, max_values=1,
                         options=method_options(current), row=1)

    async def callback(self, interaction):
        await self.view.choose_method(interaction, self.values[0])


class FieldingSelect(discord.ui.Select):
    def __init__(self, enabled):
        super().__init__(placeholder="Fielding & catches", min_values=1, max_values=1,
                         options=fielding_options(enabled), row=2)

    async def callback(self, interaction):
        await self.view.choose_fielding(interaction, self.values[0] == "on")


class OptionalSelect(discord.ui.Select):
    def __init__(self, settings, unlinked):
        options = points_options(settings)
        for option in options:
            option.value = "points:" + option.value
            option.default = False
        if not unlinked:
            formats = format_options(settings)
            for option in formats:
                option.value = "format:" + option.value
                option.default = False
            options = formats + options
        super().__init__(placeholder="Match format or result points", options=options, row=3)

    async def callback(self, interaction):
        kind, value = self.values[0].split(":", 1)
        if kind == "format":
            await self.view.choose_format(interaction, None if value == "none" else int(value))
        else:
            await self.view.choose_points(interaction, value)


class RankingView(discord.ui.View):
    def __init__(self, cog, author_id, guild, selected, *, unlinked=None):
        super().__init__(timeout=300)
        self.cog, self.author_id, self.guild, self.selected = cog, author_id, guild, selected
        self.notice = ""
        self.unlinked = unlinked
        self.draft = {}
        self.competition_menu = comps.CompetitionMenu(cog.bot.db, guild.id, None if unlinked else selected,
                                                      placeholder="Competition", row=0)
        self.competition_menu.callback = self.choose_competition
        self.add_item(self.competition_menu)
        self.method_menu = MethodSelect(None)
        self.add_item(self.method_menu)
        self.fielding_menu = FieldingSelect(None)
        if not unlinked:
            self.add_item(self.fielding_menu)
        self.optional = OptionalSelect(self.settings(), bool(unlinked))
        self.add_item(self.optional)
        self.refresh()

    def settings(self):
        if self.unlinked:
            target = points_target(self.cog.bot, self.guild.id)
            method = target[4] if target and (target[2], target[3]) == self.unlinked else ranking.TIEBREAK
            return comp_settings.CompetitionSettings(self.guild.id, "", ranking=method)
        return comp_settings.get(self.cog.bot.db, self.guild.id, self.selected)

    def ready(self):
        return (bool(self.draft) and
                (self.unlinked or self.settings().configured or {"ranking", "fielding_enabled"} <= self.draft.keys()))

    def text(self):
        saved = self.settings()
        settings = replace(saved, **self.draft)
        name = self.unlinked[1] if self.unlinked else comps.label(self.cog.bot.db, self.guild.id, self.selected)
        body = f"**Competition settings** · {discord.utils.escape_markdown(name)}\n"
        if self.unlinked:
            body += "\n".join(settings.summary_lines()[::3])
            body += "\nLink this older tournament in +auto → Channels to configure its statistics."
        else:
            lines = settings.summary_lines()
            if not saved.configured:
                if "ranking" not in self.draft:
                    lines[0] = "Ranking: Choose TBS, NRR, or RPWR"
                if "fielding_enabled" not in self.draft:
                    lines[1] = "Fielding & catches: Choose ON or OFF"
            body += "\n".join(lines)
            if not saved.configured:
                body += "\nChoose both required settings, then select **Save settings**."
        if self.draft:
            body += "\n**Unsaved changes** — press Save to apply."
        return body + (f"\n\n{self.notice}" if self.notice else "")

    async def interaction_check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This settings panel belongs to another administrator. Run `+compsettings` to open your own.", ephemeral=True)
            return False
        if not comp_settings.can_configure(self.cog.bot, interaction.guild, interaction.user):
            await interaction.response.send_message("You need the **Manage Server** permission to edit these settings.", ephemeral=True)
            return False
        return True

    def refresh(self):
        saved = self.settings()
        settings = replace(saved, **self.draft)
        self.method_menu.options = method_options(settings.ranking if self.unlinked or saved.configured or "ranking" in self.draft else None)
        self.fielding_menu.options = fielding_options(
            settings.fielding_enabled if saved.configured or "fielding_enabled" in self.draft else None)
        self.save.disabled = not self.ready()

    async def _finish(self, interaction):
        self.refresh()
        await interaction.response.edit_message(content=self.text(), view=self)

    async def choose_competition(self, interaction):
        if await self.competition_menu.navigate(interaction):
            return
        selected = self.competition_menu.values[0]
        if selected not in comps.catalog(self.cog.bot.db, self.guild.id):
            return await interaction.response.send_message("**Competition unavailable.** Run `+compsettings` again and select an active competition.", ephemeral=True)
        if selected != self.selected or self.unlinked:
            self.notice = "Unsaved changes were discarded when you switched competitions." if self.draft else ""
            self.draft.clear()
        if self.unlinked:
            self.unlinked = None
            self.add_item(self.fielding_menu)
            self.remove_item(self.optional)
            self.optional = OptionalSelect(self.settings(), False)
            self.add_item(self.optional)
        self.selected = self.competition_menu.selected = selected
        self.competition_menu.options = comps.options(self.cog.bot.db, self.guild.id, selected,
                                                      self.competition_menu.competition_page)
        await self._finish(interaction)

    async def choose_method(self, interaction, method):
        try:
            ranking.require_selectable(method)
        except ranking.RankingError as exc:
            self.notice = str(exc)
        else:
            self.draft["ranking"] = method
            self.notice = ""
        await self._finish(interaction)

    async def choose_fielding(self, interaction, enabled):
        self.draft["fielding_enabled"] = enabled
        self.notice = ""
        await self._finish(interaction)

    async def choose_format(self, interaction, overs):
        if not self.unlinked:
            self.draft.update(scheduled_overs=overs, match_format=f"T{overs}" if overs is not None else None)
        self.notice = ""
        await self._finish(interaction)

    async def choose_points(self, interaction, key):
        if key in comp_settings.POINT_PRESETS:
            _, win, loss, tie, nr = comp_settings.POINT_PRESETS[key]
            self.draft.update(win_points=win, loss_points=loss, tie_points=tie, nr_points=nr)
            self.notice = ""
        else:
            self.notice = "Choose one of the listed points schemes."
        await self._finish(interaction)

    @discord.ui.button(label="Save settings", style=discord.ButtonStyle.success, row=4)
    async def save(self, interaction, _button):
        bot, gid = self.cog.bot, self.guild.id
        if not comp_settings.can_configure(bot, interaction.guild, interaction.user):
            return await interaction.response.send_message("You need the **Manage Server** permission to edit these settings.", ephemeral=True)
        admin = bot.get_cog("TournamentAdmin")
        try:
            if not self.ready():
                return await interaction.response.send_message("Select a ranking method and the required competition settings before pressing **Save**.", ephemeral=True)
            if not self.unlinked and self.selected not in comps.catalog(bot.db, gid):
                raise comp_settings.SettingsError("**Competition unavailable.** Run `+compsettings` again and select an active competition.")
            settings = comp_settings.validate(replace(self.settings(), **self.draft))
            season, name = self.unlinked or (None, None)
            if self.unlinked and admin is None:
                raise planner.PlanError("Tournament unavailable. Run +compsettings again.")
            if admin is not None:
                if "ranking" in self.draft:
                    admin.apply_ranking(gid, None if name else self.selected, settings.ranking,
                                        competition=name, season=season)
                if "win_points" in self.draft:
                    admin.apply_points(gid, None if name else self.selected, settings.win_points, settings.loss_points,
                                       competition=name, season=season)
            if not self.unlinked:
                comp_settings.confirm(bot.db, gid, self.selected, interaction.user.id, **self.draft)
                teaminfo = sys.modules.get("cogs.teams.membership")
                if teaminfo is not None:
                    teaminfo.invalidate_profile_cache(gid)
            self.draft.clear()
            self.notice = "**Settings saved.** To make further changes, run `+compsettings`."
        except sqlite3.Error as exc:
            print(f"[compsettings] database error for server {gid}: {exc}", flush=True)
            return await interaction.response.send_message(
                "**Unable to save.** The settings database is unavailable. Try again or contact bot staff.", ephemeral=True)
        except (comp_settings.SettingsError, ranking.RankingError, planner.PlanError) as exc:
            self.notice = f"Could not save settings. {exc}"
            return await self._finish(interaction)
        await self._finish(interaction)
        legacy = bot.get_cog("PointsTable")
        if legacy is not None and hasattr(legacy, "_sync_points_images"):
            await legacy._sync_points_images(gid)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


class SetRanking(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="compsettings", aliases=["setranking", "competitionsettings"])
    @commands.guild_only()
    async def set_ranking(self, ctx):
        """Change a competition's ranking, fielding, match format and points."""
        if not comp_settings.can_configure(self.bot, ctx.guild, ctx.author):
            return await ctx.reply("**Permission required.** You need **Manage Server** to change competition settings.", mention_author=False)
        target = points_target(self.bot, ctx.guild.id)
        selected = target[1] if target and target[1] else comps.default(self.bot.db, ctx.guild.id)
        unlinked = (target[2], target[3]) if target and target[2] is not None and target[1] is None else None
        view = RankingView(self, ctx.author.id, ctx.guild, selected, unlinked=unlinked)
        await ctx.reply(view.text(), view=view, mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SetRanking(bot))
