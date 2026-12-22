"""+serverstats: the main bot owner can look at any server from the bot's DMs.

Pick a server from a dropdown, then open its overview, a player's stats card, the leaderboard or the points table.
Only the one main owner (BOT_OWNER_ID) can use it; anyone else gets no reply at all.
"""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import discord
from discord.ext import commands

from cogs.tournaments import competitions as comps
from cogs.admin.utility import BOT_OWNER_ID

log = logging.getLogger(__name__)
PAGE = 25
TEAM_DB = "team_registration.db"


class DMContext:
    """Looks enough like a command context for the existing stats / leaderboard / points code to run
    for ANOTHER server while the answer goes to the owner's DM (or wherever the owner asked)."""

    def __init__(self, bot, author, channel, guild):
        self.bot, self.author, self.channel, self.guild = bot, author, channel, guild
        self.prefix = bot.prefix_store.get(guild.id)
        self.command = None
        self.interaction = None
        self.message = SimpleNamespace(id=0, author=author, channel=channel, guild=guild, reference=None,
                                       attachments=[], content="", jump_url=None)

    async def send(self, *args, **kwargs):
        kwargs.pop("mention_author", None)
        kwargs.pop("reference", None)
        return await self.channel.send(*args, **kwargs)

    async def reply(self, *args, **kwargs):
        return await self.send(*args, **kwargs)

    def typing(self):
        return self.channel.typing()


def _count(db, sql, args=()):
    try:
        row = db.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0
    except sqlite3.Error:
        return None


