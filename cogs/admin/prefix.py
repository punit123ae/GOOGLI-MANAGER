"""+setprefix / +prefix: each server can choose its own command prefix. @mention always works."""
from __future__ import annotations

import discord
from discord.ext import commands

from cogs.shared.prefix_store import validate
from cogs.admin.utility import is_real_bot_owner, is_server_manager


class Prefix(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def _may_change(self, ctx) -> bool:
        perms = ctx.author.guild_permissions
        return bool(perms.manage_guild or perms.administrator
                    or is_real_bot_owner(self.bot, ctx.author.id)
                    or is_server_manager(self.bot, ctx.guild.id, ctx.author.id))

    @commands.command(name="prefix")
    @commands.guild_only()
    async def show_prefix(self, ctx):
        """Show this server's command prefix."""
        current = self.bot.prefix_store.get(ctx.guild.id)
        await ctx.reply(f"__**Server prefix**__\nCurrent prefix: `{current}`\nExample: `{current}stats`\nYou can also use {self.bot.user.mention} `stats`.",
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="setprefix")
    @commands.guild_only()
    async def set_prefix(self, ctx, new_prefix: str = None):
        """Change this server's prefix: +setprefix <new prefix>. The old prefix stops working (mentions always work)."""
        if not self._may_change(ctx):
            return await ctx.reply("**Permission required.** You need **Manage Server** to change the prefix.", mention_author=False)
        clean, why = validate(new_prefix or "")
        if clean is None:
            return await ctx.reply(why, mention_author=False)
        old = self.bot.prefix_store.get(ctx.guild.id)
        if clean == old:
            return await ctx.reply(f"The prefix is already set to `{old}`. Nothing changed.", mention_author=False)
        self.bot.prefix_store.set(ctx.guild.id, clean)
        await ctx.reply(f"**Prefix updated**\nPrevious: `{old}`\nNew: `{clean}`\nTry: "
                        f"`{clean}stats`\n`{old}` no longer works here. You can still mention me: {self.bot.user.mention} `stats`.",
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Prefix(bot))
