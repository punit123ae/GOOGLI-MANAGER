"""+setranking: the per-competition settings panel (per server).

One dropdown-based command configures a competition's ranking method, fielding &
catch tracking, match format / scheduled overs and points for match results.
Every value is stored under (server, competition), so changing one competition
never changes another competition or another server.
"""
from __future__ import annotations

import discord
from discord.ext import commands

from . import comp_settings
from . import competitions as comps
from . import ranking
from . import tournament_planner as planner, tournament_bridge as bridge
from .tournament_admin import staff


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
            label=label + ("" if available else " — Coming Soon"),
            description=description[:100], value=key, default=key == current))
    return options


def fielding_options(enabled):
    return [
        discord.SelectOption(label="Fielding & catches: Enabled", value="on", default=enabled,
                             description="Catch statistics and leaderboards are shown"),
        discord.SelectOption(label="Fielding & catches: Disabled", value="off", default=not enabled,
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


class FormatSelect(discord.ui.Select):
    def __init__(self, settings):
        super().__init__(placeholder="Match format & scheduled overs", min_values=1, max_values=1,
                         options=format_options(settings), row=3)

    async def callback(self, interaction):
        value = self.values[0]
        await self.view.choose_format(interaction, None if value == "none" else int(value))


class PointsSelect(discord.ui.Select):
    def __init__(self, settings):
        super().__init__(placeholder="Points for match results", min_values=1, max_values=1,
                         options=points_options(settings), row=4)

    async def callback(self, interaction):
        await self.view.choose_points(interaction, self.values[0])


class RankingView(discord.ui.View):
    def __init__(self, cog, author_id, guild, selected, *, unlinked=None):
        super().__init__(timeout=300)
        self.cog, self.author_id, self.guild, self.selected = cog, author_id, guild, selected
        self.notice = ""
        self.unlinked = unlinked
        if not unlinked:
            self.competition_menu = comps.CompetitionMenu(cog.bot.db, guild.id, selected,
                                                          placeholder="Competition", row=0)
            self.competition_menu.callback = self.choose_competition
            self.add_item(self.competition_menu)
        self.method_menu = MethodSelect(self.current())
        self.add_item(self.method_menu)
        self.fielding_menu = self.format_menu = None
        if not unlinked:     # these settings live with the statistics competition
            settings = self.settings()
            self.fielding_menu = FieldingSelect(settings.fielding_enabled)
            self.format_menu = FormatSelect(settings)
            self.add_item(self.fielding_menu)
            self.add_item(self.format_menu)
        self.points_menu = PointsSelect(self.settings())
        self.add_item(self.points_menu)

    def settings(self):
        """Settings shown in the panel: of the selected competition (defaults for an unlinked tournament)."""
        if self.unlinked:
            return comp_settings.CompetitionSettings(self.guild.id, "", ranking=self.current())
        return comp_settings.get(self.cog.bot.db, self.guild.id, self.selected)

    def current(self):
        target = points_target(self.cog.bot, self.guild.id)
        if self.unlinked:
            if target and (target[2], target[3]) == self.unlinked:
                return target[4]
            return ranking.TIEBREAK
        if target and target[1] == self.selected:
            return target[4]
        return ranking.get_method(self.cog.bot.db, self.guild.id, self.selected)

    def text(self):
        target = points_target(self.cog.bot, self.guild.id)
        name = self.unlinked[1] if self.unlinked else comps.label(self.cog.bot.db, self.guild.id, self.selected)
        label, description, _ = ranking.METHODS[self.current()]
        body = (f"**Competition settings** · {discord.utils.escape_markdown(name)}\n"
                f"Ranking: **{label}** — {description}\n")
        if not self.unlinked:
            s = self.settings()
            body += (f"Fielding & catches: **{'Enabled' if s.fielding_enabled else 'Disabled'}**\n"
                     f"Match format: **{s.format_label()}**\n")
        body += (f"Points: **{self.settings().points_label()}**\n"
                 + ("Change any setting below. " if self.unlinked else "Choose a competition, then change its settings. ")
                 + "Each competition keeps its own settings.")
        if self.unlinked:
            body += "\nThis older tournament competition is not linked to a statistics competition. The stage's ranking and points still change; link stats in +auto → Channels."
        if target:
            body += f"\nCurrent +points stage: **{discord.utils.escape_markdown(target[0])}**."
            if not self.unlinked and target[1] != self.selected:
                body += "\nThis is a different competition. Its settings will not change the current +points stage."
        return body + (f"\n\n{self.notice}" if self.notice else "")

    async def interaction_check(self, interaction):
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Run `+setranking` yourself to change this.", ephemeral=True)
            return False
        if not await staff(self.cog.bot, interaction.user, interaction.guild, interaction.channel_id):
            await interaction.response.send_message("You need Manage Server permission.", ephemeral=True)
            return False
        return True

    def refresh(self):
        self.method_menu.options = method_options(self.current())
        settings = self.settings()
        if self.fielding_menu is not None:
            self.fielding_menu.options = fielding_options(settings.fielding_enabled)
            self.format_menu.options = format_options(settings)
        self.points_menu.options = points_options(settings)

    async def _finish(self, interaction):
        self.refresh()
        await interaction.response.edit_message(content=self.text(), view=self)

    async def choose_competition(self, interaction):
        if await self.competition_menu.navigate(interaction):
            return
        self.selected = self.competition_menu.values[0]
        self.competition_menu.selected = self.selected
        self.competition_menu.options = comps.options(self.cog.bot.db, self.guild.id, self.selected,
                                                      self.competition_menu.competition_page)
        self.notice = ""
        await self._finish(interaction)

    def _known_competition(self):
        if self.selected not in comps.catalog(self.cog.bot.db, self.guild.id):
            raise planner.PlanError("Competition unavailable; run +setranking again.")

    async def choose_method(self, interaction, method):
        try:
            ranking.require_selectable(method)
            admin = self.cog.bot.get_cog("TournamentAdmin")
            if self.unlinked:
                if not admin:
                    raise planner.PlanError("Tournament unavailable; run +setranking again.")
                season, competition = self.unlinked
                changed = admin.apply_ranking(self.guild.id, None, method, competition=competition, season=season)
            else:
                self._known_competition()
                changed = admin.apply_ranking(self.guild.id, self.selected, method) if admin else []
                ranking.set_method(self.cog.bot.db, self.guild.id, self.selected, method, interaction.user.id)
            label = ranking.METHODS[method][0]
            self.notice = f"✅ Ranking set to **{label}**."
            if changed:
                self.notice += "\nUpdated tables: " + ", ".join(changed) + ". Finished-stage tables are alternate views; official qualification stays unchanged."
            elif admin and bridge.active(self.cog.bot, self.guild.id):
                self.notice += "\nNo tournament tables needed updating for this selection. Check the current +points stage above."
        except (ranking.RankingError, planner.PlanError) as exc:
            self.notice = f"❌ {exc}"
        await self._finish(interaction)

    async def choose_fielding(self, interaction, enabled):
        try:
            if self.unlinked:
                raise planner.PlanError("Link this tournament to a statistics competition first (+auto → Channels).")
            self._known_competition()
            comp_settings.update(self.cog.bot.db, self.guild.id, self.selected, interaction.user.id,
                                 fielding_enabled=bool(enabled))
            self.notice = (f"✅ Fielding & catches **{'enabled' if enabled else 'disabled'}** for this competition only. "
                           "Existing catch records are kept; they are simply hidden while disabled."
                           if not enabled else "✅ Fielding & catches **enabled** for this competition only.")
        except (comp_settings.SettingsError, planner.PlanError) as exc:
            self.notice = f"❌ {exc}"
        await self._finish(interaction)

    async def choose_format(self, interaction, overs):
        try:
            if self.unlinked:
                raise planner.PlanError("Link this tournament to a statistics competition first (+auto → Channels).")
            self._known_competition()
            s = comp_settings.set_format(self.cog.bot.db, self.guild.id, self.selected, overs, interaction.user.id)
            self.notice = ("✅ Match format cleared. Recorded scorecards must state their own overs; an all-out innings "
                           "without scheduled overs makes NRR N/A." if overs is None else
                           f"✅ Match format set to **{s.format_label()}**. +recordscore uses it as the default; "
                           "already recorded scorecards keep their own overs.")
        except (comp_settings.SettingsError, planner.PlanError) as exc:
            self.notice = f"❌ {exc}"
        await self._finish(interaction)

    async def choose_points(self, interaction, key):
        try:
            if key not in comp_settings.POINT_PRESETS:
                raise comp_settings.SettingsError("Choose one of the listed points schemes.")
            _, win, loss, tie, nr = comp_settings.POINT_PRESETS[key]
            admin = self.cog.bot.get_cog("TournamentAdmin")
            if self.unlinked:
                if not admin:
                    raise planner.PlanError("Tournament unavailable; run +setranking again.")
                season, competition = self.unlinked
                changed = admin.apply_points(self.guild.id, None, win, loss, competition=competition, season=season)
            else:
                self._known_competition()
                comp_settings.set_points_preset(self.cog.bot.db, self.guild.id, self.selected, key, interaction.user.id)
                changed = admin.apply_points(self.guild.id, self.selected, win, loss) if admin else []
                legacy = self.cog.bot.get_cog("PointsTable")
                if legacy is not None and hasattr(legacy, "_sync_points_images"):
                    await legacy._sync_points_images(self.guild.id)      # cached +points images use the new points
            self.notice = f"✅ Points set to **{comp_settings.POINT_PRESETS[key][0]}**."
            if changed:
                self.notice += "\nUpdated tournament stages: " + ", ".join(changed) + ". Completed stages keep their official table."
        except (comp_settings.SettingsError, planner.PlanError) as exc:
            self.notice = f"❌ {exc}"
        await self._finish(interaction)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


class SetRanking(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="setranking", aliases=["compsettings", "competitionsettings"])
    @commands.guild_only()
    async def set_ranking(self, ctx):
        """Change a competition's ranking, fielding, match format and points."""
        if not await staff(self.bot, ctx.author, ctx.guild, ctx.channel.id):
            return await ctx.reply("You need Manage Server permission to change competition settings.", mention_author=False)
        target = points_target(self.bot, ctx.guild.id)
        selected = target[1] if target and target[1] else comps.default(self.bot.db, ctx.guild.id)
        unlinked = (target[2], target[3]) if target and target[2] is not None and target[1] is None else None
        view = RankingView(self, ctx.author.id, ctx.guild, selected, unlinked=unlinked)
        await ctx.reply(view.text(), view=view, mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SetRanking(bot))