def overview_embed(bot, guild) -> discord.Embed:
    """Plain facts about one server, read straight from the databases (each section is best effort)."""
    db = bot.db
    embed = discord.Embed(title=f"{guild.name}", color=discord.Color.blurple(),
                          description=f"Server ID `{guild.id}` · {guild.member_count or '?'} members · prefix "
                                      f"`{bot.prefix_store.get(guild.id)}`")
    try:
        catalog = comps.catalog(db, guild.id)
    except Exception:
        catalog = {}
    lines = []
    for key in catalog:
        matches = _count(db, "SELECT COUNT(*) FROM stats_imports WHERE guild_id=? AND competition=?", (guild.id, key))
        players = _count(db, "SELECT COUNT(DISTINCT s.user_id) FROM player_match_stats s JOIN stats_imports i "
                             "ON i.source_message_id=s.source_message_id WHERE i.guild_id=? AND i.competition=?",
                         (guild.id, key))
        lines.append(f"**{comps.label(db, guild.id, key)}** · {matches if matches is not None else '?'} matches · "
                     f"{players if players is not None else '?'} players")
    embed.add_field(name="Statistics", value="\n".join(lines)[:1024] or "No competitions.", inline=False)
    teams = None
    if Path(TEAM_DB).is_file():
        try:
            with closing(sqlite3.connect(TEAM_DB, timeout=5)) as conn:
                teams = _count(conn, "SELECT COUNT(*) FROM registered_teams WHERE guild_id=? AND LOWER(status)='approved'",
                               (guild.id,))
        except sqlite3.Error:
            teams = None
    embed.add_field(name="Teams", value=f"{teams if teams is not None else 'unavailable'} approved", inline=True)
    predictions = _count(db, "SELECT COUNT(*) FROM predict_matches WHERE guild_id=?", (guild.id,))
    embed.add_field(name="Predictions", value=f"{predictions if predictions is not None else 'unavailable'} matches", inline=True)
    automation = bot.get_cog("Automation")
    if automation is not None:
        try:
            counts = automation.core.counts(guild.id)
            registered = len(automation.core.matches(guild.id, limit=1000))
            embed.add_field(name="Automation", value=f"{registered} registered matches · queue: "
                            + (", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "empty"), inline=False)
        except Exception:
            pass
    embed.set_footer(text="Pick what to open below")
    return embed


class _OwnerView(discord.ui.View):
    def __init__(self, bot, owner_id):
        super().__init__(timeout=900)
        self.bot, self.owner_id = bot, owner_id
        self.message = None

    async def interaction_check(self, interaction):
        if interaction.user.id != BOT_OWNER_ID or interaction.user.id != self.owner_id:
            return False            # not the owner: no answer at all
        return True

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class ServerPickerView(_OwnerView):
    def __init__(self, bot, owner_id, page=0):
        super().__init__(bot, owner_id)
        self.guilds = sorted(bot.guilds, key=lambda g: g.name.casefold())
        self.page = max(0, min(page, max(0, (len(self.guilds) - 1) // PAGE)))
        chunk = self.guilds[self.page * PAGE:(self.page + 1) * PAGE]
        select = discord.ui.Select(placeholder="Choose a server…" if chunk else "No servers",
                                   options=[discord.SelectOption(label=g.name[:100], value=str(g.id),
                                                                  description=f"{g.member_count or '?'} members"[:100])
                                            for g in chunk] or [discord.SelectOption(label="None", value="0")],
                                   disabled=not chunk)
        select.callback = self._chosen
        self.add_item(select)
        pages = (len(self.guilds) + PAGE - 1) // PAGE
        if pages > 1:
            prev_button = discord.ui.Button(label="◀ Previous", disabled=self.page == 0, row=1)
            next_button = discord.ui.Button(label="Next ▶", disabled=self.page >= pages - 1, row=1)
            prev_button.callback = self._go(-1)
            next_button.callback = self._go(+1)
            self.add_item(prev_button)
            self.add_item(next_button)

    def _go(self, step):
        async def callback(interaction):
            view = ServerPickerView(self.bot, self.owner_id, self.page + step)
            view.message = self.message
            await interaction.response.edit_message(embed=picker_embed(self.bot, view.page), view=view)
        return callback

    async def _chosen(self, interaction):
        guild = self.bot.get_guild(int(interaction.data["values"][0]))
        if guild is None:
            return await interaction.response.send_message("I'm not in that server any more.", ephemeral=True)
        view = ServerMenuView(self.bot, self.owner_id, guild)
        view.message = self.message
        await interaction.response.edit_message(embed=overview_embed(self.bot, guild), view=view)


def picker_embed(bot, page=0):
    total = len(bot.guilds)
    return discord.Embed(title="Server viewer", color=discord.Color.blurple(),
                         description=f"I'm in **{total}** server(s). Choose one to look at its stats, leaderboard "
                                     f"or points table from here." + (f"\nPage {page + 1}" if total > PAGE else ""))


class PlayerModal(discord.ui.Modal, title="Player stats"):
    player = discord.ui.TextInput(label="Player (mention, user ID or name)", max_length=100, required=True)

    def __init__(self, bot, guild):
        super().__init__()
        self.bot, self.guild = bot, guild

    async def on_submit(self, interaction):
        await interaction.response.defer()
        stats = self.bot.get_cog("Stats")
        if stats is None:
            return await interaction.followup.send("The statistics cog is not loaded.")
        ctx = DMContext(self.bot, interaction.user, interaction.channel or await interaction.user.create_dm(), self.guild)
        try:
            await stats._render_player_stats(ctx, str(self.player.value).strip(), comps.default(self.bot.db, self.guild.id))
        except Exception:
            log.exception("owner viewer: stats failed for %s", self.guild.id)
            await interaction.followup.send("I couldn't build that stats card. The console has the details.")


class ServerMenuView(_OwnerView):
    def __init__(self, bot, owner_id, guild):
        super().__init__(bot, owner_id)
        self.guild = guild
        for label, handler, style in (("Overview", self._overview, discord.ButtonStyle.secondary),
                                      ("Player stats", self._player, discord.ButtonStyle.primary),
                                      ("Leaderboard", self._leaderboard, discord.ButtonStyle.primary),
                                      ("Points table", self._points, discord.ButtonStyle.primary),
                                      ("Change server", self._change, discord.ButtonStyle.secondary)):
            button = discord.ui.Button(label=label, style=style)
            button.callback = handler
            self.add_item(button)

    def _ctx(self, interaction):
        return DMContext(self.bot, interaction.user, interaction.channel, self.guild)

    async def _overview(self, interaction):
        await interaction.response.edit_message(embed=overview_embed(self.bot, self.guild), view=self)

    async def _player(self, interaction):
        await interaction.response.send_modal(PlayerModal(self.bot, self.guild))

    async def _run(self, interaction, cog_name, command_name, **kwargs):
        await interaction.response.defer()
        cog = self.bot.get_cog(cog_name)
        command = self.bot.get_command(command_name)
        if cog is None or command is None:
            return await interaction.followup.send(f"`{command_name}` is not available.")
        try:
            await command.callback(cog, self._ctx(interaction), **kwargs)
        except Exception:
            log.exception("owner viewer: %s failed for %s", command_name, self.guild.id)
            await interaction.followup.send(f"I couldn't run `{command_name}` for that server. The console has the details.")

    async def _leaderboard(self, interaction):
        await self._run(interaction, "LeaderboardCog", "lb")

    async def _points(self, interaction):
        await self._run(interaction, "PointsTable", "points", stage_name=None)

    async def _change(self, interaction):
        view = ServerPickerView(self.bot, self.owner_id)
        view.message = self.message
        await interaction.response.edit_message(embed=picker_embed(self.bot), view=view)


class OwnerDM(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="serverstats", aliases=["serverview", "sv"])
    async def server_stats(self, ctx):
        """Owner only: pick a server and view its stats, leaderboard or points table (works in DMs)."""
        if ctx.author.id != BOT_OWNER_ID:
            return                      # no reply for anyone else
        view = ServerPickerView(self.bot, ctx.author.id)
        view.message = await ctx.send(embed=picker_embed(self.bot), view=view)


async def setup(bot):
    await bot.add_cog(OwnerDM(bot))
