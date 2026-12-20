"""+setranking: choose how each competition's points table is ranked (per server)."""
from __future__ import annotations

import discord
from discord.ext import commands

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


class MethodSelect(discord.ui.Select):
    def __init__(self, current):
        super().__init__(placeholder="Ranking method", min_values=1, max_values=1,
                         options=method_options(current), row=1)

    async def callback(self, interaction):
        await self.view.choose_method(interaction, self.values[0])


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
        body = (f"**Ranking method** · {discord.utils.escape_markdown(name)}\n"
                f"Current: **{label}** — {description}\n"
                + ("Choose a method. " if self.unlinked else "Choose a competition, then a method. ")
                + "Each method has its own points-table design.")
        if self.unlinked:
            body += "\nThis older tournament competition is not linked to a statistics competition. The stage's ranking still changes; link stats in +auto → Channels."
        if target:
            body += f"\nCurrent +points stage: **{discord.utils.escape_markdown(target[0])}**."
            if not self.unlinked and target[1] != self.selected:
                body += "\nThis is a different competition. Its setting will not change the current +points stage."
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

    async def choose_competition(self, interaction):
        if await self.competition_menu.navigate(interaction):
            return
        self.selected = self.competition_menu.values[0]
        self.competition_menu.selected = self.selected
        self.competition_menu.options = comps.options(self.cog.bot.db, self.guild.id, self.selected,
                                                      self.competition_menu.competition_page)
        self.notice = ""
        self.refresh()
        await interaction.response.edit_message(content=self.text(), view=self)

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
                if self.selected not in comps.catalog(self.cog.bot.db, self.guild.id):
                    raise planner.PlanError("Competition unavailable; run +setranking again.")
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
        self.refresh()
        await interaction.response.edit_message(content=self.text(), view=self)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


class SetRanking(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="setranking")
    @commands.guild_only()
    async def set_ranking(self, ctx):
        """Choose Tie Breakers, RPWR or NRR for a competition."""
        if not await staff(self.bot, ctx.author, ctx.guild, ctx.channel.id):
            return await ctx.reply("You need Manage Server permission to change ranking methods.", mention_author=False)
        target = points_target(self.bot, ctx.guild.id)
        selected = target[1] if target and target[1] else comps.default(self.bot.db, ctx.guild.id)
        unlinked = (target[2], target[3]) if target and target[2] is not None and target[1] is None else None
        view = RankingView(self, ctx.author.id, ctx.guild, selected, unlinked=unlinked)
        await ctx.reply(view.text(), view=view, mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SetRanking(bot))
