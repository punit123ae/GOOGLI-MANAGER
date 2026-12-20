"""+setranking: choose how each competition's points table is ranked (per server)."""
from __future__ import annotations

import discord
from discord.ext import commands

from . import competitions as comps
from . import ranking
from . import tournament_planner as planner
from .tournament_admin import staff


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
    def __init__(self, cog, author_id, guild, selected):
        super().__init__(timeout=300)
        self.cog, self.author_id, self.guild, self.selected = cog, author_id, guild, selected
        self.notice = ""
        self.competition_menu = comps.CompetitionMenu(cog.bot.db, guild.id, selected,
                                                      placeholder="Competition", row=0)
        self.competition_menu.callback = self.choose_competition
        self.method_menu = MethodSelect(self.current())
        self.add_item(self.competition_menu)
        self.add_item(self.method_menu)

    def current(self):
        return ranking.get_method(self.cog.bot.db, self.guild.id, self.selected)

    def text(self):
        name = comps.label(self.cog.bot.db, self.guild.id, self.selected)
        label, description, _ = ranking.METHODS[self.current()]
        body = (f"**Ranking method** · {discord.utils.escape_markdown(name)}\n"
                f"Current: **{label}** — {description}\n"
                "Choose a competition, then a method. Tie Breakers uses the original points-table design; "
                "RPWR uses the new one. NRR is coming soon.")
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
            ranking.set_method(self.cog.bot.db, self.guild.id, self.selected, method, interaction.user.id)
            admin = self.cog.bot.get_cog("TournamentAdmin")
            changed = admin.apply_ranking(self.guild.id, self.selected, method) if admin else []
            label = ranking.METHODS[method][0]
            self.notice = f"✅ Ranking set to **{label}**."
            if changed:
                self.notice += "\nUpdated unfinished tournament stages: " + ", ".join(changed) + ". Finished stages keep their recorded results."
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
        """Choose Tie Breakers, RPWR or NRR (coming soon) for a competition."""
        if not await staff(self.bot, ctx.author, ctx.guild, ctx.channel.id):
            return await ctx.reply("You need Manage Server permission to change ranking methods.", mention_author=False)
        selected = comps.default(self.bot.db, ctx.guild.id)
        view = RankingView(self, ctx.author.id, ctx.guild, selected)
        await ctx.reply(view.text(), view=view, mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(SetRanking(bot))
