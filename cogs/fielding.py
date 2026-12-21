"""Hand Cricket catch tracking for Googli Manager.

Persistent fielding stats (per server, per player) stored in the bot's existing
SQLite database (bot.db), plus per-channel tracking switches that survive restarts.
"""

import asyncio
import io
import re
import sqlite3
import time

import discord
from discord.ext import commands

from . import comp_settings

from .utility import is_bot_owner_id

HANDCRICKET_BOT_ID = 753191385296928808
BOT_OWNER_ID = 1014568928682459198

# A catch opportunity is forgotten if no result arrives within this many seconds,
# so a stale "pending" can never be matched to an unrelated later result.
PENDING_TTL_SECONDS = 120
# Sanity cap for manually entered totals.
MAX_MANUAL_TOTAL = 1_000_000
PROMPT_TIMEOUT_SECONDS = 60
# A player needs at least this many catch chances (caught + dropped) to be ranked and
# get a "best / worst fielder" title, so one lucky catch can't make someone the best.
MIN_LABEL_CHANCES = 3


def _normalise_command_name(name):
    return str(name or "").strip().lower().lstrip("+!/").replace(" ", "")


def _member_has_whitelist_role(bot, guild_id, member, command_name):
    """Check the exact command's role whitelist stored by the utility cog."""
    if not guild_id or member is None:
        return False
    try:
        rows = bot.db.execute(
            "SELECT role_id FROM command_whitelist WHERE guild_id=? AND command_name=?",
            (int(guild_id), _normalise_command_name(command_name)),
        ).fetchall()
    except Exception:
        # If utility's whitelist table is unavailable, fail closed for non-owners.
        return False
    allowed = {int(row[0]) for row in rows}
    member_roles = {int(role.id) for role in getattr(member, "roles", [])}
    return bool(allowed & member_roles)


def _efficiency(caught, dropped):
    total = caught + dropped
    return caught / total * 100 if total else 0.0


def _rank_fielders(stats_by_user, min_chances=MIN_LABEL_CHANCES):
    """Rank players who have fielded: most catches first, then efficiency, then chances.

    stats_by_user: {user_id: (caught, dropped)}. Players with fewer than
    min_chances catch chances (caught + dropped) are not ranked at all.
    Returns a list of (user_id, caught, dropped) best -> worst.
    """
    fielders = [
        (uid, c, d) for uid, (c, d) in stats_by_user.items()
        if c + d > 0 and c + d >= min_chances
    ]
    fielders.sort(key=lambda r: (-r[1], -_efficiency(r[1], r[2]), -(r[1] + r[2]), r[0]))
    return fielders


def _fielder_title(ranked, user_id):
    """Return (label_kind, rank, total) for a ranked player, or None if unranked.

    Ties share a rank. kind is one of: best, top, bottom, worst.
    - best:   nobody on the team is strictly ahead of them
    - worst:  nobody on the team is strictly behind them (team of 2+ fielders)
    - top:    upper half of the team's fielders
    - bottom: lower half of the team's fielders
    """
    entry = next((r for r in ranked if r[0] == user_id), None)
    if entry is None:
        return None
    total = len(ranked)

    def key(r):
        return (r[1], _efficiency(r[1], r[2]), r[1] + r[2])

    mine = key(entry)
    ahead = sum(1 for r in ranked if key(r) > mine)
    behind = sum(1 for r in ranked if key(r) < mine)
    rank = ahead + 1
    if ahead == 0:
        kind = "best"
    elif behind == 0:
        kind = "worst"
    elif ahead < behind:
        kind = "top"
    else:
        kind = "bottom"
    return kind, rank, total


_TITLE_TEXT = {
    "best": "BEST FIELDER OF",
    "top": "ONE OF THE BEST FIELDERS OF",
    "bottom": "ONE OF THE WORST FIELDERS OF",
    "worst": "WORST FIELDER OF",
}
_TITLE_COLOR = {
    "best": discord.Color.green(),
    "top": discord.Color.from_rgb(55, 150, 255),
    "bottom": discord.Color.orange(),
    "worst": discord.Color.red(),
}


class _FdDesignView(discord.ui.View):
    """Flip between the two fielding image designs (invoker only)."""

    def __init__(self, ctx, pngs):
        super().__init__(timeout=300)
        self.ctx, self.pngs, self.index, self.message = ctx, pngs, 0, None

    async def interaction_check(self, interaction):
        if interaction.user.id == self.ctx.author.id:
            return True
        await interaction.response.send_message("Only the person who ran the command can switch designs.", ephemeral=True)
        return False

    async def _show(self, interaction, index):
        self.index = index
        await interaction.response.edit_message(
            content=f"Design **{index + 1} / {len(self.pngs)}**",
            attachments=[discord.File(io.BytesIO(self.pngs[index]), filename="fielding.png")],
            view=self,
        )

    @discord.ui.button(label="Design 1", style=discord.ButtonStyle.secondary)
    async def first(self, interaction, button):
        await self._show(interaction, 0)

    @discord.ui.button(label="Design 2", style=discord.ButtonStyle.primary)
    async def second(self, interaction, button):
        await self._show(interaction, 1)

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except Exception:
                pass


