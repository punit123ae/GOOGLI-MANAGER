"""
GOOGLI MANAGER - Reserve Match System
------------------------------------
Place this file at: cogs/reserves.py

Requirements:
    pip install -U discord.py

Your bot must use a prefix command setup (for example, "+") and load this cog.
The cog uses its own SQLite database (reserve_matches.db) so it does not alter
your existing team database or schema.

Commands:
    +reservelimit <number>               Set global default (alias: +setreserves)
    +reservelimit <stage> <limit>       Set stage override
    +reservelimit <stage> default       Remove stage override
    +reservematch               Bot owner only; prompts for both team names
    +reservelist                Everyone; 10 reservations per page
    +deletereserve <number>     Bot owner only; owner-only confirmation buttons
    +deleteallreserves          Bot owner only; deletes all reservations and resets numbering
    +creatematchups             Bot owner only; generates/posts schedule
    +reservestatus <team name>  Everyone
    +resetmatchups              Bot owner only; confirmation required
    +reserveaudit               Bot owner only

Rules:
- The configured limit is the maximum total number of reservations involving a team.
- A team can initiate floor(limit / 2) reservations in total across the server.
- Both teams must be below the total involvement limit for a new reservation.
- A team cannot play more than once on a generated day.
- The scheduler tries to find a schedule within the configured limit of days.
- Reservation IDs are AUTOINCREMENT IDs and are not reused after deletion.
"""

import asyncio
import itertools
import sqlite3
from pathlib import Path
from typing import Optional

import discord
from discord.ext import commands

from .utility import owner_or_whitelisted

from .reserve_storage import reserve_db_path, legacy_reserve_path
# Match the path used by cogs/teams.py, which opens team_registration.db
# relative to the bot working directory. Fail closed if this DB is unavailable.
TEAM_DB_PATH = Path("team_registration.db").resolve()
PAGE_SIZE = 10
PROMPT_TIMEOUT = 120
VIEW_TIMEOUT = 120


def _connect(guild_id):
    conn = sqlite3.connect(reserve_db_path(guild_id))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _normalize_team_name(name: str) -> str:
    return " ".join(name.casefold().split())

def _stage_exists(guild_id: int, stage_name: str) -> bool:
    groups_db = Path(__file__).resolve().parent.parent / "groups_schedule.db"
    if not groups_db.is_file():
        return False
    conn = sqlite3.connect(groups_db, timeout=5)
    try:
        if stage_name.strip().casefold() == "stage 1":
            conn.execute(
                "INSERT OR IGNORE INTO tournament_stages (guild_id, stage_key, stage_name, created_at) "
                "VALUES (?, 'stage 1', 'Stage 1', CURRENT_TIMESTAMP)",
                (guild_id,),
            )
            conn.commit()
        row = conn.execute(
            "SELECT 1 FROM tournament_stages WHERE guild_id=? AND LOWER(stage_name)=LOWER(?)",
            (guild_id, stage_name.strip()),
        ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _resolve_approved_team(guild_id: int, query: str):
    """Return (canonical_name, status, suggestions) from approved teams only.

    status is one of: "ok", "missing", "multiple", "database_missing", "database_error".
    This reads the same registered_teams table as the existing team-registration cog.
    """
    if not TEAM_DB_PATH.is_file():
        return None, "database_missing", []

    key = _normalize_team_name(query)
    if not key:
        return None, "missing", []

    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{TEAM_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5
        )
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT name, name_key FROM registered_teams "
            "WHERE guild_id = ? AND status = 'approved' "
            "ORDER BY name COLLATE NOCASE",
            (guild_id,),
        ).fetchall()
    except (sqlite3.Error, OSError):
        return None, "database_error", []
    finally:
        if conn is not None:
            conn.close()

    # Prefer exact official name/name_key matches.
    exact = [
        row["name"] for row in rows
        if _normalize_team_name(row["name_key"] or row["name"]) == key
        or _normalize_team_name(row["name"]) == key
    ]
    if len(exact) == 1:
        return exact[0], "ok", []
    if len(exact) > 1:
        return None, "multiple", exact

    # Allow a unique prefix first, then a unique substring; never guess if ambiguous.
    matches = [
        row["name"] for row in rows
        if _normalize_team_name(row["name"]).startswith(key)
    ]
    if len(matches) == 1:
        return matches[0], "ok", []
    if len(matches) > 1:
        return None, "multiple", matches[:10]

    partial_matches = [
        row["name"] for row in rows
        if key in _normalize_team_name(row["name"])
    ]
    if len(partial_matches) == 1:
        return partial_matches[0], "ok", []
    if len(partial_matches) > 1:
        return None, "multiple", partial_matches[:10]
    return None, "missing", []


def _approved_team_error(team_input: str, status: str, suggestions):
    if status == "database_missing":
        return (
            "The team-registration database `team_registration.db` was not found. "
            "I cannot verify approved teams, so no reservation was created."
        )
    if status == "database_error":
        return (
            "I couldn't read the team-registration database. No reservation was created. "
            "Check that the existing team-registration cog and database are available."
        )
    if status == "multiple":
        return (
            f"`{team_input}` matches multiple approved teams: "
            + ", ".join(f"**{name}**" for name in suggestions)
            + ". Please enter the full team name."
        )
    return (
        f"**{team_input}** is not an approved team in this server. "
        "Only teams approved through the existing team-registration system can reserve matches."
    )


