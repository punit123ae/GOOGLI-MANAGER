"""Live team draws for the Kashmir Titans Discord bot.

Load this extension with: await bot.load_extension("draws")
It reads approved teams from the same team_registration.db file used by teams.py.
Live-draw settings are saved separately in livedraw_settings.db.
"""

from cogs.shared.prefix_store import prefix_for
import asyncio
import random
import sqlite3
from pathlib import Path

import discord
from discord.ext import commands

from cogs.admin.utility import is_bot_owner_id, owner_or_whitelisted

OWNER_ID = 1014568928682459198
TICK = "✅"
CROSS = "❌"
TEAM_DB = Path("team_registration.db")
SETTINGS_DB = Path("livedraw_settings.db")


class LiveDraws(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect(str(SETTINGS_DB))
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS live_draw_settings (
                guild_id INTEGER NOT NULL,
                setting_key TEXT NOT NULL,
                setting_name TEXT NOT NULL,
                group_count INTEGER NOT NULL,
                team_names_json TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                PRIMARY KEY (guild_id, setting_key)
            )"""
        )
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS secret_draw_groups (
                guild_id INTEGER NOT NULL,
                setting_key TEXT NOT NULL,
                team_key TEXT NOT NULL,
                team_name TEXT NOT NULL,
                group_index INTEGER NOT NULL,
                assigned_by INTEGER NOT NULL,
                PRIMARY KEY (guild_id, setting_key, team_key)
            )"""
        )
        # Unregistered (name-only) teams added during setup. Older databases get the column on startup.
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(live_draw_settings)").fetchall()]
        if "unregistered_json" not in columns:
            self.db.execute("ALTER TABLE live_draw_settings ADD COLUMN unregistered_json TEXT NOT NULL DEFAULT '[]'")
        self.db.commit()
        self.active_guilds = set()
        self.cancel_events = {}
        self.active_draw_owners = {}

    def cog_unload(self):
        self.db.close()

    @staticmethod
    def _setting_key(name):
        return " ".join(name.casefold().split())

    def _approved_teams(self, guild_id):
        if not TEAM_DB.exists():
            raise FileNotFoundError(
                f"I couldn't find `{TEAM_DB}` in the bot's current working directory. "
                "Make sure draws.py is running from the same directory as the existing bot."
            )
        conn = sqlite3.connect(str(TEAM_DB))
        conn.row_factory = sqlite3.Row
        try:
            # Match the existing TeamRegistration database schema exactly.
            rows = conn.execute(
                "SELECT name FROM registered_teams "
                "WHERE guild_id=? AND status='approved' ORDER BY name COLLATE NOCASE",
                (guild_id,),
            ).fetchall()
            return [row["name"] for row in rows]
        finally:
            conn.close()

    async def _wait_for_reply(self, ctx, timeout=180):
        def check(message):
            return (
                message.author.id == ctx.author.id
                and message.channel.id == ctx.channel.id
                and message.guild is not None
                and message.guild.id == ctx.guild.id
            )

        return await self.bot.wait_for("message", check=check, timeout=timeout)

    async def _send_team_list(self, ctx, names):
        lines = [f"{i}. {discord.utils.escape_markdown(name)}" for i, name in enumerate(names, 1)]
        chunks = []
        current = ""
        for line in lines:
            addition = line + "\n"
            if len(current) + len(addition) > 1850:
                chunks.append(current.rstrip())
                current = ""
            current += addition
        if current:
            chunks.append(current.rstrip())
        for index, chunk in enumerate(chunks, 1):
            heading = f"**Detected approved teams ({len(names)} total)**" if index == 1 else f"**Team list — continued ({index}/{len(chunks)})**"
            await ctx.send(f"{heading}\n{chunk}")

    @commands.command(name="setuplivedraws")
    @commands.guild_only()
    async def setup_live_draws(self, ctx):
        """Interactively save a live-draw setting for this server."""
        if not await owner_or_whitelisted(ctx):
            await ctx.send('Ask a tournament admin to manage the draw.')
            return

        try:
            teams = self._approved_teams(ctx.guild.id)
        except (sqlite3.Error, FileNotFoundError) as exc:
            import logging
            logging.getLogger(__name__).exception("tournaments/draws request failed")
            await ctx.send('**Team data unavailable.** Contact bot staff if this continues.')
            return

        if not teams:
            await ctx.send('No approved teams yet.')
            return

        await ctx.send("**1/4 — Verify teams**\nCheck the teams below. Reply `yes` to continue or `no` to cancel.")
        await self._send_team_list(ctx, teams)
        try:
            answer = (await self._wait_for_reply(ctx)).content.strip().casefold()
        except asyncio.TimeoutError:
            await ctx.send(f'Draw setup expired. Restart with `{prefix_for(ctx)}setuplivedraws`.')
            return
        if answer not in ("yes", "y"):
            await ctx.send("Setup cancelled. Nothing was saved.")
            return

        await ctx.send(
            "**2/4 — Additional teams**\nEnter unregistered team names separated by commas, e.g. `Team Alpha, Team Beta`, or reply `none`."
        )
        try:
            extra_raw = (await self._wait_for_reply(ctx)).content.strip()
        except asyncio.TimeoutError:
            await ctx.send(f'Draw setup expired. Restart with `{prefix_for(ctx)}setuplivedraws`.')
            return
        unregistered = []
        if extra_raw.casefold() not in ("none", "no", "n", "skip"):
            taken = {self._setting_key(name) for name in teams}
            for raw in extra_raw.replace("\n", ",").split(","):
                name = " ".join(raw.split())
                if not name:
                    continue
                if len(name) > 50:
                    await ctx.send(f'`{name[:60]}` is longer than 50 characters. Run `{prefix_for(ctx)}setuplivedraws` again. Nothing was saved.')
                    return
                name_key = self._setting_key(name)
                if name_key in taken:
                    await ctx.send(
                        f'**{discord.utils.escape_markdown(name)}** is already a registered team or was listed twice. Run `{prefix_for(ctx)}setuplivedraws` again. Nothing was saved.'
                    )
                    return
                taken.add(name_key)
                unregistered.append(name)
        teams = teams + unregistered

        await ctx.send(
            f"**3/4 — Number of groups**\nThere are **{len(teams)} teams** "
            f"({len(teams) - len(unregistered)} registered + {len(unregistered)} unregistered). "
            f"How many groups? Enter a number from 1 to {len(teams)}."
        )
        try:
            reply = await self._wait_for_reply(ctx)
            group_count = int(reply.content.strip())
        except asyncio.TimeoutError:
            await ctx.send(f'Draw setup expired. Restart with `{prefix_for(ctx)}setuplivedraws`.')
            return
        except ValueError:
            await ctx.send(f'**Invalid number.** Enter a whole number when prompted. Run `{prefix_for(ctx)}setuplivedraws` to restart.')
            return
        if not 1 <= group_count <= len(teams):
            await ctx.send(f'Choose a number from 1 to {len(teams)}. Run `{prefix_for(ctx)}setuplivedraws` again.')
            return

        await ctx.send("**4/4 — Setting name**\nWhat should this live-draw setting be called? Example: `MY TOURNAMENT S1`.")
        try:
            setting_name = (await self._wait_for_reply(ctx)).content.strip()
        except asyncio.TimeoutError:
            await ctx.send(f'Draw setup expired. Restart with `{prefix_for(ctx)}setuplivedraws`.')
            return
        if not setting_name or len(setting_name) > 80:
            await ctx.send(f'The setting name must be between 1 and 80 characters. Run `{prefix_for(ctx)}setuplivedraws` again.')
            return

        import json
        key = self._setting_key(setting_name)
        self.db.execute(
            "INSERT INTO live_draw_settings(guild_id, setting_key, setting_name, group_count, team_names_json, created_by, unregistered_json) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(guild_id, setting_key) DO UPDATE SET "
            "setting_name=excluded.setting_name, group_count=excluded.group_count, "
            "team_names_json=excluded.team_names_json, created_by=excluded.created_by, "
            "unregistered_json=excluded.unregistered_json",
            (ctx.guild.id, key, setting_name, group_count, json.dumps(teams, ensure_ascii=False), ctx.author.id,
             json.dumps(unregistered, ensure_ascii=False)),
        )
        self.db.commit()
        await ctx.send(
            f'Live-draw setting **{discord.utils.escape_markdown(setting_name)}** saved.\nTeams: **{len(teams)}** ({len(unregistered)} unregistered) | Groups: **{group_count}**\nStart it with `{prefix_for(ctx)}startgroupdraws {setting_name}`.'
        )

    def _is_bot_owner(self, ctx):
        return is_bot_owner_id(self.bot, ctx.author.id)

    def can_cancel_live_draw(self, ctx):
        return (
            ctx.guild is not None
            and self.active_draw_owners.get(ctx.guild.id) == ctx.author.id
        )

    @staticmethod
    def _group_labels(group_count):
        return [chr(ord("A") + i) if i < 26 else str(i + 1) for i in range(group_count)]

    @commands.command(name="setdrawgroup")
    @commands.guild_only()
    async def set_draw_group(self, ctx, *, details: str):
        """Privately assign one team to a group for a saved draw setting."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can manage secret draw assignments.")
            return

        parts = [part.strip() for part in details.split("|", 2)]
        if len(parts) != 3 or not all(parts):
            await ctx.send(
                f'**Usage:** `{prefix_for(ctx)}setdrawgroup SETTING NAME | TEAM NAME | GROUP`\nExample: `{prefix_for(ctx)}setdrawgroup MY TOURNAMENT S1 | Team Alpha | A`'
            )
            return

        setting_name, team_name, group_label = parts
        setting_key = self._setting_key(setting_name)
        setting = self.db.execute(
            "SELECT * FROM live_draw_settings WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, setting_key),
        ).fetchone()
        if not setting:
            await ctx.send(f"Draw setting **{discord.utils.escape_markdown(setting_name)}** was not found.")
            return

        import json
        saved_teams = json.loads(setting["team_names_json"])
        matching = [name for name in saved_teams if name.casefold() == team_name.casefold()]
        if not matching:
            await ctx.send(f"Team **{discord.utils.escape_markdown(team_name)}** is not in this draw setting's approved team list.")
            return
        actual_team = matching[0]
        labels = self._group_labels(setting["group_count"])
        normalized_label = group_label.strip().upper()
        if normalized_label not in labels:
            await ctx.send(f"Invalid group. Choose one of: {', '.join(labels)}.")
            return

        self.db.execute(
            "INSERT INTO secret_draw_groups(guild_id, setting_key, team_key, team_name, group_index, assigned_by) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(guild_id, setting_key, team_key) DO UPDATE SET "
            "team_name=excluded.team_name, group_index=excluded.group_index, assigned_by=excluded.assigned_by",
            (ctx.guild.id, setting_key, self._setting_key(actual_team), actual_team,
             labels.index(normalized_label), ctx.author.id),
        )
        self.db.commit()
        setting_label = discord.utils.escape_markdown(setting["setting_name"])
        await ctx.send(
            f"Secret assignment saved for **{setting_label}**. "
            f"The team will be placed in Group {normalized_label}."
        )

    @commands.command(name="listdrawgroups")
    @commands.guild_only()
    async def list_draw_groups(self, ctx, *, setting_name: str):
        """Show secret assignments to the bot owner by DM only."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can view secret draw assignments.")
            return
        key = self._setting_key(setting_name)
        setting = self.db.execute(
            "SELECT * FROM live_draw_settings WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        ).fetchone()
        if not setting:
            await ctx.send("That draw setting was not found.")
            return
        rows = self.db.execute(
            "SELECT team_name, group_index FROM secret_draw_groups WHERE guild_id=? AND setting_key=? ORDER BY team_name COLLATE NOCASE",
            (ctx.guild.id, key),
        ).fetchall()
        if not rows:
            await ctx.send(f"No secret assignments are saved for **{discord.utils.escape_markdown(setting['setting_name'])}**.")
            return
        labels = self._group_labels(setting["group_count"])
        lines = [f"**{discord.utils.escape_markdown(row['team_name'])}** → Group {labels[row['group_index']]}" for row in rows]
        await ctx.send(f"**Private assignments — {discord.utils.escape_markdown(setting['setting_name'])}**\n" + "\n".join(lines))

    @commands.command(name="cleardrawgroups")
    @commands.guild_only()
    async def clear_draw_groups(self, ctx, *, setting_name: str):
        """Clear all secret team assignments for one draw setting."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can clear secret draw assignments.")
            return
        key = self._setting_key(setting_name)
        cursor = self.db.execute(
            "DELETE FROM secret_draw_groups WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        )
        self.db.commit()
        await ctx.send(f"Cleared **{cursor.rowcount}** secret assignment(s) for **{discord.utils.escape_markdown(setting_name)}**.")

    @commands.command(name="viewgroupsetups", aliases=["listgroupsetups"])
    @commands.guild_only()
    async def view_group_setups(self, ctx):
        """Show all saved draw settings and their secret assignment counts to the bot owner."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can view secret group setups.")
            return

        settings = self.db.execute(
            "SELECT setting_key, setting_name, group_count FROM live_draw_settings "
            "WHERE guild_id=? ORDER BY setting_name COLLATE NOCASE",
            (ctx.guild.id,),
        ).fetchall()

        if not settings:
            await ctx.send("There are no saved draw setups in this server.")
            return

        lines = []
        for setting in settings:
            count = self.db.execute(
                "SELECT COUNT(*) FROM secret_draw_groups WHERE guild_id=? AND setting_key=?",
                (ctx.guild.id, setting["setting_key"]),
            ).fetchone()[0]
            labels = ", ".join(self._group_labels(setting["group_count"]))
            lines.append(
                f"**{discord.utils.escape_markdown(setting['setting_name'])}** — "
                f"{setting['group_count']} groups ({labels}) | "
                f"{count} secret assignment(s)"
            )

        chunks, current = [], "**Saved group draw setups (private)**\n"
        for line in lines:
            if len(current) + len(line) + 1 > 1900:
                chunks.append(current)
                current = ""
            current += line + "\n"
        if current:
            chunks.append(current)
        for chunk in chunks:
            await ctx.send(chunk)

    @commands.command(name="deletegroupsetup", aliases=["removegroupsetup"])
    @commands.guild_only()
    async def delete_group_setup(self, ctx, *, details: str):
        """Remove one team's secret group assignment from a draw setup."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can delete secret group assignments.")
            return

        parts = [part.strip() for part in details.split("|", 1)]
        if len(parts) != 2 or not all(parts):
            await ctx.send(
                f'**Usage:** `{prefix_for(ctx)}deletegroupsetup SETTING NAME | TEAM NAME`\nExample: `{prefix_for(ctx)}deletegroupsetup MY TOURNAMENT S1 | Team Alpha`'
            )
            return

        setting_name, team_name = parts
        setting_key = self._setting_key(setting_name)
        setting = self.db.execute(
            "SELECT setting_name FROM live_draw_settings WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, setting_key),
        ).fetchone()
        if not setting:
            await ctx.send(
                f"Draw setting **{discord.utils.escape_markdown(setting_name)}** was not found."
            )
            return

        cursor = self.db.execute(
            "DELETE FROM secret_draw_groups WHERE guild_id=? AND setting_key=? AND team_key=?",
            (ctx.guild.id, setting_key, self._setting_key(team_name)),
        )
        self.db.commit()
        if cursor.rowcount:
            await ctx.send(
                f"Removed the secret group assignment for **{discord.utils.escape_markdown(team_name)}** "
                f"from **{discord.utils.escape_markdown(setting['setting_name'])}**."
            )
        else:
            await ctx.send(
                f"No secret assignment was found for **{discord.utils.escape_markdown(team_name)}** "
                f"in **{discord.utils.escape_markdown(setting['setting_name'])}**."
            )

    @commands.command(name="deleteallgroupsetups", aliases=["deleteallgroupsetup", "resetgroupsetups"])
    @commands.guild_only()
    async def delete_all_group_setups(self, ctx):
        """Delete every saved live-draw setup and secret assignment in this server."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can delete all group draw setups.")
            return

        await ctx.send(
            "⚠️ **Confirm deletion of ALL group draw setups?**\n"
            "This removes every saved draw setting and every secret team-to-group assignment "
            "for this server. Reply `yes` to confirm or `no` to cancel."
        )
        try:
            reply = await self._wait_for_reply(ctx, timeout=30)
        except asyncio.TimeoutError:
            await ctx.send("Deletion cancelled because no confirmation was received.")
            return

        answer = reply.content.strip().casefold()
        if answer not in {"yes", "y"}:
            await ctx.send("Deletion cancelled. No group draw setups were changed.")
            return

        self.db.execute(
            "DELETE FROM secret_draw_groups WHERE guild_id=?",
            (ctx.guild.id,),
        )
        settings_cursor = self.db.execute(
            "DELETE FROM live_draw_settings WHERE guild_id=?",
            (ctx.guild.id,),
        )
        self.db.commit()
        await ctx.send(
            f"Deleted **{settings_cursor.rowcount}** saved group draw setup(s) "
            "and all associated secret assignments for this server."
        )

    @commands.command(name="deletelivedraw", aliases=["deletedrawsetup", "removelivedraw", "deletedraw"])
    @commands.guild_only()
    async def delete_live_draw(self, ctx, *, setting_name: str = None):
        """Delete one saved live-draw setup (and its secret assignments) by name."""
        if not self._is_bot_owner(ctx):
            await ctx.send("Only the bot owner can delete a saved draw setup.")
            return

        existing = self.db.execute(
            "SELECT setting_name FROM live_draw_settings WHERE guild_id=? ORDER BY setting_name COLLATE NOCASE",
            (ctx.guild.id,),
        ).fetchall()
        available = ", ".join(f"`{row['setting_name']}`" for row in existing) or "none"
        if not setting_name:
            await ctx.send(f'**Usage:** `{prefix_for(ctx)}deletelivedraw <setting name>`\nSaved setups: {available}')
            return

        key = self._setting_key(setting_name)
        setting = self.db.execute(
            "SELECT * FROM live_draw_settings WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        ).fetchone()
        if not setting:
            await ctx.send(
                f"I couldn't find the draw setup **{discord.utils.escape_markdown(setting_name)}**.\nSaved setups: {available}"
            )
            return
        if ctx.guild.id in self.active_guilds:
            await ctx.send(f'A live draw is running in this server. Stop it with `{prefix_for(ctx)}cancel` before deleting a setup.')
            return

        secret_count = self.db.execute(
            "SELECT COUNT(*) FROM secret_draw_groups WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        ).fetchone()[0]
        display = discord.utils.escape_markdown(setting["setting_name"])
        await ctx.send(
            f"⚠️ **Delete the draw setup {display}?**\n"
            f"This removes the setup and its **{secret_count}** secret team-to-group assignment(s). "
            "Other setups are not touched. Reply `yes` to confirm or `no` to cancel."
        )
        try:
            reply = await self._wait_for_reply(ctx, timeout=30)
        except asyncio.TimeoutError:
            await ctx.send("Deletion cancelled because no confirmation was received.")
            return
        if reply.content.strip().casefold() not in {"yes", "y"}:
            await ctx.send("Deletion cancelled. Nothing was changed.")
            return

        self.db.execute(
            "DELETE FROM secret_draw_groups WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        )
        self.db.execute(
            "DELETE FROM live_draw_settings WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        )
        self.db.commit()
        await ctx.send(f"🗑️ Deleted the draw setup **{display}** and its secret assignments.")

    @commands.command(name="cancel", aliases=["canceldraw", "stopdraw"])
    @commands.guild_only()
    async def cancel_live_draw(self, ctx):
        """Stop the currently running live draw in this server."""
        if not self.can_cancel_live_draw(ctx) and not await owner_or_whitelisted(ctx):
            await ctx.send("You are not authorized to cancel the live draw.")
            return

        cancel_event = self.cancel_events.get(ctx.guild.id)
        if cancel_event is None or cancel_event.is_set():
            await ctx.send("There is no live draw running in this server.")
            return

        cancel_event.set()
        await ctx.send("🛑 Live-draw cancellation requested. The draw will stop now.")

    @commands.command(name="startgroupdraws", aliases=["startlivedraw", "startlivedraws"])
    @commands.guild_only()
    async def start_live_draw(self, ctx, *, setting_name: str):
        """Draw one team at a time, retaining the complete draw in each new message."""
        if not await owner_or_whitelisted(ctx):
            await ctx.send('Ask a tournament admin to manage the draw.')
            return

        key = self._setting_key(setting_name)
        setting = self.db.execute(
            "SELECT * FROM live_draw_settings WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        ).fetchone()
        if not setting:
            await ctx.send(f"I couldn't find the live-draw setting **{discord.utils.escape_markdown(setting_name)}**. Run `{prefix_for(ctx)}setuplivedraws` first.")
            return
        if ctx.guild.id in self.active_guilds:
            await ctx.send("A live draw is already running in this server.")
            return

        import json
        try:
            current_teams = self._approved_teams(ctx.guild.id)
        except (sqlite3.Error, FileNotFoundError) as exc:
            import logging
            logging.getLogger(__name__).exception("tournaments/draws request failed")
            await ctx.send('**Team data unavailable.** Contact bot staff if this continues.')
            return
        saved_teams = json.loads(setting["team_names_json"])
        unregistered = json.loads(setting["unregistered_json"] or "[]")
        # Teams removed from approved status are automatically excluded. Newly
        # approved teams require a fresh setup so they cannot enter unnoticed.
        saved_lookup = {self._setting_key(name) for name in saved_teams}
        new_teams = [name for name in current_teams if self._setting_key(name) not in saved_lookup]
        if new_teams:
            await ctx.send(
                "Newly approved teams were found that are not part of this draw setup: "
                + ", ".join(discord.utils.escape_markdown(name) for name in new_teams)
                + ". Run `+setuplivedraws` again if they should be included."
            )
            return
        # Unregistered teams are never in the registration database, so they always stay.
        current_lookup = {self._setting_key(name) for name in current_teams} | {self._setting_key(name) for name in unregistered}
        saved_teams = [name for name in saved_teams if self._setting_key(name) in current_lookup]
        if len(saved_teams) < 2:
            await ctx.send("Fewer than 2 teams from this setup are still approved. No draw can be started.")
            return

        await self._send_team_list(ctx, saved_teams)
        await ctx.send("Select the teams for THIS stage by number, separated by commas (example: `1, 3, 5`). Reply `all` to include everyone or `cancel` to stop.")
        try:
            selection = (await self._wait_for_reply(ctx)).content.strip().casefold()
        except asyncio.TimeoutError:
            await ctx.send("Team selection timed out. No draw was started.")
            return
        if selection == "cancel":
            await ctx.send("Draw cancelled. No teams were changed.")
            return
        if selection != "all":
            try:
                indexes = [int(part.strip()) for part in selection.split(",") if part.strip()]
                if not indexes or len(indexes) != len(set(indexes)) or any(i < 1 or i > len(saved_teams) for i in indexes):
                    raise ValueError
            except ValueError:
                await ctx.send("Invalid selection. Use unique team numbers separated by commas, or `all`. Run the draw again.")
                return
            saved_teams = [saved_teams[i - 1] for i in indexes]
        if len(saved_teams) < 2:
            await ctx.send("Select at least 2 teams to run a group draw.")
            return
        if setting["group_count"] > len(saved_teams):
            await ctx.send(f"This setup has {setting['group_count']} groups but you selected only {len(saved_teams)} teams. Re-run setup with fewer groups or select more teams.")
            return

        group_count = setting["group_count"]
        groups = [[] for _ in range(group_count)]
        preset_rows = self.db.execute(
            "SELECT team_name, group_index FROM secret_draw_groups WHERE guild_id=? AND setting_key=?",
            (ctx.guild.id, key),
        ).fetchall()
        saved_lookup = {self._setting_key(name): name for name in saved_teams}
        preset = {}
        for row in preset_rows:
            team_key = self._setting_key(row["team_name"])
            if team_key in saved_lookup and 0 <= row["group_index"] < group_count:
                preset[saved_lookup[team_key]] = row["group_index"]

        preset_teams = [
            name
            for group_index in range(group_count)
            for name in saved_teams
            if preset.get(name) == group_index
        ]
        remaining_teams = [name for name in saved_teams if name not in preset]
        random.shuffle(remaining_teams)
        draw_order = [(name, preset[name]) for name in preset_teams]

        # Draw pre-assigned teams in group order, keeping teams in the same
        # group together. Continue the rotation after the last preset group.
        next_group_index = (
            (preset[preset_teams[-1]] + 1) % group_count
            if preset_teams else 0
        )
        for name in remaining_teams:
            draw_order.append((name, next_group_index))
            next_group_index = (next_group_index + 1) % group_count
        cancel_event = asyncio.Event()
        self.active_guilds.add(ctx.guild.id)
        self.cancel_events[ctx.guild.id] = cancel_event
        self.active_draw_owners[ctx.guild.id] = ctx.author.id
        try:
            total = len(draw_order)
            for drawn_count, (team_name, group_index) in enumerate(draw_order, 1):
                if cancel_event.is_set():
                    await ctx.send(
                        f"🛑 Live draw **{discord.utils.escape_markdown(setting['setting_name'])}** cancelled. "
                        f"**{drawn_count - 1}/{total} teams drawn.**"
                    )
                    return

                rolling = await ctx.send(
                    f"Randomly rolling a team from **{total} teams** in **3 seconds...**"
                )
                cancelled = False
                for seconds in (2, 1):
                    try:
                        await asyncio.wait_for(cancel_event.wait(), timeout=1)
                        cancelled = True
                        break
                    except asyncio.TimeoutError:
                        await rolling.edit(
                            content=f"Randomly rolling a team from **{total} teams** in **{seconds} second{'s' if seconds != 1 else ''}...**"
                        )
                if not cancelled:
                    try:
                        await asyncio.wait_for(cancel_event.wait(), timeout=1)
                        cancelled = True
                    except asyncio.TimeoutError:
                        pass
                if cancelled:
                    await rolling.edit(content="🛑 Live draw cancelled.")
                    await ctx.send(
                        f"🛑 Live draw **{discord.utils.escape_markdown(setting['setting_name'])}** cancelled. "
                        f"**{drawn_count - 1}/{total} teams drawn.**"
                    )
                    return

                await rolling.edit(
                    content=f"🎲 Randomly rolled **{discord.utils.escape_markdown(team_name)}** from **{total} teams**."
                )

                # The destination is fixed privately before the draw starts.
                # Pre-assigned teams are processed first; other teams have random balanced destinations.
                groups[group_index].append(team_name)
                content = self._format_results(setting["setting_name"], groups, drawn_count, total)
                await ctx.send(content)

                if drawn_count >= total:
                    break

                def check(message):
                    return (
                        message.author.id == ctx.author.id
                        and message.channel.id == ctx.channel.id
                        and message.guild is not None
                        and message.guild.id == ctx.guild.id
                        and message.content.strip().casefold() in {"next", "next draw"}
                    )

                next_task = asyncio.create_task(
                    self.bot.wait_for("message", check=check, timeout=300)
                )
                cancel_task = asyncio.create_task(cancel_event.wait())
                done, pending = await asyncio.wait(
                    {next_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if cancel_task in done and cancel_event.is_set():
                    await ctx.send(
                        f"🛑 Live draw **{discord.utils.escape_markdown(setting['setting_name'])}** cancelled. "
                        f"**{drawn_count}/{total} teams drawn.**"
                    )
                    return
                try:
                    await next_task
                except asyncio.TimeoutError:
                    await ctx.send(
                        f"Live draw **{setting['setting_name']}** ended due to 5 minutes of inactivity. "
                        f"**{drawn_count}/{total} teams drawn.**"
                    )
                    return

            await ctx.send(
                f"Live draw **{setting['setting_name']}** is complete — **{total}/{total} teams drawn**."
            )
        finally:
            self.active_guilds.discard(ctx.guild.id)
            self.cancel_events.pop(ctx.guild.id, None)
            self.active_draw_owners.pop(ctx.guild.id, None)

    @staticmethod
    def _format_results(setting_name, groups, drawn_count, total):
        letters = [chr(ord("A") + i) if i < 26 else f"{i + 1}" for i in range(len(groups))]
        lines = [f"## {setting_name}", ""]
        for index, teams in enumerate(groups):
            lines.append(f"**__GROUP - {letters[index]}__**")
            if teams:
                lines.extend(f"{number}. **__{name}__**" for number, name in enumerate(teams, 1))
            else:
                lines.append("No teams yet.")
            lines.append("")
        lines.append(f"*{drawn_count}/{total} teams drawn*")
        result = "\n".join(lines)
        if len(result) > 1900:
            # Discord's message limit is 2000 characters. Keep names safe from truncation.
            raise ValueError("The draw results exceed Discord's 2000-character message limit. Use fewer/shorter group names or team names.")
        return result


async def setup(bot):
    await bot.add_cog(LiveDraws(bot))
