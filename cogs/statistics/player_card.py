"""Player card selection and payload preparation for the Stats cog."""

import asyncio
import io
from contextlib import suppress

import discord
from discord.ext import commands

from cogs.rendering import player_card
from cogs.shared.prefix_store import prefix_for
from cogs.statistics.h2h import fetch_avatar, render_png, team_role_color
from cogs.statistics.player_ratings import rate_player
from cogs.tournaments import comp_settings, competitions as comps


class PlayerCardCompetition(comps.CompetitionMenu):
    async def callback(self, interaction):
        view = self.view
        if not self.options or view.lock.locked():
            await interaction.response.send_message("The card is updating. Try again in a moment.", ephemeral=True)
            return
        async with view.lock:
            available = comps.catalog(self.db, self.gid)
            if not any(key in available for key in self.allowed):
                await interaction.response.send_message(
                    "Those competitions have changed. Open the player card again.", ephemeral=True)
                return
            if await self.navigate(interaction):
                return
            key = self.values[0]
            if key not in self.allowed:
                await interaction.response.send_message("Choose a competition from this menu.", ephemeral=True)
                return
            await interaction.response.defer()
            file = await card_file(view.stats, view.ctx, view.member, key)
            if file is None:
                await interaction.followup.send("That competition changed. Open the card again to refresh your choices.",
                                                ephemeral=True)
                return
            self.selected = key
            self.options = comps.options(self.db, self.gid, key, self.competition_page, allowed=self.allowed)
            await interaction.edit_original_response(content=None, attachments=[file], view=view)


class PlayerCardView(discord.ui.View):
    def __init__(self, stats, ctx, member, keys):
        super().__init__(timeout=120)
        self.stats, self.ctx, self.member = stats, ctx, member
        self.lock = asyncio.Lock()
        self.message = None
        self.add_item(PlayerCardCompetition(stats.db, ctx.guild.id, allowed=tuple(keys),
                                            placeholder="Choose a competition"))

    async def interaction_check(self, interaction):
        if interaction.user.id == self.ctx.author.id:
            return True
        await interaction.response.send_message(
            f"Open your own card with `{prefix_for(interaction)}playercard`.", ephemeral=True)
        return False

    async def on_timeout(self):
        if self.message is not None:
            with suppress(discord.HTTPException):
                await self.message.edit(view=None)


async def card_file(stats, ctx, member, key):
    from cogs.statistics.stats import totals

    db, guild = stats.db, ctx.guild
    settings = comp_settings.get(db, guild.id, key)
    if key not in comps.catalog(db, guild.id) or not settings.configured:
        return None
    rows = stats.get_player_rows(guild.id, member.id, key)
    if settings.fielding_enabled:
        caught, dropped, _ = stats.get_fielding_stats(guild.id, member.id, key)
    else:
        caught = dropped = 0
    ratings = rate_player(rows, caught, dropped, fielding_enabled=settings.fielding_enabled)
    core = stats.bot.get_cog("TeamRegistration")
    team = core._membership(guild.id, member.id) if core else None
    avatar = await core._fetch_avatar(member, size=512) if core else await fetch_avatar(stats.bot, member)
    logo = None
    if team:
        compare = stats.bot.get_cog("CompareTeams")
        logo = await compare._logo_for(ctx, team) if compare else await core._team_logo_bytes(ctx, team)
    image = await render_png(
        player_card.render, name=member.name, team_name=team["name"] if team else None,
        team_color=team_role_color(core, guild, team) if team else None, team_logo=logo,
        avatar=avatar, competition=comps.label(db, guild.id, key), ratings=ratings,
        totals=totals(rows), caught=caught, dropped=dropped, fielding_enabled=settings.fielding_enabled,
    )
    if key not in comps.catalog(db, guild.id) or settings != comp_settings.get(db, guild.id, key):
        return None
    return discord.File(io.BytesIO(image), filename="googli-player-card.png")


async def show(stats, ctx, player):
    member = ctx.author
    if player:
        try:
            member = await commands.MemberConverter().convert(ctx, player)
        except commands.MemberNotFound:
            member, matches = await stats.find_member_by_name(ctx.guild, player)
            if member is None:
                reason = "Several members match that name." if matches else "I couldn't find that player."
                await ctx.reply(f"{reason} Use a mention or user ID with `{prefix_for(ctx)}playercard`.",
                                mention_author=False)
                return
    keys = [key for key in comps.catalog(stats.db, ctx.guild.id)
            if comp_settings.get(stats.db, ctx.guild.id, key).configured]
    if not keys:
        await ctx.reply(comp_settings.setup_message(stats.bot, ctx.guild, ctx.author), mention_author=False)
    elif len(keys) == 1:
        async with ctx.typing():
            file = await card_file(stats, ctx, member, keys[0])
        if file:
            await ctx.reply(file=file, mention_author=False)
        else:
            await ctx.reply("That competition changed while the card was rendering. Try again.", mention_author=False)
    else:
        view = PlayerCardView(stats, ctx, member, keys)
        view.message = await ctx.reply("Choose a competition for the player card.", view=view, mention_author=False)