def _init_db(guild_id):
    with _connect(guild_id) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reserve_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                total_limit INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("""
            INSERT OR IGNORE INTO reserve_settings (id, total_limit)
            VALUES (1, 0)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reserve_stage_limits (
                stage_name TEXT PRIMARY KEY COLLATE NOCASE,
                total_limit INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reserving_team TEXT NOT NULL COLLATE NOCASE,
                opposing_team TEXT NOT NULL COLLATE NOCASE,
                stage_name TEXT NOT NULL DEFAULT 'Stage 1',
                created_by_id INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS generated_schedule (
                reservation_id INTEGER PRIMARY KEY,
                day_number INTEGER NOT NULL,
                FOREIGN KEY (reservation_id) REFERENCES reservations(id)
                    ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schedule_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                is_generated INTEGER NOT NULL DEFAULT 0,
                channel_id INTEGER,
                message_ids TEXT
            )
        """)
        conn.execute("""
            INSERT OR IGNORE INTO schedule_state
                (id, is_generated, channel_id, message_ids)
            VALUES (1, 0, NULL, NULL)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reserve_stage_schedule_state (
                stage_name TEXT PRIMARY KEY COLLATE NOCASE,
                is_generated INTEGER NOT NULL DEFAULT 0,
                channel_id INTEGER,
                message_ids TEXT
            )
        """)
        conn.execute("INSERT OR IGNORE INTO reserve_stage_schedule_state (stage_name) VALUES ('Stage 1')")
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(reservations)").fetchall()}
        if "stage_name" not in columns:
            conn.execute("ALTER TABLE reservations ADD COLUMN stage_name TEXT NOT NULL DEFAULT 'Stage 1'")


def _limit(guild_id, stage_name=None):
    with _connect(guild_id) as conn:
        if stage_name:
            try:
                row = conn.execute(
                    "SELECT total_limit FROM reserve_stage_limits WHERE stage_name=? COLLATE NOCASE",
                    (stage_name,),
                ).fetchone()
                if row:
                    return int(row["total_limit"])
            except sqlite3.OperationalError:
                pass
        row = conn.execute(
            "SELECT total_limit FROM reserve_settings WHERE id = 1"
        ).fetchone()
        return int(row["total_limit"]) if row else 0


def _team_counts(guild_id, team_name: str, stage_name: str = None):
    with _connect(guild_id) as conn:
        if stage_name:
            total = conn.execute("""
                SELECT COUNT(*) AS n FROM reservations
                WHERE stage_name=? COLLATE NOCASE
                  AND (reserving_team=? COLLATE NOCASE OR opposing_team=? COLLATE NOCASE)
            """, (stage_name, team_name, team_name)).fetchone()["n"]
            initiated = conn.execute("""
                SELECT COUNT(*) AS n FROM reservations
                WHERE stage_name=? COLLATE NOCASE AND reserving_team=? COLLATE NOCASE
            """, (stage_name, team_name)).fetchone()["n"]
        else:
            total = conn.execute("""
                SELECT COUNT(*) AS n FROM reservations
                WHERE reserving_team = ? COLLATE NOCASE
                   OR opposing_team = ? COLLATE NOCASE
            """, (team_name, team_name)).fetchone()["n"]
            initiated = conn.execute("""
                SELECT COUNT(*) AS n FROM reservations
                WHERE reserving_team = ? COLLATE NOCASE
            """, (team_name,)).fetchone()["n"]
    return int(total), int(initiated)


def _all_reservations(guild_id, stage_name=None):
    with _connect(guild_id) as conn:
        if stage_name is None:
            return conn.execute("""
                SELECT id, reserving_team, opposing_team, stage_name, created_by_id, created_at
                FROM reservations ORDER BY id
            """).fetchall()
        return conn.execute("""
            SELECT id, reserving_team, opposing_team, stage_name, created_by_id, created_at
            FROM reservations WHERE LOWER(stage_name)=LOWER(?) ORDER BY id
        """, (stage_name,)).fetchall()


def _schedule_exists(guild_id, stage_name=None):
    with _connect(guild_id) as conn:
        if stage_name is None:
            row = conn.execute("SELECT is_generated FROM schedule_state WHERE id=1").fetchone()
        else:
            row = conn.execute("SELECT is_generated FROM reserve_stage_schedule_state WHERE stage_name=? COLLATE NOCASE",
                               (stage_name,)).fetchone()
        return bool(row and row["is_generated"])


def _clear_schedule_state(guild_id, stage_name=None):
    with _connect(guild_id) as conn:
        if stage_name is None:
            conn.execute("DELETE FROM generated_schedule")
            conn.execute("UPDATE schedule_state SET is_generated=0, channel_id=NULL, message_ids=NULL WHERE id=1")
        else:
            ids = [row["id"] for row in conn.execute(
                "SELECT id FROM reservations WHERE stage_name=? COLLATE NOCASE", (stage_name,)
            ).fetchall()]
            if ids:
                conn.executemany("DELETE FROM generated_schedule WHERE reservation_id=?", [(item,) for item in ids])
            conn.execute("UPDATE reserve_stage_schedule_state SET is_generated=0, channel_id=NULL, message_ids=NULL WHERE stage_name=? COLLATE NOCASE",
                         (stage_name,))