class PagedEmbedView(discord.ui.View):
    """Previous / next buttons for a fixed list of embeds, usable only by the requester."""

    def __init__(self, ctx, embeds, *, catch_settings=None):
        super().__init__(timeout=120)
        self.owner_id = ctx.author.id
        self.embeds = embeds
        self.ctx, self.catch_settings = ctx, catch_settings
        self.index = 0
        self.message = None
        self._sync()

    def _sync(self):
        self.prev_button.disabled = self.index <= 0
        self.next_button.disabled = self.index >= len(self.embeds) - 1
        self.counter.label = f"{self.index + 1}/{len(self.embeds)}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the person who ran this command can turn the pages.",
                ephemeral=True,
            )
            return False
        if self.catch_settings is not None:
            current = comp_settings.get(self.ctx.bot.db, self.ctx.guild.id, self.catch_settings.competition)
            if current != self.catch_settings:
                message = (comp_settings.setup_message(self.ctx.bot, self.ctx.guild, interaction.user)
                           if not current.configured else "Competition settings changed. Open +fdstats again.")
                await interaction.response.send_message(message, ephemeral=True)
                return False
        return True

    @discord.ui.button(label="◀", style=discord.ButtonStyle.secondary)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = max(0, self.index - 1)
        self._sync()
        await interaction.response.edit_message(embed=self.embeds[self.index], view=self)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.primary, disabled=True)
    async def counter(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()

    @discord.ui.button(label="▶", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = min(len(self.embeds) - 1, self.index + 1)
        self._sync()
        await interaction.response.edit_message(embed=self.embeds[self.index], view=self)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class ResetConfirmView(discord.ui.View):
    """Confirm / cancel buttons usable only by the person who ran the reset."""

    def __init__(self, cog, ctx):
        super().__init__(timeout=30)
        self.cog = cog
        self.ctx = ctx
        self.owner_id = ctx.author.id
        self.message = None
        self.finished = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the person who ran this command can confirm or cancel it.",
                ephemeral=True,
            )
            return False
        return True

    def _disable(self):
        for child in self.children:
            child.disabled = True

    @discord.ui.button(label="Confirm reset", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.finished:
            await interaction.response.defer()
            return
        self.finished = True
        deleted = self.cog._reset_guild_stats(self.ctx.guild.id)
        self._disable()
        self.stop()
        await interaction.response.edit_message(
            content=f"✅ Fielding stats for this server were reset ({deleted} player record(s) removed).",
            view=self,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.finished:
            await interaction.response.defer()
            return
        self.finished = True
        self._disable()
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. No fielding stats were changed.", view=self
        )

    async def on_timeout(self):
        if self.finished:
            return
        self.finished = True
        self._disable()
        if self.message is not None:
            try:
                await self.message.edit(
                    content="Reset timed out. No fielding stats were changed.", view=self
                )
            except discord.HTTPException:
                pass


class SyncConfirmView(discord.ui.View):
    """Confirm / cancel for +syncfielding, usable only by the person who ran it."""

    def __init__(self, cog, ctx, match_id, rows):
        super().__init__(timeout=60)
        self.cog = cog
        self.ctx = ctx
        self.match_id = match_id
        self.rows = rows
        self.owner_id = ctx.author.id
        self.message = None
        self.finished = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the person who ran this command can confirm or cancel it.",
                ephemeral=True,
            )
            return False
        return True

    def _disable(self):
        for child in self.children:
            child.disabled = True

    @discord.ui.button(label="Add to totals", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.finished:
            await interaction.response.defer()
            return
        self.finished = True
        self._disable()
        self.stop()
        try:
            ok = self.cog._apply_match_sync(self.ctx.guild.id, self.match_id, self.rows)
        except comp_settings.SettingsError as exc:
            text = (comp_settings.setup_message(self.cog.bot, self.ctx.guild, interaction.user)
                    if isinstance(exc, comp_settings.NotConfigured) else str(exc))
            await interaction.response.edit_message(content=text, embed=None, view=self)
            return
        except Exception as exc:
            await interaction.response.edit_message(
                content=f"❌ Sync failed, nothing was changed (`{type(exc).__name__}`).",
                embed=None, view=self,
            )
            return
        competition_row = self.cog.bot.db.execute(
            "SELECT competition FROM stats_imports WHERE source_message_id=? AND guild_id=?",
            (int(self.match_id), int(self.ctx.guild.id)),
        ).fetchone()
        competition = str(competition_row[0]) if competition_row else "MAIN TOURNAMENT"
        from .competitions import label
        competition_name = label(self.cog.bot.db,self.ctx.guild.id,competition)
        text = (
            (f"✅ Recorded this match's fielding sync for **{competition_name}**. "
             "Competition totals remain separate from main fielding totals.")
            if ok and competition != "MAIN TOURNAMENT" else
            (f"✅ Added this match's catches to the main fielding totals ({len(self.rows)} player(s))."
             if ok else "This match was already added earlier. Nothing changed.")
        )
        await interaction.response.edit_message(content=text, embed=None, view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.finished:
            await interaction.response.defer()
            return
        self.finished = True
        self._disable()
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. No fielding stats were changed.", embed=None, view=self
        )

    async def on_timeout(self):
        if self.finished:
            return
        self.finished = True
        self._disable()
        if self.message is not None:
            try:
                await self.message.edit(
                    content="Timed out. No fielding stats were changed.", embed=None, view=self
                )
            except discord.HTTPException:
                pass


class CatchTracker(commands.Cog):
    """Tracks catch chances and outcomes in channels where tracking is started."""

    def __init__(self, bot):
        self.bot = bot
        self.pending = {}  # channel_id -> {fielder_id, batsman_id, message_id, created}
        self._init_db()
        self.enabled_channels = self._load_enabled_channels()

    # ------------------------------------------------------------------ database
    def _init_db(self):
        db = self.bot.db
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS fielding_stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                catches_caught INTEGER NOT NULL DEFAULT 0,
                catches_dropped INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )
        # When fielding stats were last reset. Matches imported before this moment are
        # hidden from the "recent 5 matches" list; the match data itself is untouched.
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS fielding_reset_marks (
                guild_id INTEGER PRIMARY KEY,
                reset_at REAL NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS fielding_tracking_channels (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id)
            )
            """
        )
        # Matches whose imported catches were added to fielding_stats by +syncfielding,
        # so the same match can never be added twice.
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS fielding_synced_matches (
                source_message_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                synced_at REAL NOT NULL
            )
            """
        )
        db.commit()

    def _load_enabled_channels(self):
        rows = self.bot.db.execute(
            "SELECT channel_id FROM fielding_tracking_channels"
        ).fetchall()
        return {int(row[0]) for row in rows}

    def _get_stats(self, guild_id, user_id):
        row = self.bot.db.execute(
            "SELECT catches_caught, catches_dropped FROM fielding_stats "
            "WHERE guild_id=? AND user_id=?",
            (int(guild_id), int(user_id)),
        ).fetchone()
        if not row:
            return 0, 0
        return int(row[0]), int(row[1])

    def _set_stats(self, guild_id, user_id, caught, dropped):
        self.bot.db.execute(
            """
            INSERT INTO fielding_stats (guild_id, user_id, catches_caught, catches_dropped)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                catches_caught=excluded.catches_caught,
                catches_dropped=excluded.catches_dropped
            """,
            (int(guild_id), int(user_id), int(caught), int(dropped)),
        )
        self.bot.db.commit()

    @staticmethod
    def _live_main_channel(db, guild_id, channel_id):
        # Other competitions use competition-tagged match imports.
        try:
            scope = db.execute(
                "SELECT competition FROM batter_catch_channel_competition WHERE guild_id=? AND channel_id=?",
                (int(guild_id), int(channel_id)),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            return True
        return not scope or scope[0] == "MAIN TOURNAMENT"

    def _increment(self, guild_id, user_id, result, channel_id=None):
        if channel_id is not None and not CatchTracker._live_main_channel(self.bot.db, guild_id, channel_id):
            return
        settings = comp_settings.get(self.bot.db, guild_id, "MAIN TOURNAMENT")
        if not settings.configured or not settings.fielding_enabled:
            return
        caught = 1 if result == "taken" else 0
        dropped = 1 if result == "dropped" else 0
        self.bot.db.execute(
            """
            INSERT INTO fielding_stats (guild_id, user_id, catches_caught, catches_dropped)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                catches_caught=catches_caught + excluded.catches_caught,
                catches_dropped=catches_dropped + excluded.catches_dropped
            """,
            (int(guild_id), int(user_id), caught, dropped),
        )
        self.bot.db.commit()

    def _reset_guild_stats(self, guild_id):
        cur = self.bot.db.execute(
            "DELETE FROM fielding_stats WHERE guild_id=?", (int(guild_id),)
        )
        # Remember the reset so old matches stop appearing in "recent 5 matches".
        # player_match_fielding itself is left alone (Deep Stats still uses it).
        self.bot.db.execute(
            "INSERT INTO fielding_reset_marks (guild_id, reset_at) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET reset_at=excluded.reset_at",
            (int(guild_id), time.time()),
        )
        self.bot.db.commit()
        return cur.rowcount

    def _match_fielding_rows(self, guild_id, match_id):
        """[(user_id, caught, dropped)] recorded for one imported match (from +as)."""
        rows = self.bot.db.execute(
            """
            SELECT f.user_id, f.catches_taken, f.catches_dropped
            FROM player_match_fielding f
            JOIN stats_imports i ON i.source_message_id = f.source_message_id
            WHERE i.guild_id = ? AND f.source_message_id = ?
              AND (f.catches_taken > 0 OR f.catches_dropped > 0)
            ORDER BY f.catches_taken DESC, f.user_id
            """,
            (int(guild_id), int(match_id)),
        ).fetchall()
        return [(int(r[0]), int(r[1]), int(r[2])) for r in rows]

    def _is_match_synced(self, match_id):
        row = self.bot.db.execute(
            "SELECT 1 FROM fielding_synced_matches WHERE source_message_id=?",
            (int(match_id),),
        ).fetchone()
        return row is not None

    def _apply_match_sync(self, guild_id, match_id, rows):
        """Add a match's catches to the totals. Returns False if it was already synced."""
        db = self.bot.db
        competition_row = db.execute(
            "SELECT competition FROM stats_imports WHERE source_message_id=? AND guild_id=?",
            (int(match_id), int(guild_id)),
        ).fetchone()
        if not competition_row:
            raise ValueError("Match is not an imported match in this server")
        competition = competition_row[0] or "MAIN TOURNAMENT"
        if not comp_settings.require(db, guild_id, competition).fielding_enabled:
            raise comp_settings.SettingsError("Catches are disabled for this competition.")
        try:
            with db:  # one transaction: the mark and the totals succeed or fail together
                db.execute(
                    "INSERT INTO fielding_synced_matches (source_message_id, guild_id, synced_at) "
                    "VALUES (?, ?, ?)",
                    (int(match_id), int(guild_id), time.time()),
                )
                if competition == "MAIN TOURNAMENT":
                    db.executemany(
                        """
                        INSERT INTO fielding_stats (guild_id, user_id, catches_caught, catches_dropped)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(guild_id, user_id) DO UPDATE SET
                            catches_caught=catches_caught + excluded.catches_caught,
                            catches_dropped=catches_dropped + excluded.catches_dropped
                        """,
                        [(int(guild_id), uid, c, d) for uid, c, d in rows],
                    )
        except Exception as exc:
            if "UNIQUE" in str(exc) or "PRIMARY KEY" in str(exc):
                return False
            raise
        return True

    # ------------------------------------------------------------------ parsing
    @staticmethod
    def _message_text(message):
        parts = [message.content or ""]
        for embed in message.embeds:
            parts.extend([embed.title or "", embed.description or ""])
            for field in embed.fields:
                parts.extend([field.name or "", field.value or ""])
        return "\n".join(parts)

    @staticmethod
    def _find_player(text, pattern, guild):
        match = re.search(pattern + r"\s*<@!?(\d+)>", text, re.IGNORECASE)
        if match:
            return int(match.group(1))
        # Fallback for embeds that contain plain @username text.
        match = re.search(pattern + r"\s*@?([A-Za-z0-9_.-]{2,32})", text, re.IGNORECASE)
        if match and guild:
            username = match.group(1).casefold()
            for member in guild.members:
                if member.name.casefold() == username or member.display_name.casefold() == username:
                    return member.id
        return None

    def _parse_opportunity(self, message):
        text = self._message_text(message)
        if "CHANCE OF WICKET!" not in text.upper():
            return None
        fielder_id = self._find_player(text, r"coming\s+toward\s+", message.guild)
        batsman_id = self._find_player(text, r"takes\s+this\s+catch,\s*", message.guild)
        if fielder_id is None:
            return None
        return fielder_id, batsman_id

    @staticmethod
    def _result_kind(message):
        text = CatchTracker._message_text(message).upper()
        if "BOZO DROPPED THE CATCH" in text:
            return "dropped"
        if "TOOK THE CATCH" in text:
            return "taken"
        return None

    # ------------------------------------------------------------------ embeds
    def _recent_matches(self, guild_id, user_id, limit=5):
        """Last matches this player fielded in, newest first, from imported match stats."""
        try:
            rows = self.bot.db.execute(
                """
                SELECT i.imported_at, f.opportunities, f.catches_taken, f.catches_dropped,
                       f.source_message_id
                FROM player_match_fielding f
                JOIN stats_imports i ON i.source_message_id = f.source_message_id
                WHERE i.guild_id = ? AND f.user_id = ? AND i.competition='MAIN TOURNAMENT'
                  AND i.imported_at > COALESCE(
                      (SELECT reset_at FROM fielding_reset_marks WHERE guild_id = ?), 0)
                ORDER BY i.imported_at DESC, f.source_message_id DESC
                LIMIT ?
                """,
                (int(guild_id), int(user_id), int(guild_id), int(limit)),
            ).fetchall()
        except Exception:
            return []
        return [
            (float(r[0]), int(r[1]), int(r[2]), int(r[3]), int(r[4])) for r in rows
        ]

    def _opponent_name(self, match_id, user_id, rosters, team_of):
        """Name of the team the player faced in this match, or None if unknown.

        The opponent is the other team with the most players in that match. Teams saved
        when the match was imported (match_teams) are used first; matches imported
        before that existed fall back to the current team rosters.
        """
        try:
            saved = self.bot.db.execute(
                "SELECT user_id, team_name FROM match_teams WHERE source_message_id = ?",
                (int(match_id),),
            ).fetchall()
        except Exception:
            saved = []
        if saved:
            names = {int(r[0]): str(r[1]) for r in saved}
            mine = names.get(int(user_id))
            if mine is not None:
                tally = {}
                for name in names.values():
                    if name != mine:
                        tally[name] = tally.get(name, 0) + 1
                if tally:
                    return max(tally, key=lambda n: (tally[n], n))

        my_team = team_of.get(user_id)
        if my_team is None:
            return None
        try:
            rows = self.bot.db.execute(
                "SELECT user_id FROM player_match_stats WHERE source_message_id = ?",
                (int(match_id),),
            ).fetchall()
        except Exception:
            return None
        counts = {}
        for (uid,) in rows:
            team_id = team_of.get(int(uid))
            if team_id is not None and team_id != my_team:
                counts[team_id] = counts.get(team_id, 0) + 1
        if not counts:
            return None
        opponent = max(counts, key=lambda t: (counts[t], -t))
        return rosters[opponent]["name"]

    def _drop_cost(self, guild_id, user_id):
        """(drops, runs cost) for this fielder from committed drops, or (0, 0).

        The cost of a drop is the batter's final score minus their score at the drop.
        If one fielder drops the same batter more than once in an innings, only the
        runs since the first of those drops are counted, so no run is charged twice.
        """
        try:
            row = self.bot.db.execute(
                """
                SELECT COALESCE(SUM(drops), 0), COALESCE(SUM(cost), 0) FROM (
                    SELECT COUNT(*) AS drops,
                           MAX(0, MAX(final_score) - MIN(score_at_drop)) AS cost
                    FROM fielder_drop_log
                    WHERE guild_id = ? AND fielder_id = ?
                      AND committed = 1 AND final_score IS NOT NULL
                    GROUP BY channel_id, session_key, batter_id
                )
                """,
                (int(guild_id), int(user_id)),
            ).fetchone()
        except Exception:
            return 0, 0
        return (int(row[0]), int(row[1])) if row else (0, 0)

    def _recent_field_value(self, guild_id, user_id):
        rows = self._recent_matches(guild_id, user_id)
        if not rows:
            return "No match records yet."
        # Reuse the roster logic from lb.py to map players to their teams.
        try:
            from .lb import _team_rosters
            rosters = _team_rosters(guild_id)
        except Exception:
            rosters = {}
        team_of = {
            uid: team_id for team_id, t in rosters.items() for uid in t["members"]
        }
        lines = []
        for i, (ts, opps, taken, dropped, match_id) in enumerate(rows, start=1):
            chances = max(opps, taken + dropped)
            opponent = self._opponent_name(match_id, user_id, rosters, team_of)
            if opponent:
                label = f"vs **{discord.utils.escape_markdown(opponent)}**"
            else:
                label = f"<t:{int(ts)}:d>"  # opponent unknown: fall back to the date
            lines.append(
                f"`{i}.` {label} → `{taken}` caught • `{dropped}` dropped • `{chances}` chances"
            )
        total_taken = sum(r[2] for r in rows)
        total_dropped = sum(r[3] for r in rows)
        lines.append(
            f"**Last {len(rows)}:** `{total_taken}` caught, `{total_dropped}` dropped "
            f"(`{_efficiency(total_taken, total_dropped):.2f}%`)"
        )
        return "\n".join(lines)

    def _build_stats_embed(self, guild, user_id, result=None, recent=False):
        caught, dropped = self._get_stats(guild.id, user_id)
        member = guild.get_member(user_id)
        display_name = discord.utils.escape_markdown(
            member.display_name if member else f"<@{user_id}>"
        )

        if result == "taken":
            embed_color = discord.Color.green()
        elif result == "dropped":
            embed_color = discord.Color.red()
        else:
            embed_color = discord.Color.from_rgb(55, 150, 255)

        embed = discord.Embed(
            title=f"🧤 FIELDING STATS FOR {display_name}",
            color=embed_color,
        )
        if member:
            embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="CATCHES CAUGHT", value=f"`{caught}`", inline=False)
        embed.add_field(name="CATCHES DROPPED", value=f"`{dropped}`", inline=False)
        embed.add_field(
            name="CATCH EFFICIENCY",
            value=f"`{_efficiency(caught, dropped):.2f}%`",
            inline=False,
        )
        if recent:
            drops, cost = self._drop_cost(guild.id, user_id)
            if drops:
                embed.add_field(
                    name="RUNS COST BY DROPS",
                    value=f"`{cost}` runs from `{drops}` tracked drop(s)",
                    inline=False,
                )
            embed.add_field(
                name="RECENT 5 MATCHES",
                value=self._recent_field_value(guild.id, user_id),
                inline=False,
            )
        embed.set_footer(text="Fielding tracker")
        return embed

    def _build_team_embed(self, guild, member_id):
        """Comparison of one player with their team's fielders."""
        # Reuse the roster logic from lb.py (same membership rules as +lb and +stats).
        try:
            from .lb import _team_rosters
            rosters = _team_rosters(guild.id)
        except Exception:
            rosters = {}

        member = guild.get_member(member_id)
        name = discord.utils.escape_markdown(
            member.display_name if member else f"<@{member_id}>"
        )
        team = next(
            (t for t in rosters.values() if member_id in t["members"]), None
        )
        embed = discord.Embed(
            title=f"🧤 TEAM FIELDING COMPARISON FOR {name}",
            color=discord.Color.from_rgb(55, 150, 255),
        )
        if member:
            embed.set_thumbnail(url=member.display_avatar.url)

        if team is None:
            embed.description = "This player is not on an approved team, so there is nothing to compare with."
            embed.set_footer(text="Fielding tracker")
            return embed

        team_name = discord.utils.escape_markdown(team["name"])
        stats = {uid: self._get_stats(guild.id, uid) for uid in team["members"]}
        ranked = _rank_fielders(stats)
        caught, dropped = stats.get(member_id, (0, 0))
        team_caught = sum(c for c, _ in stats.values())
        team_dropped = sum(d for _, d in stats.values())

        title = _fielder_title(ranked, member_id)
        if title is None:
            chances = caught + dropped
            if chances == 0:
                embed.description = (
                    f"**{name}** has no recorded fielding yet, so they are not ranked in **{team_name}**."
                )
            else:
                embed.description = (
                    f"**{name}** has `{chances}` catch chance(s) so far. At least "
                    f"`{MIN_LABEL_CHANCES}` are needed to be ranked in **{team_name}**."
                )
        else:
            kind, rank, total = title
            embed.title = f"🧤 {_TITLE_TEXT[kind]} {team_name}".upper()
            embed.color = _TITLE_COLOR[kind]
            embed.description = f"**{name}** ranks `#{rank}` of `{total}` fielder(s) in **{team_name}**."
            embed.add_field(name="CATCHES CAUGHT", value=f"`{caught}`", inline=True)
            embed.add_field(name="CATCHES DROPPED", value=f"`{dropped}`", inline=True)
            embed.add_field(
                name="CATCH EFFICIENCY",
                value=f"`{_efficiency(caught, dropped):.2f}%`",
                inline=True,
            )
            share = caught / team_caught * 100 if team_caught else 0.0
            embed.add_field(
                name="SHARE OF TEAM CATCHES", value=f"`{share:.2f}%`", inline=True
            )
            active = sum(1 for c, d in stats.values() if c + d > 0)
            avg_caught = team_caught / active if active else 0.0
            embed.add_field(
                name="TEAM AVERAGE (PER FIELDER)",
                value=f"`{avg_caught:.2f}` caught",
                inline=True,
            )
            embed.add_field(
                name="TEAM EFFICIENCY",
                value=f"`{_efficiency(team_caught, team_dropped):.2f}%`",
                inline=True,
            )
            lines = []
            for i, (uid, c, d) in enumerate(ranked[:5], start=1):
                m = guild.get_member(uid)
                nm = discord.utils.escape_markdown(
                    m.display_name if m else f"Unknown ({str(uid)[-4:]})"
                )
                marker = " ⬅️" if uid == member_id else ""
                lines.append(
                    f"`{i}.` **{nm}** → `{c}` caught • `{_efficiency(c, d):.1f}%`{marker}"
                )
            embed.add_field(name=f"TOP FIELDERS OF {team_name}".upper(), value="\n".join(lines), inline=False)
        embed.set_footer(
            text=f"Ranked by catches, then efficiency • needs {MIN_LABEL_CHANCES}+ catch chances to be ranked"
        )
        return embed

    def _build_overview_embed(self, guild):
        rows = self.bot.db.execute(
            "SELECT user_id, catches_caught, catches_dropped FROM fielding_stats WHERE guild_id=?",
            (guild.id,),
        ).fetchall()
        total_caught = sum(int(r[1]) for r in rows)
        total_dropped = sum(int(r[2]) for r in rows)
        embed = discord.Embed(
            title="🧤 SERVER FIELDING OVERVIEW",
            color=discord.Color.from_rgb(55, 150, 255),
        )
        embed.add_field(name="PLAYERS TRACKED", value=f"`{len(rows)}`", inline=False)
        embed.add_field(name="TOTAL CATCHES CAUGHT", value=f"`{total_caught}`", inline=False)
        embed.add_field(name="TOTAL CATCHES DROPPED", value=f"`{total_dropped}`", inline=False)
        embed.add_field(
            name="OVERALL CATCH EFFICIENCY",
            value=f"`{_efficiency(total_caught, total_dropped):.2f}%`",
            inline=False,
        )
        top = sorted(rows, key=lambda r: (-int(r[1]), int(r[0])))[:3]
        top = [r for r in top if int(r[1]) > 0]
        if top:
            lines = []
            for i, r in enumerate(top, start=1):
                m = guild.get_member(int(r[0]))
                nm = discord.utils.escape_markdown(m.display_name if m else f"Unknown ({str(r[0])[-4:]})")
                lines.append(f"`{i}.` **{nm}** → `{int(r[1])}` caught")
            embed.add_field(name="TOP FIELDERS", value="\n".join(lines), inline=False)
        embed.set_footer(text="Use +fieldingstats @user for one player • +lb for the leaderboard")
        return embed

    async def _send_stats_embed(self, channel, fielder_id, result=None):
        """Send a NEW snapshot embed; never edit a previous fielding embed."""
        embed = self._build_stats_embed(channel.guild, fielder_id, result)
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------------ permissions
    async def _tracking_permission(self, ctx, command_name):
        if is_bot_owner_id(self.bot, ctx.author.id):
            return True
        if _member_has_whitelist_role(self.bot, ctx.guild.id, ctx.author, command_name):
            return True
        await ctx.reply(
            f"❌ You need a role whitelisted for `+{command_name}` to use this command.",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return False

    # ------------------------------------------------------------------ tracking commands
    @commands.command(name="starttracking")
    @commands.guild_only()
    async def start_tracking(self, ctx):
        """Start Hand Cricket catch tracking in this channel."""
        if not await self._tracking_permission(ctx, "starttracking"):
            return
        if ctx.channel.id in self.enabled_channels:
            await ctx.reply("Catch tracking is already active in this channel.", mention_author=False)
            return
        self.bot.db.execute(
            "INSERT OR IGNORE INTO fielding_tracking_channels (guild_id, channel_id) VALUES (?, ?)",
            (ctx.guild.id, ctx.channel.id),
        )
        self.bot.db.commit()
        self.enabled_channels.add(ctx.channel.id)
        self.pending.pop(ctx.channel.id, None)
        await ctx.reply(
            "✅ Catch tracking started in this channel. It will watch Hand Cricket catch opportunities and results.",
            mention_author=False,
        )

    @commands.command(name="stoptracking")
    @commands.guild_only()
    async def stop_tracking(self, ctx):
        """Stop catch tracking in this channel."""
        if not await self._tracking_permission(ctx, "stoptracking"):
            return
        if ctx.channel.id not in self.enabled_channels:
            await ctx.reply("Catch tracking is not active in this channel.", mention_author=False)
            return
        self.bot.db.execute(
            "DELETE FROM fielding_tracking_channels WHERE guild_id=? AND channel_id=?",
            (ctx.guild.id, ctx.channel.id),
        )
        self.bot.db.commit()
        self.enabled_channels.discard(ctx.channel.id)
        self.pending.pop(ctx.channel.id, None)
        await ctx.reply(
            "🛑 Catch tracking stopped in this channel. Recorded fielding stats were kept.",
            mention_author=False,
        )

    @commands.command(name="fieldingtrackingstatus")
    @commands.guild_only()
    async def fielding_tracking_status(self, ctx):
        """Show channels in this server where catch tracking is enabled."""
        rows = self.bot.db.execute(
            "SELECT channel_id FROM fielding_tracking_channels WHERE guild_id=? ORDER BY channel_id",
            (ctx.guild.id,),
        ).fetchall()
        if not rows:
            await ctx.reply(
                "Catch tracking is not enabled in any channel of this server.",
                mention_author=False,
            )
            return
        lines = []
        for row in rows:
            channel_id = int(row[0])
            channel = ctx.guild.get_channel(channel_id)
            if channel is not None:
                lines.append(f"• {channel.mention}")
            else:
                lines.append(f"• Deleted or inaccessible channel (`{channel_id}`)")
        embed = discord.Embed(
            title="🧤 Catch tracking channels",
            description="\n".join(lines),
            color=discord.Color.from_rgb(55, 150, 255),
        )
        await ctx.reply(
            embed=embed,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # ------------------------------------------------------------------ stats commands
    async def _ask_number(self, ctx, question):
        """Ask for a non-negative whole number. Returns int, or None on cancel/timeout."""
        await ctx.send(question, allowed_mentions=discord.AllowedMentions.none())

        def check(m):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

        for _ in range(3):
            try:
                reply = await self.bot.wait_for(
                    "message", check=check, timeout=PROMPT_TIMEOUT_SECONDS
                )
            except Exception:  # asyncio.TimeoutError
                await ctx.send("⏱️ Timed out. No fielding stats were changed.")
                return None
            text = reply.content.strip()
            if text.lower() in ("cancel", "stop"):
                await ctx.send("Cancelled. No fielding stats were changed.")
                return None
            if text.isascii() and text.isdigit():
                value = int(text)
                if value <= MAX_MANUAL_TOTAL:
                    return value
                await ctx.send(
                    f"Please enter a number up to {MAX_MANUAL_TOTAL:,} (or `cancel`)."
                )
            else:
                await ctx.send(
                    "Please enter a whole number of 0 or more (or `cancel`)."
                )
        await ctx.send("Too many invalid answers. No fielding stats were changed.")
        return None

    @commands.command(name="changefieldingstats")
    @commands.guild_only()
    async def change_fielding_stats(self, ctx, member: discord.Member):
        """Set a player's exact total catches caught and dropped."""
        if not await self._tracking_permission(ctx, "changefieldingstats"):
            return
        name = discord.utils.escape_markdown(member.display_name)
        caught = await self._ask_number(
            ctx, f"How many total **catches caught** does **{name}** have? (type `cancel` to stop)"
        )
        if caught is None:
            return
        dropped = await self._ask_number(
            ctx, f"How many total **catches dropped** does **{name}** have? (type `cancel` to stop)"
        )
        if dropped is None:
            return
        self._set_stats(ctx.guild.id, member.id, caught, dropped)
        embed = self._build_stats_embed(ctx.guild, member.id)
        await ctx.send(
            f"✅ Updated fielding stats for **{name}**.",
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="fieldingstats", aliases=["fdstats"])
    @commands.guild_only()
    async def fielding_stats(self, ctx, member: discord.Member = None):
        """Paged fielding stats.

        +fieldingstats          -> server overview, your stats, your team comparison
        +fieldingstats <user>   -> their stats, their team comparison
        """
        settings = comp_settings.get(self.bot.db, ctx.guild.id, "MAIN TOURNAMENT")
        if not settings.configured:
            return await ctx.reply(comp_settings.setup_message(self.bot, ctx.guild, ctx.author), mention_author=False)
        if not settings.fielding_enabled:
            return await ctx.reply("Catches are disabled for this competition.", mention_author=False)
        if member is not None:
            pages = [
                self._build_stats_embed(ctx.guild, member.id, recent=True),
                self._build_team_embed(ctx.guild, member.id),
            ]
        else:
            pages = [
                self._build_overview_embed(ctx.guild),
                self._build_stats_embed(ctx.guild, ctx.author.id, recent=True),
                self._build_team_embed(ctx.guild, ctx.author.id),
            ]

        view = PagedEmbedView(ctx, pages, catch_settings=settings)
        view.message = await ctx.reply(
            embed=pages[0],
            view=view,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="testfdstats")
    async def test_fdstats(self, ctx, *, who: str = None):
        """Image preview of +fdstats (bot owner or a whitelisted role). Usage: +testfdstats [@user / id / name]"""
        from .utility import owner_or_whitelisted
        if not (is_bot_owner_id(self.bot, ctx.author.id) or await self.bot.is_owner(ctx.author)
                or (ctx.guild is not None and await owner_or_whitelisted(ctx, "testfdstats"))):
            await ctx.send("❌ Only the bot owner or a role whitelisted for `+testfdstats` can use this command.")
            return
        needle = (who or "").strip().strip("<@!>").casefold()
        guilds = [ctx.guild] if ctx.guild is not None else list(self.bot.guilds)
        found = None
        for guild in guilds:
            if ctx.message.mentions and ctx.guild is not None:
                member = guild.get_member(ctx.message.mentions[0].id)
            elif not needle:
                member = guild.get_member(ctx.author.id)
            elif needle.isdigit():
                member = guild.get_member(int(needle))
            else:
                member = next((m for m in guild.members
                               if needle in (m.name.casefold(), m.display_name.casefold())), None)
            if member is None:
                continue
            chances = sum(self._get_stats(guild.id, member.id))
            if found is None or chances > found[2]:
                found = (guild, member, chances)
        if found is None:
            await ctx.send("I couldn't find that user.")
            return
        guild = found[0]
        settings = comp_settings.get(self.bot.db, guild.id, "MAIN TOURNAMENT")
        if not settings.configured:
            return await ctx.send(comp_settings.setup_message(self.bot, guild, ctx.author))
        if not settings.fielding_enabled:
            return await ctx.send("Catches are disabled for this competition.")
        loading = await ctx.send("⏳ Building the fielding image...")
        try:
            data = await self._fielding_image_data(*found[:2])
            from .fielding_image import render_fielding_image_v3, render_fielding_image_v2
            pngs = [await asyncio.to_thread(render_fielding_image_v3, data),
                    await asyncio.to_thread(render_fielding_image_v2, data)]
            view = _FdDesignView(ctx, pngs)
            await loading.delete()
            view.message = await ctx.send(
                f"{found[1].display_name} • {found[0].name} • **Design 1 / 2**",
                file=discord.File(io.BytesIO(pngs[0]), filename="fielding.png"), view=view,
            )
        except Exception as exc:
            print(f"[testfdstats] failed: {type(exc).__name__}: {exc}", flush=True)
            await ctx.send("I couldn't generate the fielding image. Check the bot logs.")

    async def _fielding_image_data(self, guild, member):
        try:
            avatar = await asyncio.wait_for(
                member.display_avatar.replace(size=256, static_format="png").read(), timeout=12)
        except Exception:
            avatar = None
        caught, dropped = self._get_stats(guild.id, member.id)
        try:
            from .lb import _team_rosters
            rosters = _team_rosters(guild.id)
        except Exception:
            rosters = {}
        team = next((t for t in rosters.values() if member.id in t["members"]), None)
        pool = team["members"] if team else [
            int(r[0]) for r in self.bot.db.execute(
                "SELECT user_id FROM fielding_stats WHERE guild_id=?", (guild.id,)).fetchall()]
        stats = {uid: self._get_stats(guild.id, uid) for uid in pool}
        ranked = _rank_fielders(stats)
        title = _fielder_title(ranked, member.id)
        team_c = sum(c for c, _ in stats.values())
        team_d = sum(d for _, d in stats.values())
        color = None
        if team:
            for role in member.roles:
                if role.color.value and team["name"].casefold() in role.name.casefold():
                    color = role.color.to_rgb()
                    break
        recent = []
        for ts, opps, taken, drp, match_id in reversed(self._recent_matches(guild.id, member.id)):
            recent.append({"taken": taken, "dropped": drp, "label": time.strftime("%d %b", time.gmtime(ts))})
        top = []
        for uid, c, d in ranked[:5]:
            m = guild.get_member(uid)
            top.append({"name": m.name if m else f"Unknown ({str(uid)[-4:]})",
                        "caught": c, "eff": _efficiency(c, d), "me": uid == member.id})
        return {
            "name": member.name, "avatar_bytes": avatar,
            "team_name": team["name"] if team else None, "team_color": color,
            "caught": caught, "dropped": dropped, "chances": caught + dropped,
            "eff": _efficiency(caught, dropped), "fantasy": caught*5 - dropped*10,
            "drop_runs": None,   # run-cost tracking was retired with the live Match Status tracker
            "rank": (title[1], title[2]) if title else None,
            "title": _TITLE_TEXT[title[0]].title() + " " + team["name"] if title and team else None,
            "min_chances": MIN_LABEL_CHANCES,
            "team_avg": (team_c / max(1, sum(1 for c, d in stats.values() if c + d > 0))) if team else None,
            "share": caught / team_c * 100 if team and team_c else None,
            "team_eff": _efficiency(team_c, team_d) if team else None,
            "recent": recent, "top": top,
        }

    @commands.command(name="syncfielding")
    @commands.guild_only()
    async def sync_fielding(self, ctx, match_id: int = None):
        """Add one imported match's catches to the fielding totals.

        Use for a match played while tracking was off. Reply to the raw-stats
        message you imported with +as (or give its message ID):
            +syncfielding            (as a reply to the raw-stats message)
            +syncfielding <id>
        Each match can only be added once.
        """
        if not await self._tracking_permission(ctx, "syncfielding"):
            return
        ref = ctx.message.reference
        if match_id is None:
            if ref is None or ref.message_id is None:
                await ctx.reply(
                    "Reply to the raw-stats message of the match with `+syncfielding`, "
                    "or use `+syncfielding <message id>`.",
                    mention_author=False,
                )
                return
            match_id = ref.message_id

        scope = self.bot.db.execute("SELECT competition FROM stats_imports WHERE source_message_id=? AND guild_id=?",
                                    (match_id, ctx.guild.id)).fetchone()
        if scope:
            settings = comp_settings.get(self.bot.db, ctx.guild.id, scope[0] or "MAIN TOURNAMENT")
            if not settings.configured:
                return await ctx.reply(comp_settings.setup_message(self.bot, ctx.guild, ctx.author), mention_author=False)
            if not settings.fielding_enabled:
                return await ctx.reply("Catches are disabled for this competition.", mention_author=False)

        if self._is_match_synced(match_id):
            await ctx.reply(
                "That match was already added to the fielding totals.", mention_author=False
            )
            return
        rows = self._match_fielding_rows(ctx.guild.id, match_id)
        if not rows:
            await ctx.reply(
                "I found no catch records for that match. Make sure it was imported with "
                "`+as` **with catch sync turned on**, and that this is the raw-stats message.",
                mention_author=False,
            )
            return

        lines = []
        for uid, c, d in rows[:25]:
            m = ctx.guild.get_member(uid)
            nm = discord.utils.escape_markdown(m.display_name if m else f"Unknown ({str(uid)[-4:]})")
            lines.append(f"**{nm}** → `+{c}` caught • `+{d}` dropped")
        if len(rows) > 25:
            lines.append(f"…and {len(rows) - 25} more player(s)")
        embed = discord.Embed(
            title="🧤 Add this match to fielding totals?",
            description="\n".join(lines),
            color=discord.Color.from_rgb(55, 150, 255),
        )
        embed.set_footer(
            text="Only do this if tracking was OFF during the match, or it will be counted twice."
        )
        view = SyncConfirmView(self, ctx, match_id, rows)
        view.message = await ctx.reply(
            embed=embed, view=view, mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    def _audit_fielding(self, guild_id):
        """Players whose saved totals differ from the sum of their imported matches.

        Returns (differences, matches_counted). differences is a list of
        (user_id, stored_c, stored_d, match_c, match_d), biggest gap first.
        Matches imported before the last fielding reset are ignored, because the
        reset wiped the totals they would have contributed to.
        """
        db = self.bot.db
        stored = {
            int(r[0]): (int(r[1]), int(r[2]))
            for r in db.execute(
                "SELECT user_id, catches_caught, catches_dropped FROM fielding_stats WHERE guild_id=?",
                (int(guild_id),),
            ).fetchall()
        }
        from_matches, matches = {}, 0
        try:
            for r in db.execute(
                """
                SELECT f.user_id, SUM(f.catches_taken), SUM(f.catches_dropped)
                FROM player_match_fielding f
                JOIN stats_imports i ON i.source_message_id = f.source_message_id
                WHERE i.guild_id = ? AND i.competition='MAIN TOURNAMENT'
                  AND i.imported_at > COALESCE(
                      (SELECT reset_at FROM fielding_reset_marks WHERE guild_id = ?), 0)
                GROUP BY f.user_id
                """,
                (int(guild_id), int(guild_id)),
            ).fetchall():
                from_matches[int(r[0])] = (int(r[1] or 0), int(r[2] or 0))
            matches = int(db.execute(
                """
                SELECT COUNT(DISTINCT f.source_message_id)
                FROM player_match_fielding f
                JOIN stats_imports i ON i.source_message_id = f.source_message_id
                WHERE i.guild_id = ?
                  AND i.imported_at > COALESCE(
                      (SELECT reset_at FROM fielding_reset_marks WHERE guild_id = ?), 0)
                """,
                (int(guild_id), int(guild_id)),
            ).fetchone()[0])
        except Exception:
            pass
        diffs = []
        for uid in set(stored) | set(from_matches):
            sc, sd = stored.get(uid, (0, 0))
            mc, md = from_matches.get(uid, (0, 0))
            if (sc, sd) != (mc, md):
                diffs.append((uid, sc, sd, mc, md))
        diffs.sort(key=lambda r: (-(abs(r[1] - r[3]) + abs(r[2] - r[4])), r[0]))
        return diffs, matches

    @commands.command(name="auditfielding", aliases=["fdaudit"])
    @commands.guild_only()
    async def audit_fielding(self, ctx):
        """Compare every player's saved fielding totals with their imported matches."""
        if not await self._tracking_permission(ctx, "auditfielding"):
            return
        try:
            diffs, matches = self._audit_fielding(ctx.guild.id)
        except Exception as exc:
            await ctx.reply(f"❌ Audit failed (`{type(exc).__name__}`).", mention_author=False)
            return
        if not diffs:
            await ctx.reply(
                f"✅ Every player's fielding totals match their imported matches "
                f"({matches} match(es) checked).",
                mention_author=False,
            )
            return

        per_page = 10
        chunks = [diffs[i:i + per_page] for i in range(0, len(diffs), per_page)]
        pages = []
        for n, chunk in enumerate(chunks, start=1):
            lines = []
            for uid, sc, sd, mc, md in chunk:
                m = ctx.guild.get_member(uid)
                nm = discord.utils.escape_markdown(m.display_name if m else f"Unknown ({str(uid)[-4:]})")
                lines.append(
                    f"**{nm}**\n"
                    f"Saved totals: `{sc}` caught • `{sd}` dropped\n"
                    f"From matches: `{mc}` caught • `{md}` dropped\n"
                    f"Difference (saved − matches): `{sc - mc:+}` caught • `{sd - md:+}` dropped"
                )
            embed = discord.Embed(
                title=f"🧤 FIELDING AUDIT — {len(diffs)} player(s) differ",
                description="\n\n".join(lines),
                color=discord.Color.orange(),
            )
            embed.set_footer(
                text=f"Checked {matches} imported match(es) • Page {n}/{len(chunks)} • "
                     "Matches imported without catch sync, manual edits and "
                     "tracking gaps all show up here"
            )
            pages.append(embed)

        view = PagedEmbedView(ctx, pages)
        view.message = await ctx.reply(
            embed=pages[0], view=view, mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="resetfieldingstats")
    @commands.guild_only()
    async def reset_fielding_stats(self, ctx):
        """Reset ALL fielding stats for this server (asks for confirmation)."""
        if not await self._tracking_permission(ctx, "resetfieldingstats"):
            return
        view = ResetConfirmView(self, ctx)
        view.message = await ctx.reply(
            "⚠️ This will permanently reset **all fielding stats** for this server. "
            "Batting, bowling and other data are not affected. Continue?",
            view=view,
            mention_author=False,
        )

    # ------------------------------------------------------------------ listener
    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.id != HANDCRICKET_BOT_ID:
            return
        if not message.guild:
            return
        channel_id = message.channel.id
        if channel_id not in self.enabled_channels:
            return

        settings = comp_settings.get(self.bot.db, message.guild.id, "MAIN TOURNAMENT")
        if (not settings.configured or not settings.fielding_enabled
                or not self._live_main_channel(self.bot.db, message.guild.id, channel_id)):
            self.pending.pop(channel_id, None)
            return

        opportunity = self._parse_opportunity(message)
        if opportunity:
            fielder_id, batsman_id = opportunity
            # A new opportunity always replaces any older pending one.
            self.pending[channel_id] = {
                "fielder_id": fielder_id,
                "batsman_id": batsman_id,
                "message_id": message.id,
                "created": time.monotonic(),
            }
            # Post the fielder's current stats as a new blue embed for this chance.
            await self._send_stats_embed(message.channel, fielder_id)
            return

        result = self._result_kind(message)
        if result is None:
            return

        # Take the pending event out BEFORE doing anything else so one chance
        # can never be counted twice, even if two result messages arrive.
        pending = self.pending.pop(channel_id, None)
        if not pending:
            return
        if time.monotonic() - pending["created"] > PENDING_TTL_SECONDS:
            return

        self._increment(message.guild.id, pending["fielder_id"], result)

        # Post a separate embed showing updated stats and result colour.
        await self._send_stats_embed(message.channel, pending["fielder_id"], result=result)


async def setup(bot):
    await bot.add_cog(CatchTracker(bot))
