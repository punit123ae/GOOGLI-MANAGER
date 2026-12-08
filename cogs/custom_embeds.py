"""Interactive per-server custom embed builder."""

import json
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

import discord
from discord.ext import commands

DB_PATH = Path("custom_embeds.db")


def valid_url(value):
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


class CustomEmbeds(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect(str(DB_PATH))
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS custom_embeds (
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                PRIMARY KEY (guild_id, name)
            )"""
        )
        self.db.commit()

    def cog_unload(self):
        self.db.close()

    async def ask(self, ctx, prompt):
        await ctx.send(prompt)

        def check(m):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id and m.guild and m.guild.id == ctx.guild.id

        try:
            return await self.bot.wait_for("message", check=check, timeout=180)
        except Exception:
            raise

    @commands.command(name="embedcreate", aliases=["makeembed", "createembed"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def embed_create(self, ctx):
        """Create and save a custom server embed through a guided setup."""
        try:
            msg = await self.ask(ctx, "**Custom Embed Builder**\nSend a short name for this embed (example: `hall-of-champions`).")
            name = re.sub(r"[^a-z0-9_-]", "", msg.content.lower().strip().replace(" ", "-"))[:40]
            if not name:
                return await ctx.send("That name isn't valid. Run `+embedcreate` again.")

            msg = await self.ask(ctx, "Send the **embed title** (or `-` to leave it blank).")
            title = "" if msg.content.strip() == "-" else msg.content[:256]

            msg = await self.ask(ctx, "Send the **description** (or `-` for none). You can use Discord markdown.")
            description = "" if msg.content.strip() == "-" else msg.content[:4000]

            msg = await self.ask(ctx, "Send the **colour** as hex, like `#E63946` (or `-` for Discord blurple).")
            colour_text = msg.content.strip().lstrip("#")
            if colour_text == "-":
                colour = 0x5865F2
            elif re.fullmatch(r"[0-9a-fA-F]{6}", colour_text):
                colour = int(colour_text, 16)
            else:
                return await ctx.send("Invalid colour. Run `+embedcreate` again and use a 6-digit hex colour.")

            fields = []
            await ctx.send("Now add **fields** one by one as `Field name | Field value`. Send `done` when finished (up to 25).")
            while len(fields) < 25:
                msg = await self.ask(ctx, f"Field {len(fields)+1}: `Name | Value` or `done`.")
                if msg.content.strip().lower() == "done":
                    break
                if "|" not in msg.content:
                    await ctx.send("Use `Field name | Field value`.")
                    continue
                field_name, field_value = [x.strip() for x in msg.content.split("|", 1)]
                if not field_name or not field_value:
                    await ctx.send("Both field name and value are required.")
                    continue
                fields.append({"name": field_name[:256], "value": field_value[:1024], "inline": False})

            msg = await self.ask(ctx, "Send a **footer** (or `-` for none).")
            footer = "" if msg.content.strip() == "-" else msg.content[:2048]

            msg = await self.ask(ctx, "Send a **thumbnail image URL** (or `-` to skip).")
            thumbnail = msg.content.strip()
            if thumbnail != "-" and not valid_url(thumbnail):
                return await ctx.send("That thumbnail URL isn't valid. Run `+embedcreate` again.")

            msg = await self.ask(ctx, "Send a **large image URL** (or `-` to skip).")
            image = msg.content.strip()
            if image != "-" and not valid_url(image):
                return await ctx.send("That image URL isn't valid. Run `+embedcreate` again.")

            payload = {
                "title": title, "description": description, "colour": colour,
                "fields": fields, "footer": footer,
                "thumbnail": "" if thumbnail == "-" else thumbnail,
                "image": "" if image == "-" else image,
            }
            embed = self.build_embed(payload)
            if len(embed) > 6000:
                return await ctx.send("The embed exceeds Discord's 6,000-character total limit. Nothing was saved.")
            self.db.execute(
                "INSERT OR REPLACE INTO custom_embeds (guild_id, name, payload, created_by) VALUES (?, ?, ?, ?)",
                (ctx.guild.id, name, json.dumps(payload), ctx.author.id),
            )
            self.db.commit()
            await ctx.send(f"Saved embed **{name}**. Posting it here now:")
            await ctx.send(embed=embed)
        except TimeoutError:
            await ctx.send("Setup timed out. Run `+embedcreate` to start again.")

    @staticmethod
    def build_embed(data):
        embed = discord.Embed(
            title=data.get("title") or None,
            description=data.get("description") or None,
            colour=int(data.get("colour", 0x5865F2)),
        )
        for field in data.get("fields", [])[:25]:
            embed.add_field(name=field["name"], value=field["value"], inline=bool(field.get("inline", False)))
        if data.get("footer"):
            embed.set_footer(text=data["footer"])
        if data.get("thumbnail"):
            embed.set_thumbnail(url=data["thumbnail"])
        if data.get("image"):
            embed.set_image(url=data["image"])
        return embed

    @commands.command(name="embedpost", aliases=["postembed", "sendembed"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def embed_post(self, ctx, name: str, channel: discord.TextChannel = None):
        """Post a saved embed in this server; optional channel mention."""
        row = self.db.execute(
            "SELECT payload FROM custom_embeds WHERE guild_id=? AND name=?",
            (ctx.guild.id, name.lower()),
        ).fetchone()
        if not row:
            return await ctx.send("I couldn't find that embed. Use `+embedlist` to see saved embeds.")
        target = channel or ctx.channel
        embed = self.build_embed(json.loads(row[0]))
        if len(embed) > 6000:
            return await ctx.send("This saved embed exceeds Discord's 6,000-character limit. Recreate it with shorter text.")
        await target.send(embed=embed)
        if target.id != ctx.channel.id:
            await ctx.reply(f"Posted **{name}** in {target.mention}.", mention_author=False)

    @commands.command(name="embedlist", aliases=["listembeds"])
    @commands.guild_only()
    async def embed_list(self, ctx):
        rows = self.db.execute(
            "SELECT name FROM custom_embeds WHERE guild_id=? ORDER BY name",
            (ctx.guild.id,),
        ).fetchall()
        if not rows:
            return await ctx.send("No saved embeds yet. Use `+embedcreate`.")
        await ctx.send("**Saved embeds:** " + ", ".join(f"`{row[0]}`" for row in rows))

    @commands.command(name="embeddelete", aliases=["deleteembed"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    async def embed_delete(self, ctx, name: str):
        cur = self.db.execute(
            "DELETE FROM custom_embeds WHERE guild_id=? AND name=?",
            (ctx.guild.id, name.lower()),
        )
        self.db.commit()
        await ctx.send("Embed deleted." if cur.rowcount else "I couldn't find that embed.")

async def setup(bot):
    await bot.add_cog(CustomEmbeds(bot))