def _reserve_match_details(guild_id: int, guild, stage_name=None):
    """Resolve reserving team as host, its home stadium, and both team roles."""
    groups_db = Path(__file__).resolve().parent.parent / "groups_schedule.db"
    stadiums = {}
    if groups_db.is_file():
        conn = sqlite3.connect(f"file:{groups_db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute("SELECT team_name, channel_id FROM team_home_stadiums WHERE guild_id = ?", (guild_id,)).fetchall()
            stadiums = {_normalize_team_name(name): int(channel_id) for name, channel_id in rows}
        except sqlite3.Error:
            stadiums = {}
        finally:
            conn.close()
    roles = {}
    if TEAM_DB_PATH.is_file():
        conn = sqlite3.connect(f"file:{TEAM_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute("SELECT t.name, s.role_id FROM registered_teams t JOIN team_role_settings s ON s.team_id = t.id WHERE t.guild_id = ? AND LOWER(t.status) = 'approved'", (guild_id,)).fetchall()
            roles = {_normalize_team_name(name): int(role_id) for name, role_id in rows}
        except sqlite3.Error:
            roles = {}
        finally:
            conn.close()
    details, missing = {}, []
    for row in _all_reservations(guild_id, stage_name):
        host, opponent = row["reserving_team"].strip(), row["opposing_team"].strip()
        channel_id = stadiums.get(_normalize_team_name(host))
        host_role_id = roles.get(_normalize_team_name(host))
        opponent_role_id = roles.get(_normalize_team_name(opponent))
        channel = guild.get_channel(channel_id) if channel_id else None
        host_role = guild.get_role(host_role_id) if host_role_id else None
        opponent_role = guild.get_role(opponent_role_id) if opponent_role_id else None
        if not isinstance(channel, discord.TextChannel): missing.append(f"{host} (home stadium)")
        if host_role is None: missing.append(f"{host} (Discord role)")
        if opponent_role is None: missing.append(f"{opponent} (Discord role)")
        details[int(row["id"])] = (channel, host_role, opponent_role)
    return details, sorted(set(missing))

def _schedule_days(guild_id, max_days: int, stage_name=None):
    """
    Backtracking edge-colouring scheduler. Each reservation is an edge between
    two teams; edges assigned to the same day cannot share a team. It searches
    from the theoretical minimum number of days (maximum team degree) upwards,
    stopping at max_days. This avoids wasting days when matches can be grouped.
    """
    rows = _all_reservations(guild_id, stage_name)
    if not rows:
        return []

    edges = []
    degree = {}
    for row in rows:
        a = row["reserving_team"].strip()
        b = row["opposing_team"].strip()
        if a.casefold() == b.casefold():
            raise ValueError(f"Reserve ID {row['id']} has the same team on both sides.")
        edges.append({
            "id": int(row["id"]),
            "a": a,
            "b": b,
            "ak": a.casefold(),
            "bk": b.casefold(),
        })
        degree[a.casefold()] = degree.get(a.casefold(), 0) + 1
        degree[b.casefold()] = degree.get(b.casefold(), 0) + 1

    lower_bound = max(degree.values(), default=1)
    if lower_bound > max_days:
        raise ValueError(
            f"At least {lower_bound} days are required because one team has "
            f"{lower_bound} reserved matches, but the configured limit is {max_days}."
        )

    # Place the most constrained edges first: high-degree teams first.
    edges.sort(
        key=lambda e: (
            -(degree[e["ak"]] + degree[e["bk"]]),
            -max(degree[e["ak"]], degree[e["bk"]]),
            e["id"],
        )
    )

    for day_count in range(max(1, lower_bound), max_days + 1):
        day_teams = [set() for _ in range(day_count)]
        assigned = [-1] * len(edges)
        nodes = 0
        node_cap = 250_000

        # For identical conflicts, prefer the currently least-populated day.
        day_load = [0] * day_count

        def search(index):
            nonlocal nodes
            nodes += 1
            if nodes > node_cap:
                return False
            if index == len(edges):
                return True

            edge = edges[index]
            candidates = sorted(range(day_count), key=lambda d: (day_load[d], d))
            seen_day_states = set()
            for day in candidates:
                if edge["ak"] in day_teams[day] or edge["bk"] in day_teams[day]:
                    continue
                # Symmetry pruning: don't try equivalent empty day slots.
                state = tuple(sorted(day_teams[day]))
                if not state and state in seen_day_states:
                    continue
                if not state:
                    seen_day_states.add(state)

                day_teams[day].add(edge["ak"])
                day_teams[day].add(edge["bk"])
                day_load[day] += 1
                assigned[index] = day

                if search(index + 1):
                    return True

                assigned[index] = -1
                day_load[day] -= 1
                day_teams[day].remove(edge["ak"])
                day_teams[day].remove(edge["bk"])

            return False

        if search(0):
            result = {}
            for edge, day in zip(edges, assigned):
                result.setdefault(day + 1, []).append(edge)
            return [
                (day, sorted(matches, key=lambda e: e["id"]))
                for day, matches in sorted(result.items())
            ]

    raise ValueError(
        f"Could not fit every reservation into {max_days} days without a team "
        "playing twice in one day. Try increasing the limit or reviewing the reservations."
    )


class OwnerConfirmView(discord.ui.View):
    def __init__(self, owner_id: int, timeout: float = VIEW_TIMEOUT):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self.choice: Optional[bool] = None
        self.message: Optional[discord.Message] = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the user who ran this command can use these buttons.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.choice = True
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.choice = False
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(view=self)
        self.stop()

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass


class ReserveListView(discord.ui.View):
    def __init__(self, rows, owner_id: Optional[int] = None):
        super().__init__(timeout=180)
        self.rows = list(rows)
        self.page = 0
        self.pages = max(1, (len(self.rows) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Anyone may browse this public list.
        return True

    def make_embed(self):
        # Kept as a plain-text message to make the list short and easy to scan.
        start = self.page * PAGE_SIZE
        lines = [f"**Reserved Matches ({len(self.rows)})**"]
        for index, row in enumerate(self.rows[start:start + PAGE_SIZE], start=start + 1):
            lines.append(
                f"**{index}.** {row['reserving_team']} vs {row['opposing_team']} · *{row['stage_name']}*"
            )
        lines.append(f"Page {self.page + 1}/{self.pages}")
        return "\n".join(lines)

    async def update(self, interaction: discord.Interaction):
        self.previous.disabled = self.page <= 0
        self.next.disabled = self.page >= self.pages - 1
        await interaction.response.edit_message(content=self.make_embed(), embed=None, view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        await self.update(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = min(self.pages - 1, self.page + 1)
        await self.update(interaction)


class Reserves(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._initialized_guilds = set()

    async def cog_before_invoke(self, ctx):
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        gid = ctx.guild.id
        if gid not in self._initialized_guilds:
            _init_db(gid)
            self._initialized_guilds.add(gid)
            if legacy_reserve_path().is_file():
                print(f"[reserves] legacy reserve database retained separately; guild {gid} uses isolated storage", flush=True)

    async def owner_only(self, ctx):
        if not await owner_or_whitelisted(ctx, app_owner=True):
            await ctx.reply("Only the bot owner or a role whitelisted for this command can use it.", mention_author=False)
            return False
        return True

    async def ask_team(self, ctx, prompt: str):
        await ctx.send(prompt)

        def check(message):
            return (
                message.author.id == ctx.author.id
                and message.channel.id == ctx.channel.id
            )

        try:
            message = await self.bot.wait_for("message", check=check, timeout=PROMPT_TIMEOUT)
        except asyncio.TimeoutError:
            await ctx.send("Timed out. Please run the command again.")
            return None

        answer = message.content.strip()
        if not answer:
            await ctx.send("Team name cannot be empty.")
            return None
        if len(answer) > 100:
            await ctx.send("Team name must be 100 characters or fewer.")
            return None
        return answer

    @commands.command(name="reservelimit", aliases=["setreserves"])
    async def set_stage_reserve_limit(self, ctx, *, arguments: str):
        """Set the global default or a stage-specific reserve limit.

        Use "default <limit>" for the global fallback, "<stage> <limit>" for an
        override, or "<stage> default" to remove that override.
        """
        if not await self.owner_only(ctx):
            return
        parts = arguments.rsplit(maxsplit=1)
        if len(parts) == 1 and parts[0].isdigit():
            parts = ["default", parts[0]]  # "+setreserves 8" = global default
        if len(parts) != 2:
            await ctx.reply(
                'Usage: `+reservelimit default <limit>` or `+reservelimit <stage name> <limit|default>`',
                mention_author=False,
            )
            return
        stage_name, total_text = parts
        if stage_name.casefold() == "default":
            if not total_text.isdigit() or not 1 <= int(total_text) <= 100:
                await ctx.reply("Choose a global default reserve limit from 1 to 100.", mention_author=False)
                return
            total = int(total_text)
            with _connect(ctx.guild.id) as conn:
                current_counts = conn.execute("""
                    SELECT r.stage_name, x.team_name, COUNT(*) AS n
                    FROM reservations r
                    JOIN (
                        SELECT id, reserving_team AS team_name FROM reservations
                        UNION ALL
                        SELECT id, opposing_team AS team_name FROM reservations
                    ) x ON x.id=r.id
                    WHERE NOT EXISTS (
                        SELECT 1 FROM reserve_stage_limits l
                        WHERE LOWER(l.stage_name)=LOWER(r.stage_name)
                    )
                    GROUP BY r.stage_name COLLATE NOCASE, x.team_name COLLATE NOCASE
                """).fetchall()
                over = [f"{row['stage_name']}: {row['team_name']}" for row in current_counts
                        if int(row["n"]) > total]
                if over:
                    await ctx.reply(
                        "Cannot lower the global default; these teams in stages without overrides "
                        "already exceed it: " + ", ".join(over[:20]),
                        mention_author=False,
                    )
                    return
                conn.execute("UPDATE reserve_settings SET total_limit=? WHERE id=1", (total,))
            await ctx.reply(
                f"Global default reserve limit set to **{total} matches per team**. "
                "Stage-specific overrides remain unchanged.",
                mention_author=False,
            )
            return
        if not _stage_exists(ctx.guild.id, stage_name):
            await ctx.reply(
                f"Stage **{stage_name}** does not exist. Create it before setting its reserve limit.",
                mention_author=False,
            )
            return
        if total_text.casefold() == "default":
            fallback = _limit(ctx.guild.id)
            with _connect(ctx.guild.id) as conn:
                counts = conn.execute(
                    "SELECT team_name, COUNT(*) AS n FROM ("
                    "SELECT reserving_team AS team_name FROM reservations WHERE LOWER(stage_name)=LOWER(?) "
                    "UNION ALL SELECT opposing_team AS team_name FROM reservations WHERE LOWER(stage_name)=LOWER(?)"
                    ") GROUP BY team_name COLLATE NOCASE",
                    (stage_name, stage_name),
                ).fetchall()
                over = [row["team_name"] for row in counts if int(row["n"]) > fallback]
                if over:
                    await ctx.reply(
                        f"Cannot remove this override because the global default ({fallback}) is too low for: "
                        + ", ".join(over[:20]), mention_author=False
                    )
                    return
                conn.execute("DELETE FROM reserve_stage_limits WHERE stage_name=? COLLATE NOCASE", (stage_name,))
            await ctx.reply(
                f"**{stage_name}** now uses the global default reserve limit of **{fallback}**.",
                mention_author=False,
            )
            return
        if not total_text.isdigit():
            await ctx.reply("Use a number from 1 to 100, or use default to remove the stage override.", mention_author=False)
            return
        total = int(total_text)
        if total < 1 or total > 100:
            await ctx.reply("Choose a stage reserve limit from 1 to 100.", mention_author=False)
            return
        if not _stage_exists(ctx.guild.id, stage_name):
            await ctx.reply(
                f"Stage **{stage_name}** does not exist. Create it before setting its reserve limit.",
                mention_author=False,
            )
            return
        with _connect(ctx.guild.id) as conn:
            current_counts = conn.execute(
                "SELECT team_name, COUNT(*) AS n FROM ("
                "SELECT reserving_team AS team_name FROM reservations WHERE LOWER(stage_name)=LOWER(?) "
                "UNION ALL SELECT opposing_team AS team_name FROM reservations WHERE LOWER(stage_name)=LOWER(?)"
                ") GROUP BY team_name COLLATE NOCASE",
                (stage_name, stage_name),
            ).fetchall()
            over = [row["team_name"] for row in current_counts if int(row["n"]) > total]
            if over:
                await ctx.reply(
                    f"Cannot set **{stage_name}** to **{total}**: these teams already exceed it: "
                    + ", ".join(f"**{name}**" for name in over[:20]),
                    mention_author=False,
                )
                return
            conn.execute(
                "INSERT INTO reserve_stage_limits(stage_name,total_limit) VALUES(?,?) "
                "ON CONFLICT(stage_name) DO UPDATE SET total_limit=excluded.total_limit",
                (stage_name, total),
            )
        await ctx.reply(
            f"Reserve limit for **{stage_name}** set to **{total}** matches per team. "
            "Stages without an override continue using the global global default reserve limit.",
            mention_author=False,
        )

    @commands.command(name="reservematch")
    async def reservematch(self, ctx, *, stage_name: str = None):
        if not await self.owner_only(ctx):
            return
        if not stage_name:
            await ctx.send("Usage: `+reservematch <stage name>`")
            return
        if not _stage_exists(ctx.guild.id, stage_name):
            await ctx.send(f"Stage **{stage_name}** does not exist. Create it with `+createnewstage {stage_name}`.")
            return
        limit = _limit(ctx.guild.id, stage_name)
        if limit <= 0:
            await ctx.send("Set the limit first with `+reservelimit default <number>`.")
            return

        reserving = await self.ask_team(ctx, "Enter the **reserving team name**:")
        if not reserving:
            return
        opposing = await self.ask_team(ctx, "Enter the **opposing team name**:")
        if not opposing:
            return

        if ctx.guild is None:
            await ctx.send("This command can only be used inside the server where teams are approved.")
            return

        official_reserving, status_a, suggestions_a = _resolve_approved_team(
            ctx.guild.id, reserving
        )
        if status_a != "ok":
            await ctx.send(_approved_team_error(reserving, status_a, suggestions_a))
            return

        official_opposing, status_b, suggestions_b = _resolve_approved_team(
            ctx.guild.id, opposing
        )
        if status_b != "ok":
            await ctx.send(_approved_team_error(opposing, status_b, suggestions_b))
            return

        # Store the exact approved names from the registration database.
        reserving = official_reserving
        opposing = official_opposing

        if reserving.casefold() == opposing.casefold():
            await ctx.send("A team cannot reserve a match against itself.")
            return

        existing = _all_reservations(ctx.guild.id, stage_name)
        total_a = sum(
            1 for r in existing
            if reserving.casefold() in (
                r["reserving_team"].casefold(), r["opposing_team"].casefold()
            )
        )
        total_b = sum(
            1 for r in existing
            if opposing.casefold() in (
                r["reserving_team"].casefold(), r["opposing_team"].casefold()
            )
        )
        initiated_a = sum(
            1 for r in existing
            if r["reserving_team"].casefold() == reserving.casefold()
        )
        initiation_quota = limit // 2

        problems = []
        if total_a >= limit:
            problems.append(f"**{reserving}** has reached its total limit ({total_a}/{limit}).")
        if total_b >= limit:
            problems.append(f"**{opposing}** has reached its total limit ({total_b}/{limit}).")
        if initiated_a >= initiation_quota:
            problems.append(
                f"**{reserving}** has initiated {initiated_a}/{initiation_quota} reservations "
                "and cannot initiate another. Only the opposing team can initiate a reservation "
                "involving it, if both teams still have capacity."
            )
        if problems:
            await ctx.send("❌ Reservation rejected.\n" + "\n".join(problems))
            return

        with _connect(ctx.guild.id) as conn:
            cur = conn.execute("""
                INSERT INTO reservations (reserving_team, opposing_team, stage_name, created_by_id)
                VALUES (?, ?, ?, ?)
            """, (reserving, opposing, stage_name.strip(), ctx.author.id))
            reserve_id = cur.lastrowid

        total_a += 1
        total_b += 1
        initiated_a += 1
        embed = discord.Embed(
            title="Reservation Added",
            description=(
                f"**ID:** `{int(reserve_id)}`\n"
                f"**Stage:** {stage_name.strip()}\n"
                f"**Match:** {reserving} vs {opposing}\n"
                f"**Team limits:** {total_a}/{limit} · {total_b}/{limit}\n"
                f"**Initiated by {reserving}:** {initiated_a}/{initiation_quota}"
            ),
            color=discord.Color.green(),
        )
        await ctx.send(embed=embed)

        # A new reservation invalidates the stored schedule.
        _clear_schedule_state(ctx.guild.id, stage_name)

    @commands.command(name="forcereserve")
    async def forcereserve(self, ctx, *, stage_name: str = None):
        """Create a reserve even if the initiating team's normal initiation quota is used."""
        if not await self.owner_only(ctx):
            return
        if not stage_name:
            await ctx.send("Usage: `+forcereserve <stage name>`")
            return
        if not _stage_exists(ctx.guild.id, stage_name):
            await ctx.send(f"Stage **{stage_name}** does not exist.")
            return

        limit = _limit(ctx.guild.id, stage_name)
        if limit <= 0:
            await ctx.send("Set the global default with `+reservelimit default <number>` or configure this stage with `+reservelimit <stage name> <limit>`.")
            return

        if ctx.guild is None:
            await ctx.send("This command can only be used inside the server where teams are approved.")
            return

        initiating_input = await self.ask_team(ctx, "Enter the **initiating team name**:")
        if not initiating_input:
            return
        opposing_input = await self.ask_team(ctx, "Enter the **opposing team name**:")
        if not opposing_input:
            return

        initiating, status_a, suggestions_a = _resolve_approved_team(
            ctx.guild.id, initiating_input
        )
        if status_a != "ok":
            await ctx.send(_approved_team_error(initiating_input, status_a, suggestions_a))
            return

        opposing, status_b, suggestions_b = _resolve_approved_team(
            ctx.guild.id, opposing_input
        )
        if status_b != "ok":
            await ctx.send(_approved_team_error(opposing_input, status_b, suggestions_b))
            return

        if initiating.casefold() == opposing.casefold():
            await ctx.send("A team cannot force-reserve a match against itself.")
            return

        existing = _all_reservations(ctx.guild.id, stage_name)
        total_a = sum(
            1 for row in existing
            if initiating.casefold() in (
                row["reserving_team"].casefold(), row["opposing_team"].casefold()
            )
        )
        total_b = sum(
            1 for row in existing
            if opposing.casefold() in (
                row["reserving_team"].casefold(), row["opposing_team"].casefold()
            )
        )

        # Force reserve bypasses only the normal initiation quota. Both teams
        # must still have one available slot under the configured total limit.
        problems = []
        if total_a >= limit:
            problems.append(
                f"**{initiating}** has no reserve slots left ({total_a}/{limit})."
            )
        if total_b >= limit:
            problems.append(
                f"**{opposing}** has no reserve slots left ({total_b}/{limit})."
            )
        if problems:
            await ctx.send(
                "❌ **Force reserve cannot be created.**\n" + "\n".join(problems)
            )
            return

        with _connect(ctx.guild.id) as conn:
            cur = conn.execute(
                "INSERT INTO reservations (reserving_team, opposing_team, stage_name, created_by_id) "
                "VALUES (?, ?, ?, ?)",
                (initiating, opposing, stage_name.strip(), ctx.author.id),
            )
            reserve_id = int(cur.lastrowid)

        total_a += 1
        total_b += 1
        _clear_schedule_state(ctx.guild.id, stage_name)

        embed = discord.Embed(
            title="⚡ FORCE RESERVE ADDED",
            description=(
                f"**Reserve ID:** `{reserve_id}`\n"
                f"**Stage:** {stage_name.strip()}\n"
                f"**Initiating team:** {discord.utils.escape_markdown(initiating)}\n"
                f"**Opponent:** {discord.utils.escape_markdown(opposing)}"
            ),
            color=discord.Color.orange(),
        )
        embed.add_field(
            name="Team reserve usage",
            value=(
                f"**{discord.utils.escape_markdown(initiating)}:** {total_a}/{limit}\n"
                f"**{discord.utils.escape_markdown(opposing)}:** {total_b}/{limit}"
            ),
            inline=False,
        )
        embed.set_footer(text="Force reserve bypasses initiation quota, not team capacity.")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="reservelist")
    async def reservelist(self, ctx):
        rows = _all_reservations(ctx.guild.id)
        if not rows:
            await ctx.send("There are no reserved matches yet.")
            return
        view = ReserveListView(rows)
        view.previous.disabled = True
        view.next.disabled = view.pages <= 1
        view.message = await ctx.send(view.make_embed(), view=view)

    @commands.command(name="deletereserve")
    async def deletereserve(self, ctx, match_number: int):
        if not await self.owner_only(ctx):
            return
        # Match numbers are the current 1-based positions shown by +reservelist.
        rows = _all_reservations(ctx.guild.id)
        if match_number < 1 or match_number > len(rows):
            await ctx.reply(
                f"Match number {match_number} was not found. Check `+reservelist`.",
                mention_author=False,
            )
            return
        row = rows[match_number - 1]
        reserve_id = int(row["id"])

        embed = discord.Embed(
            title="Delete this reservation?",
            description=(
                f"**ID:** `{int(reserve_id)}`\n"
                f"**Stage:** {row['stage_name']}\n"
                f"**Match:** {row['reserving_team']} vs {row['opposing_team']}\n\n"
                "Confirm to delete it."
            ),
            color=discord.Color.red(),
        )
        view = OwnerConfirmView(ctx.author.id)
        view.message = await ctx.send(embed=embed, view=view)
        await view.wait()

        if view.choice is True:
            with _connect(ctx.guild.id) as conn:
                conn.execute("DELETE FROM reservations WHERE id = ?", (reserve_id,))
                conn.execute(
                    "DELETE FROM generated_schedule WHERE reservation_id = ?", (reserve_id,)
                )
            _clear_schedule_state(ctx.guild.id, row["stage_name"])
            await ctx.send(
                f"✅ Reserve ID **{reserve_id}** deleted from **{row['stage_name']}**. "
                "That stage's generated schedule has been invalidated."
            )
        elif view.choice is False:
            await ctx.send(f"Deletion cancelled. Reserve ID **{reserve_id}** was not changed.")
        else:
            await ctx.send(
                f"Confirmation timed out. Reserve ID **{reserve_id}** was not deleted."
            )

    @commands.command(name="reservestatus")
    async def reservestatus(self, ctx, *, team_name: str):
        # Reject mentions before looking up or echoing user input. This prevents
        # @everyone, @here and role mentions from being pinged by this command.
        if (
            "@" in team_name
            or ctx.message.mention_everyone
            or bool(ctx.message.role_mentions)
            or bool(ctx.message.mentions)
        ):
            await ctx.reply(
                "❌ Invalid argument. Enter a registered team name, not a user, role, or everyone mention.",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        if ctx.guild is None:
            await ctx.reply("This command can only be used inside a server.", mention_author=False)
            return

        stage_name = None
        if "|" in team_name:
            team_name, stage_name = (part.strip() for part in team_name.rsplit("|", 1))
            if not team_name or not stage_name or not _stage_exists(ctx.guild.id, stage_name):
                await ctx.reply("Use a valid team and existing stage: +reservestatus Team Name | Stage Name.", mention_author=False)
                return
        canonical, status, suggestions = _resolve_approved_team(ctx.guild.id, team_name)
        if status != "ok":
            if status == "multiple":
                safe_names = [discord.utils.escape_markdown(name) for name in suggestions]
                message = (
                    f"❌ **`{discord.utils.escape_markdown(team_name)}` matches multiple teams:**\n"
                    + "\n".join(f"• {name}" for name in safe_names)
                    + "\nPlease enter a more specific part of the team name."
                )
            else:
                message = _approved_team_error(team_name, status, suggestions)
            await ctx.reply(
                message,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        limit = _limit(ctx.guild.id, stage_name)
        total, initiated = _team_counts(ctx.guild.id, canonical, stage_name)
        rows = [
            row for row in _all_reservations(ctx.guild.id, stage_name)
            if canonical.casefold() in (
                row["reserving_team"].casefold(), row["opposing_team"].casefold()
            )
        ]

        embed = discord.Embed(
            title="✦ RESERVE STATUS",
            description=(f"**{discord.utils.escape_markdown(canonical)}**"
                         + (f"\nStage: **{discord.utils.escape_markdown(stage_name)}**" if stage_name else "\nAll stages")),
            color=discord.Color.from_rgb(35, 63, 110),
        )
        if stage_name:
            embed.add_field(name="Total Matches", value=f"**{total}/{limit}**", inline=True)
            embed.add_field(name="Initiated", value=f"**{initiated}/{limit // 2}**", inline=True)
            embed.add_field(name="Remaining", value=f"**{max(0, limit - total)}**", inline=True)
        else:
            embed.add_field(name="Total Matches", value=f"**{total}** across all stages", inline=True)
            embed.add_field(name="Initiated", value=f"**{initiated}** across all stages", inline=True)
            embed.add_field(
                name="Stage-specific status",
                value="Use +reservestatus Team Name | Stage Name to see that stage's exact limit and remaining matches.",
                inline=False,
            )

        if rows:
            lines = [
                f"`{row['id']}` **{discord.utils.escape_markdown(row['reserving_team'])}** vs "
                f"**{discord.utils.escape_markdown(row['opposing_team'])}**"
                for row in rows[:20]
            ]
            if len(rows) > 20:
                lines.append(f"…and **{len(rows) - 20}** more reservation(s).")
            embed.add_field(
                name=f"Reservations ({len(rows)})",
                value="\n".join(lines),
                inline=False,
            )
        else:
            embed.add_field(
                name="Reservations",
                value="No reservations found for this team yet.",
                inline=False,
            )

        embed.set_footer(text="GOOGLI MANAGER • RESERVE SYSTEM")
        await ctx.reply(
            embed=embed,
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="creatematchups")
    async def creatematchups(self, ctx, *, stage_name: str = None):
        if not await self.owner_only(ctx):
            return
        if not stage_name:
            await ctx.send("Usage: `+creatematchups <stage name>`")
            return
        if not _stage_exists(ctx.guild.id, stage_name):
            await ctx.send(f"Stage **{stage_name}** does not exist.")
            return
        if _schedule_exists(ctx.guild.id, stage_name):
            await ctx.send(f"A reserve schedule already exists for **{stage_name}**. Use `+resetmatchups {stage_name}` first, then `+creatematchups {stage_name}`.")
            return
        limit = _limit(ctx.guild.id, stage_name)
        if limit <= 0:
            await ctx.send("Set the global default with `+reservelimit default <number>` or configure this stage with `+reservelimit <stage name> <limit>`.")
            return
        rows = _all_reservations(ctx.guild.id, stage_name)
        if not rows:
            await ctx.send("There are no reserved matches to schedule.")
            return
        try:
            days = await asyncio.to_thread(_schedule_days, ctx.guild.id, limit, stage_name)
        except ValueError as exc:
            await ctx.send(f"❌ Could not create the schedule: {exc}")
            return
        # Reserving team is always the host; validate stadiums and roles before saving/posting.
        match_details, missing_details = _reserve_match_details(ctx.guild.id, ctx.guild, stage_name)
        if missing_details:
            await ctx.send(
                "Cannot post the reserve schedule yet. Configure these first:\n"
                + "\n".join(f"• {item}" for item in missing_details)
                + "\nSet stadiums with `+sethomestadium <team name> <#channel>` and ensure each approved team has a Discord role."
            )
            return
        # Save schedule before posting so it can be inspected after a restart.
        with _connect(ctx.guild.id) as conn:
            conn.executemany("DELETE FROM generated_schedule WHERE reservation_id=?", [(row["id"],) for row in rows])
            for day, matches in days:
                for match in matches:
                    conn.execute(
                        "INSERT INTO generated_schedule (reservation_id, day_number) VALUES (?, ?)",
                        (match["id"], day),
                    )
            conn.execute("INSERT INTO reserve_stage_schedule_state (stage_name, is_generated, channel_id, message_ids) VALUES (?, 1, ?, '') "
                         "ON CONFLICT(stage_name) DO UPDATE SET is_generated=1, channel_id=excluded.channel_id, message_ids=''",
                         (stage_name.strip(), ctx.channel.id))
        intro = discord.Embed(
            title=f"✦ {stage_name.upper()} — RESERVE MATCH SCHEDULE",
            color=discord.Color.from_rgb(35, 63, 110),
            description=(
                f"**Total reserved matches:** {len(rows)}\n"
                f"**Days required:** {len(days)}\n"
                "**Rule:** Each team plays at most once per day. The reserving team is the host."
            ),
        )
        sent = [await ctx.send(embed=intro)]
        for day, matches in days:
            lines = []
            ping_roles = []
            for match in matches:
                channel, host_role, opponent_role = match_details[int(match["id"])]
                lines.append(
                    f"`ID {match['id']}` **{discord.utils.escape_markdown(match['a'])}** vs **{discord.utils.escape_markdown(match['b'])}**\n"
                    f"🏟️ **Host:** {discord.utils.escape_markdown(match['a'])} — {channel.mention}\n"
                    f"👥 {host_role.mention} vs {opponent_role.mention}"
                )
                ping_roles.extend((host_role, opponent_role))
            embed = discord.Embed(
                title=f"◆ MATCHDAY {day:02d}",
                color=discord.Color.from_rgb(35, 63, 110),
                description="\n\n".join(lines) if lines else "No matches",
            )
            sent.append(await ctx.send(
                embed=embed,
                allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=ping_roles, replied_user=False),
            ))
        ids = ",".join(str(message.id) for message in sent)
        with _connect(ctx.guild.id) as conn:
            conn.execute("UPDATE reserve_stage_schedule_state SET message_ids=? WHERE stage_name=? COLLATE NOCASE",
                         (ids, stage_name.strip()))
        await ctx.send("✅ Complete reserve schedule posted successfully.")

    @commands.command(name="deleteallreserves")
    async def deleteallreserves(self, ctx):
        """Delete every reservation and reset reservation numbering to 1."""
        if not await self.owner_only(ctx):
            return

        rows = _all_reservations(ctx.guild.id)
        if not rows:
            # Also clean stale schedule data and reset the sequence if the table is empty.
            with _connect(ctx.guild.id) as conn:
                conn.execute("DELETE FROM generated_schedule")
                conn.execute("DELETE FROM sqlite_sequence WHERE name = 'reservations'")
                conn.execute("""
                    UPDATE schedule_state
                    SET is_generated = 0, channel_id = NULL, message_ids = NULL
                    WHERE id = 1
                """)
                conn.execute("UPDATE reserve_stage_schedule_state SET is_generated=0, channel_id=NULL, message_ids=NULL")
            await ctx.send("There are no reserved matches. Match numbering is reset and will start at **1**.")
            return

        view = OwnerConfirmView(ctx.author.id)
        embed = discord.Embed(
            title="Delete All Reserved Matches?",
            description=(
                f"This will permanently delete **all {len(rows)} reserved matches**, "
                "clear the saved generated schedule, and reset match numbering so the next match starts at **1**.\n\n"
                "Old schedule messages already posted in Discord will not be deleted. Continue?"
            ),
            color=discord.Color.red(),
        )
        view.message = await ctx.send(embed=embed, view=view)
        await view.wait()

        if view.choice is True:
            try:
                with _connect(ctx.guild.id) as conn:
                    conn.execute("DELETE FROM generated_schedule")
                    conn.execute("DELETE FROM reservations")
                    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'reservations'")
                    conn.execute("""
                        UPDATE schedule_state
                        SET is_generated = 0, channel_id = NULL, message_ids = NULL
                        WHERE id = 1
                    """)
                    conn.execute("UPDATE reserve_stage_schedule_state SET is_generated=0, channel_id=NULL, message_ids=NULL")
            except sqlite3.Error as exc:
                await ctx.send(f"❌ Could not delete all reservations: `{type(exc).__name__}`. No success was reported; check the bot console/database.")
                return
            await ctx.send(
                f"✅ Deleted all **{len(rows)} reserved matches**. Match numbering has been reset; the next reservation will be **Match 1**."
            )
        elif view.choice is False:
            await ctx.send("Deletion cancelled. All reservations are unchanged.")
        else:
            await ctx.send("Confirmation timed out. Nothing was deleted.")

    @commands.command(name="resetmatchups")
    async def resetmatchups(self, ctx, *, stage_name: str = None):
        if not await self.owner_only(ctx):
            return
        if not stage_name:
            await ctx.send("Usage: `+resetmatchups <stage name>`")
            return
        if not _schedule_exists(ctx.guild.id, stage_name):
            await ctx.send(f"There is no generated reserve schedule for **{stage_name}**.")
            return
        view = OwnerConfirmView(ctx.author.id)
        embed = discord.Embed(
            title=f"Reset {stage_name} Reserve Schedule?",
            description=(
                "This clears the saved schedule data but does not delete reservations "
                "or remove old schedule messages from Discord. Continue?"
            ),
            color=discord.Color.orange(),
        )
        view.message = await ctx.send(embed=embed, view=view)
        await view.wait()
        if view.choice is True:
            _clear_schedule_state(ctx.guild.id, stage_name)
            await ctx.send(f"✅ Saved reserve schedule for **{stage_name}** cleared. Reservations are unchanged.")
        elif view.choice is False:
            await ctx.send("Reset cancelled. The saved schedule is unchanged.")
        else:
            await ctx.send("Confirmation timed out. Nothing was reset.")

    @commands.command(name="reserveaudit")
    async def reserveaudit(self, ctx, *, stage_name: str = None):
        if not await self.owner_only(ctx):
            return
        if stage_name and not _stage_exists(ctx.guild.id, stage_name):
            await ctx.send(f"Stage **{stage_name}** does not exist.")
            return
        limit = _limit(ctx.guild.id, stage_name) if stage_name else _limit(ctx.guild.id)
        rows = _all_reservations(ctx.guild.id, stage_name)
        counts = {}
        initiated = {}
        labels = {}
        issues = []
        for r in rows:
            stage = r["stage_name"].strip()
            stage_key = stage.casefold()
            a = r["reserving_team"].strip()
            b = r["opposing_team"].strip()
            if a.casefold() == b.casefold():
                issues.append(f"{stage} — ID {r['id']}: a team is matched against itself.")
            for team in (a, b):
                key = (stage_key, team.casefold())
                labels[key] = (stage, team)
                counts[key] = counts.get(key, 0) + 1
            key = (stage_key, a.casefold())
            labels[key] = (stage, a)
            initiated[key] = initiated.get(key, 0) + 1

        for key, count in counts.items():
            stage, team = labels[key]
            if count > limit:
                issues.append(f"{stage} — {team}: total involvement {count}/{limit}.")
        quota = limit // 2
        for key, count in initiated.items():
            stage, team = labels[key]
            if count > quota:
                issues.append(f"{stage} — {team}: initiated {count}/{quota}.")

        embed = discord.Embed(title=f"Reserve Audit — {stage_name}" if stage_name else "Reserve Audit — All Stages", color=discord.Color.green() if not issues else discord.Color.red())
        embed.add_field(name="Total reservations", value=str(len(rows)), inline=True)
        embed.add_field(name="Per-team limit", value=str(limit), inline=True)
        embed.add_field(name="Initiation quota", value=str(quota), inline=True)
        embed.add_field(
            name="Result",
            value="\n".join(f"• {issue}" for issue in issues[:20]) if issues else "No count or self-match issues found.",
            inline=False,
        )
        await ctx.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Reserves(bot))