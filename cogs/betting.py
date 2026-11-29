import contextlib
import sqlite3
import discord
from discord.ext import commands

# Uses the SAME owner + command whitelist system from utility.py
from cogs.utility import owner_or_whitelisted


DB_PATH = "betting.db"

HEADER_EMOJI = "<:emoji_60:1562481891037290637>"
VS_EMOJI = "<:VS128:1559620966709993472>"
ARROW_EMOJI = "<a:arrow_arrow:1565966619291811984>"
LINE = "━━━━━━━━━━━━━━━━━━"


# =====================================================================================================
# KASHMIR TITANS - ADVANCED DYNAMIC ODDS SIMULATOR (TEST ONLY)
# Every figure below is fictional. Staff type hypothetical pool totals; members can only make free
# test predictions. Nothing here touches any currency, stake, deposit, withdrawal or payout.
# =====================================================================================================
BRAND = "KASHMIR TITANS"
SIM_WARNING = "🧪 SIMULATION ONLY • fictional pool totals • no stakes, currency or payouts"
FAIR_COMBINED = 4.0          # two outcomes with no margin: 2.00x + 2.00x
DEFAULT_MIN_ODDS = 1.50      # no side is ever displayed below this
DEFAULT_MARGIN = 0.25        # combined odds = FAIR_COMBINED - margin = 3.75x
MAX_POOL = 10 ** 12
STATUS_ICON = {"open": "🟢", "closed": "🟠", "settled": "🔵"}


def combined_for(margin):
    return FAIR_COMBINED - margin


def compute_odds(pool_a, pool_b, min_odds=DEFAULT_MIN_ODDS, margin=DEFAULT_MARGIN):
    """(odds_a, odds_b) from hypothetical pool totals.

    The two odds always add up to the combined target (4.00 - margin = 3.75x by default). The side with the
    bigger pool gets the shorter odds; each side is held at min_odds or higher and the other side gives way, so
    the combined total never drifts. Equal pools give 1.875x each. Empty pools never divide by zero."""
    pool_a, pool_b = max(0, int(pool_a)), max(0, int(pool_b))
    combined = combined_for(margin)
    if min_odds * 2 > combined:                       # an impossible setting must not break the maths
        min_odds = combined / 2
    total = pool_a + pool_b
    odds_a = combined / 2 if total <= 0 else combined * pool_b / total
    odds_a = min(max(odds_a, min_odds), combined - min_odds)
    return odds_a, combined - odds_a


def pool_shares(pool_a, pool_b):
    total = max(0, int(pool_a)) + max(0, int(pool_b))
    if total <= 0:
        return 50.0, 50.0
    share = pool_a / total * 100
    return share, 100 - share


def fmt_odds(value):
    return format(value, ".2f") + "x"


def parse_amount(text):
    """'100000', '100,000', '50k', '1.5m' -> whole number >= 0, else None."""
    text = (text or "").strip().lower().replace(",", "").replace("_", "")
    scale = 1
    if text.endswith("k"):
        scale, text = 1_000, text[:-1]
    elif text.endswith("m"):
        scale, text = 1_000_000, text[:-1]
    try:
        value = float(text) * scale
    except ValueError:
        return None
    if value != value or value < 0 or value > MAX_POOL or abs(value - round(value)) > 1e-9:
        return None
    return int(round(value))


def spark(values):
    """A tiny text chart for a list of numbers."""
    bars = "▁▂▃▄▅▆▇█"
    if not values:
        return ""
    low, high = min(values), max(values)
    if high - low < 1e-9:
        return bars[3] * len(values)
    return "".join(bars[int((v - low) / (high - low) * (len(bars) - 1))] for v in values)




class Betting(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._setup_database()

    def _setup_database(self):
        conn = sqlite3.connect(DB_PATH)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS betting_team_emojis (
                team_name TEXT PRIMARY KEY COLLATE NOCASE,
                emoji TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS odds_sim_matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                team_a TEXT NOT NULL,
                team_b TEXT NOT NULL,
                pool_a INTEGER NOT NULL DEFAULT 0,
                pool_b INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'open',
                winner TEXT,
                created_by INTEGER NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        self._migrate_simulator(conn)
        conn.commit()
        conn.close()

    async def _allowed(self, ctx, command_name=None):
        if await owner_or_whitelisted(ctx, command_name):
            return True
        await ctx.reply(
            "❌ You are not allowed to use this command.",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return False

    def _find_team(self, query):
        query = (query or "").strip()
        if not query:
            return {"status": "not_found"}

        conn = sqlite3.connect(DB_PATH)

        # Exact name first
        row = conn.execute(
            "SELECT team_name, emoji FROM betting_team_emojis "
            "WHERE LOWER(team_name)=LOWER(?)",
            (query,),
        ).fetchone()

        if row:
            conn.close()
            return {
                "status": "found",
                "team_name": row[0],
                "emoji": row[1],
            }

        # Prefix match is preferred:
        # ERROR -> ERROR 404
        rows = conn.execute(
            "SELECT team_name, emoji FROM betting_team_emojis "
            "WHERE LOWER(team_name) LIKE LOWER(?) "
            "ORDER BY LENGTH(team_name), team_name COLLATE NOCASE",
            (query + "%",),
        ).fetchall()

        # If no prefix match, allow contained text too
        if not rows:
            rows = conn.execute(
                "SELECT team_name, emoji FROM betting_team_emojis "
                "WHERE LOWER(team_name) LIKE LOWER(?) "
                "ORDER BY LENGTH(team_name), team_name COLLATE NOCASE",
                ("%" + query + "%",),
            ).fetchall()

        conn.close()

        if len(rows) == 1:
            return {
                "status": "found",
                "team_name": rows[0][0],
                "emoji": rows[0][1],
            }

        if len(rows) > 1:
            return {
                "status": "multiple",
                "matches": [row[0] for row in rows],
            }

        return {"status": "not_found"}

    @commands.command(name="setteamemoji")
    @commands.guild_only()
    async def setteamemoji(self, ctx, *, args=None):
        """Save/update: +setteamemoji ERROR 404 <:E4:123>"""
        if not await self._allowed(ctx, "setteamemoji"):
            return

        if not args:
            await ctx.reply(
                "❌ Usage: `+setteamemoji <full team name> <emoji>`",
                mention_author=False,
            )
            return

        parts = args.rsplit(maxsplit=1)
        if len(parts) != 2:
            await ctx.reply(
                "❌ Usage: `+setteamemoji <full team name> <emoji>`",
                mention_author=False,
            )
            return

        team_name, emoji = parts[0].strip(), parts[1].strip()

        if not team_name or not emoji:
            await ctx.reply("❌ Please provide both the team name and emoji.", mention_author=False)
            return

        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "INSERT INTO betting_team_emojis(team_name, emoji) VALUES(?, ?) "
            "ON CONFLICT(team_name) DO UPDATE SET emoji=excluded.emoji",
            (team_name, emoji),
        )
        conn.commit()
        conn.close()

        await ctx.reply(
            f"✅ Saved **{discord.utils.escape_markdown(team_name)}** {emoji}",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="removeteamemoji")
    @commands.guild_only()
    async def removeteamemoji(self, ctx, *, team_query=None):
        if not await self._allowed(ctx, "removeteamemoji"):
            return

        result = self._find_team(team_query)

        if result["status"] == "not_found":
            await ctx.reply("❌ No matching saved team was found.", mention_author=False)
            return

        if result["status"] == "multiple":
            await ctx.reply(
                "⚠️ Multiple teams found. Please be more specific:\n"
                + "\n".join(f"• **{discord.utils.escape_markdown(x)}**" for x in result["matches"][:15]),
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "DELETE FROM betting_team_emojis WHERE LOWER(team_name)=LOWER(?)",
            (result["team_name"],),
        )
        conn.commit()
        conn.close()

        await ctx.reply(
            f"✅ Removed emoji for **{discord.utils.escape_markdown(result['team_name'])}**.",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="listteamemojis")
    @commands.guild_only()
    async def listteamemojis(self, ctx):
        if not await self._allowed(ctx, "listteamemojis"):
            return

        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            "SELECT team_name, emoji FROM betting_team_emojis "
            "ORDER BY team_name COLLATE NOCASE"
        ).fetchall()
        conn.close()

        if not rows:
            await ctx.reply("❌ No team emojis have been saved yet.", mention_author=False)
            return

        message = "# <:emoji_60:1562481891037290637> `SAVED TEAM EMOJIS`\n\n"

        for team_name, emoji in rows:
            line = f"{emoji} **{discord.utils.escape_markdown(team_name)}**\n"
            if len(message) + len(line) > 1900:
                await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())
                message = ""
            message += line

        if message.strip():
            await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="teamemoji")
    @commands.guild_only()
    async def teamemoji(self, ctx, *, team_query=None):
        if not await self._allowed(ctx, "teamemoji"):
            return

        result = self._find_team(team_query)

        if result["status"] == "not_found":
            await ctx.reply("❌ No matching saved team was found.", mention_author=False)
            return

        if result["status"] == "multiple":
            await ctx.reply(
                "⚠️ Multiple teams found. Please be more specific:\n"
                + "\n".join(f"• **{discord.utils.escape_markdown(x)}**" for x in result["matches"][:15]),
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        await ctx.reply(
            f"{result['emoji']} **{discord.utils.escape_markdown(result['team_name'])}**",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @commands.command(name="betting")
    @commands.guild_only()
    async def betting(self, ctx, round_number=None, *, match_data=None):
        """
        Example:
        +betting 4 ERROR | 1.50 | MOONLIGHT | 1.50 ; PHANTOM | 1.80 | BOTUS | 1.40

        Format for every match:
        Team 1 | Team 1 odds | Team 2 | Team 2 odds

        Separate matches with ;
        """
        if not await self._allowed(ctx, "betting"):
            return

        if not round_number or not match_data:
            await ctx.reply(
                "❌ **Usage:**\n"
                "`+betting <round> <team1> | <odds1> | <team2> | <odds2> ; <team1> | <odds1> | <team2> | <odds2>`\n\n"
                "**Example:**\n"
                "`+betting 4 ERROR | 1.50 | MOONLIGHT | 1.50 ; PHANTOM | 1.80 | BOTUS | 1.40`",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        raw_matches = [x.strip() for x in match_data.split(";") if x.strip()]

        if not raw_matches:
            await ctx.reply("❌ Please provide at least one match.", mention_author=False)
            return

        matches = []

        for index, raw in enumerate(raw_matches, start=1):
            parts = [x.strip() for x in raw.split("|")]

            if len(parts) != 4 or not all(parts):
                await ctx.reply(
                    f"❌ Match **{index}** is invalid.\n"
                    "Use: `Team 1 | Odds 1 | Team 2 | Odds 2`",
                    mention_author=False,
                )
                return

            team1_query, odds1, team2_query, odds2 = parts

            team1 = self._find_team(team1_query)
            if team1["status"] != "found":
                await self._send_team_error(ctx, index, team1_query, team1)
                return

            team2 = self._find_team(team2_query)
            if team2["status"] != "found":
                await self._send_team_error(ctx, index, team2_query, team2)
                return

            matches.append((team1, odds1, team2, odds2))

        # EXACT STYLE BASED ON YOUR FORMAT
        output = (
            f"# {HEADER_EMOJI} `KASHMIR TITANS S1 - BETTING [ROUND {round_number}]` "
            f"{HEADER_EMOJI}\n\n"
            f"{LINE}\n"
        )

        for number, (team1, odds1, team2, odds2) in enumerate(matches, start=1):
            output += (
                f"\n"
                f"### {number}. {team1['emoji']} {team1['team_name'].upper()} {team1['emoji']} "
                f"{VS_EMOJI} {team2['emoji']} {team2['team_name'].upper()} {team2['emoji']}\n\n"
                f"{ARROW_EMOJI}  __{team1['team_name']}__ — **__`{odds1}x`__**\n"
                f"{ARROW_EMOJI}  __{team2['team_name']}__ — **__`{odds2}x`__**\n"
            )

        output += f"\n{LINE}"

        # Discord's message limit
        if len(output) > 2000:
            await ctx.reply(
                "❌ The generated announcement is too long for one Discord message. "
                "Please use fewer matches.",
                mention_author=False,
            )
            return

        await ctx.send(
            output,
            allowed_mentions=discord.AllowedMentions.none(),
        )


    # ------------------------------------------------------------------ odds simulator: storage
    @contextlib.contextmanager
    def _db(self):
        """A connection that commits when the block ends cleanly, rolls back on an error, and always closes."""
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _add_columns(conn, table, columns):
        """Safe migration: add any missing column (names and types are constants, never user input)."""
        have = {r[1] for r in conn.execute("PRAGMA table_info(" + table + ")")}
        for name, ddl in columns.items():
            if name not in have:
                conn.execute("ALTER TABLE " + table + " ADD COLUMN " + name + " " + ddl)

    def _migrate_simulator(self, conn):
        self._add_columns(conn, "odds_sim_matches", {
            "updated_at": "REAL", "closed_at": "REAL", "settled_at": "REAL", "deleted_at": "REAL",
            "final_pool_a": "INTEGER", "final_pool_b": "INTEGER", "final_odds_a": "REAL", "final_odds_b": "REAL"})
        conn.execute("""
            CREATE TABLE IF NOT EXISTS odds_sim_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                event TEXT NOT NULL,
                pool_a INTEGER NOT NULL,
                pool_b INTEGER NOT NULL,
                odds_a REAL NOT NULL,
                odds_b REAL NOT NULL,
                actor_id INTEGER,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_odds_snap_match ON odds_sim_snapshots(match_id, id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS odds_sim_picks (
                match_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                team TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (match_id, user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS odds_sim_config (
                guild_id INTEGER PRIMARY KEY,
                min_odds REAL NOT NULL,
                margin REAL NOT NULL
            )
        """)

    def _config(self, conn, guild_id):
        row = conn.execute("SELECT min_odds, margin FROM odds_sim_config WHERE guild_id=?", (int(guild_id),)).fetchone()
        return (float(row["min_odds"]), float(row["margin"])) if row else (DEFAULT_MIN_ODDS, DEFAULT_MARGIN)

    def _odds_for(self, conn, row):
        min_odds, margin = self._config(conn, row["guild_id"])
        return compute_odds(row["pool_a"], row["pool_b"], min_odds, margin)

    def _fetch(self, conn, guild_id, match_id):
        if match_id is None:
            return None
        return conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND id=? AND deleted_at IS NULL",
                            (int(guild_id), int(match_id))).fetchone()

    def _snapshot(self, conn, row, event, actor_id):
        odds_a, odds_b = self._odds_for(conn, row)
        conn.execute(
            "INSERT INTO odds_sim_snapshots(match_id,guild_id,event,pool_a,pool_b,odds_a,odds_b,actor_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,strftime('%s','now'))",
            (row["id"], row["guild_id"], event, row["pool_a"], row["pool_b"], odds_a, odds_b, actor_id))

    @staticmethod
    def _parse_id(text):
        text = str(text or "").strip().lstrip("#")
        return int(text) if text.isdigit() and len(text) < 12 else None

    def _emoji(self, conn, team):
        row = conn.execute("SELECT emoji FROM betting_team_emojis WHERE team_name=?", (team,)).fetchone()
        return (row["emoji"] + " ") if row else ""

    @staticmethod
    def _pick_team(row, text):
        """Which of the match's two teams a staff member or player means (name, prefix, part of a name, A or B)."""
        text = (text or "").strip().casefold()
        if not text:
            return None
        names = [row["team_a"], row["team_b"]]
        if text in ("a", "team a"):
            return names[0]
        if text in ("b", "team b"):
            return names[1]
        for test in (lambda n: n.casefold() == text, lambda n: n.casefold().startswith(text), lambda n: text in n.casefold()):
            hits = [n for n in names if test(n)]
            if len(hits) == 1:
                return hits[0]
        return None

    # ------------------------------------------------------------------ odds simulator: embeds
    def _match_embed(self, conn, row, title=None, note=None):
        min_odds, margin = self._config(conn, row["guild_id"])
        settled = row["status"] == "settled"
        if settled and row["final_odds_a"] is not None:
            pool_a, pool_b = row["final_pool_a"], row["final_pool_b"]
            odds_a, odds_b = row["final_odds_a"], row["final_odds_b"]
        else:
            pool_a, pool_b = row["pool_a"], row["pool_b"]
            odds_a, odds_b = compute_odds(pool_a, pool_b, min_odds, margin)
        share_a, share_b = pool_shares(pool_a, pool_b)
        colour = {"open": 0x2ECC71, "closed": 0xE67E22, "settled": 0x3498DB}.get(row["status"], 0x95A5A6)
        embed = discord.Embed(
            title=(title or "") + f"{BRAND} • TEST MATCH #{row['id']}",
            description=(f"{self._emoji(conn, row['team_a'])}**{row['team_a']}**  {VS_EMOJI}  "
                         f"{self._emoji(conn, row['team_b'])}**{row['team_b']}**\n"
                         f"{STATUS_ICON.get(row['status'], '')} **{row['status'].upper()}**  •  🧪 **SIMULATED**"
                         + (("\n" + note) if note else "")),
            color=colour)
        for team, pool, odds, share in ((row["team_a"], pool_a, odds_a, share_a), (row["team_b"], pool_b, odds_b, share_b)):
            mark = "  🏆" if settled and row["winner"] == team else ""
            embed.add_field(
                name=f"{self._emoji(conn, team)}{team}{mark}",
                value=f"Odds **{fmt_odds(odds)}**\nPool **{pool:,}**\nShare **{share:.1f}%**",
                inline=True)
        embed.add_field(
            name="Market",
            value=(f"Combined **{fmt_odds(odds_a + odds_b)}**  •  Margin **{margin:.2f}x**  •  "
                   f"Minimum **{fmt_odds(min_odds)}**\nHypothetical total **{pool_a + pool_b:,}**"),
            inline=False)
        if settled:
            embed.add_field(
                name="Result",
                value=(f"Official winner: **{row['winner']}**\nOdds just before settlement: "
                       f"**{row['team_a']} {fmt_odds(odds_a)}** • **{row['team_b']} {fmt_odds(odds_b)}**\n"
                       f"No credits, rewards or payouts are issued."),
                inline=False)
        embed.set_footer(text=SIM_WARNING)
        return embed

    async def _reply_embed(self, ctx, embed):
        await ctx.reply(embed=embed, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    async def _need_match(self, ctx, conn, raw_id, usage):
        """The match, or None after telling the user what was wrong."""
        match_id = self._parse_id(raw_id)
        if match_id is None:
            await ctx.reply("Usage: " + usage, mention_author=False)
            return None
        row = self._fetch(conn, ctx.guild.id, match_id)
        if row is None:
            await ctx.reply(f"Test match **#{match_id}** was not found in this server.", mention_author=False)
        return row

    # ------------------------------------------------------------------ odds simulator: staff commands
    @commands.command(name="oddscreate", aliases=["oddsnew"])
    @commands.guild_only()
    async def oddscreate(self, ctx, *, teams=None):
        """Create a test match: +oddscreate Team A | Team B"""
        if not await self._allowed(ctx, "oddscreate"):
            return
        parts = [x.strip() for x in (teams or "").split("|")]
        if len(parts) != 2 or not all(parts):
            return await ctx.reply("Usage: +oddscreate Team A | Team B", mention_author=False)
        names = []
        for query in parts:
            result = self._find_team(query)
            if result["status"] != "found":
                return await self._send_team_error(ctx, 1, query, result)
            names.append(result["team_name"])
        if names[0].casefold() == names[1].casefold():
            return await ctx.reply("Choose two different teams.", mention_author=False)
        with self._db() as conn:
            cur = conn.execute(
                "INSERT INTO odds_sim_matches(guild_id,team_a,team_b,created_by,created_at,updated_at) "
                "VALUES(?,?,?,?,strftime('%s','now'),strftime('%s','now'))",
                (ctx.guild.id, names[0], names[1], ctx.author.id))
            row = self._fetch(conn, ctx.guild.id, cur.lastrowid)
            self._snapshot(conn, row, "CREATED", ctx.author.id)
            embed = self._match_embed(conn, row, title="🆕 ", note="Staff: `+oddstest " + str(row["id"]) + " 100000 | 100000` to try pools.")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddstest")
    @commands.guild_only()
    async def oddstest(self, ctx, match_id=None, *, pools=None):
        """Enter hypothetical pool totals: +oddstest <match#> <pool A> | <pool B>"""
        if not await self._allowed(ctx, "oddstest"):
            return
        usage = "+oddstest <match#> <pool A> | <pool B>   e.g. `+oddstest 1 100000 | 50000`"
        values = [parse_amount(x) for x in (pools or "").split("|")]
        if len(values) != 2 or None in values:
            return await ctx.reply("Enter two whole-number pool totals (zero or more, up to 1,000,000,000,000) "
                                   "separated by `|`.\nUsage: " + usage, mention_author=False)
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] != "open":
                return await ctx.reply(f"Test match #{row['id']} is **{row['status'].upper()}**. "
                                       "Reopen it with `+oddsreopen` to change pools.", mention_author=False)
            before = self._odds_for(conn, row)
            before_share = pool_shares(row["pool_a"], row["pool_b"])
            conn.execute("UPDATE odds_sim_matches SET pool_a=?, pool_b=?, updated_at=strftime('%s','now') "
                         "WHERE guild_id=? AND id=? AND status='open'", (values[0], values[1], ctx.guild.id, row["id"]))
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._snapshot(conn, row, "POOLS", ctx.author.id)
            after = self._odds_for(conn, row)
            share = pool_shares(row["pool_a"], row["pool_b"])
            embed = self._match_embed(conn, row, title="🔁 ")
            embed.insert_field_at(0, name="Previous → updated odds (SIMULATED)", inline=False, value=(
                f"**{row['team_a']}**: {fmt_odds(before[0])} → **{fmt_odds(after[0])}**\n"
                f"**{row['team_b']}**: {fmt_odds(before[1])} → **{fmt_odds(after[1])}**"))
            embed.insert_field_at(1, name="Pool distribution (SIMULATED)", inline=False, value=(
                f"{row['team_a']} **{share[0]:.1f}%** (was {before_share[0]:.1f}%)  •  "
                f"{row['team_b']} **{share[1]:.1f}%** (was {before_share[1]:.1f}%)"))
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsclose")
    @commands.guild_only()
    async def oddsclose(self, ctx, match_id=None):
        """Close a test match (no more pool changes or test picks)."""
        await self._set_state(ctx, match_id, "oddsclose", "closed")

    @commands.command(name="oddsreopen", aliases=["oddsopen"])
    @commands.guild_only()
    async def oddsreopen(self, ctx, match_id=None):
        """Reopen a closed or settled test match."""
        await self._set_state(ctx, match_id, "oddsreopen", "open")

    async def _set_state(self, ctx, match_id, command, target):
        if not await self._allowed(ctx, command):
            return
        usage = "+" + command + " <match#>"
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] == target:
                return await ctx.reply(f"Test match #{row['id']} is already **{target.upper()}**.", mention_author=False)
            if target == "closed" and row["status"] == "settled":
                return await ctx.reply("A settled match cannot be closed. Reopen it first if the result was wrong.",
                                       mention_author=False)
            if target == "closed":
                conn.execute("UPDATE odds_sim_matches SET status='closed', closed_at=strftime('%s','now'), "
                             "updated_at=strftime('%s','now') WHERE guild_id=? AND id=?", (ctx.guild.id, row["id"]))
                event = "CLOSED"
            else:
                conn.execute("UPDATE odds_sim_matches SET status='open', winner=NULL, settled_at=NULL, closed_at=NULL, "
                             "final_pool_a=NULL, final_pool_b=NULL, final_odds_a=NULL, final_odds_b=NULL, "
                             "updated_at=strftime('%s','now') WHERE guild_id=? AND id=?", (ctx.guild.id, row["id"]))
                event = "REOPENED"
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._snapshot(conn, row, event, ctx.author.id)
            embed = self._match_embed(conn, row, title="🔒 " if target == "closed" else "🔓 ")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsresult", aliases=["oddssettle"])
    @commands.guild_only()
    async def oddsresult(self, ctx, match_id=None, *, winner=None):
        """Settle a test match with the official winner: +oddsresult <match#> <team>"""
        if not await self._allowed(ctx, "oddsresult"):
            return
        usage = "+oddsresult <match#> <winning team>"
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] == "settled":
                return await ctx.reply(f"Test match #{row['id']} is already settled (winner: **{row['winner']}**). "
                                       "Use `+oddsreopen` first to change it.", mention_author=False)
            chosen = self._pick_team(row, winner)
            if chosen is None:
                return await ctx.reply(f"Winner must be **{row['team_a']}** or **{row['team_b']}**.\nUsage: " + usage,
                                       mention_author=False)
            odds_a, odds_b = self._odds_for(conn, row)
            conn.execute(
                "UPDATE odds_sim_matches SET status='settled', winner=?, settled_at=strftime('%s','now'), "
                "updated_at=strftime('%s','now'), final_pool_a=pool_a, final_pool_b=pool_b, final_odds_a=?, final_odds_b=? "
                "WHERE guild_id=? AND id=?", (chosen, odds_a, odds_b, ctx.guild.id, row["id"]))
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._snapshot(conn, row, "SETTLED", ctx.author.id)
            picks = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(team=?),0) AS ok FROM odds_sim_picks WHERE match_id=?",
                                 (chosen, row["id"])).fetchone()
            embed = self._match_embed(conn, row, title="🏁 ")
            embed.add_field(name="Test predictions", inline=False,
                            value=f"**{int(picks['ok'])}** of **{int(picks['n'])}** test picks were correct (no rewards).")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsdelete")
    @commands.guild_only()
    async def oddsdelete(self, ctx, match_id=None):
        """Delete a test match (it disappears from every list; the rows stay in the database)."""
        if not await self._allowed(ctx, "oddsdelete"):
            return
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+oddsdelete <match#>")
            if row is None:
                return
            conn.execute("UPDATE odds_sim_matches SET deleted_at=strftime('%s','now') WHERE guild_id=? AND id=?",
                         (ctx.guild.id, row["id"]))
            self._snapshot(conn, row, "DELETED", ctx.author.id)
        await ctx.reply(f"🗑️ Deleted test match **#{row['id']}** ({row['team_a']} vs {row['team_b']}).", mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="oddsconfig", aliases=["oddsettings"])
    @commands.guild_only()
    async def oddsconfig(self, ctx, setting=None, value=None):
        """Show or change the engine: +oddsconfig [min <odds> | margin <x> | reset]"""
        if not await self._allowed(ctx, "oddsconfig"):
            return
        with self._db() as conn:
            min_odds, margin = self._config(conn, ctx.guild.id)
            word = (setting or "").casefold()
            if word == "reset":
                conn.execute("DELETE FROM odds_sim_config WHERE guild_id=?", (ctx.guild.id,))
                min_odds, margin = DEFAULT_MIN_ODDS, DEFAULT_MARGIN
            elif word in ("min", "minimum", "margin"):
                try:
                    number = float(str(value).replace("x", ""))
                except ValueError:
                    return await ctx.reply("Usage: +oddsconfig min 1.5  /  +oddsconfig margin 0.25  /  +oddsconfig reset",
                                           mention_author=False)
                new_min, new_margin = (number, margin) if word != "margin" else (min_odds, number)
                if not (1.01 <= new_min <= 1.99) or not (0.0 <= new_margin <= 1.0) or new_min * 2 > combined_for(new_margin):
                    return await ctx.reply("Not allowed: minimum odds must be 1.01-1.99, margin 0-1.00, and "
                                           "two minimums must fit inside the combined odds.", mention_author=False)
                min_odds, margin = new_min, new_margin
                conn.execute("INSERT INTO odds_sim_config(guild_id,min_odds,margin) VALUES(?,?,?) "
                             "ON CONFLICT(guild_id) DO UPDATE SET min_odds=excluded.min_odds, margin=excluded.margin",
                             (ctx.guild.id, min_odds, margin))
            elif setting:
                return await ctx.reply("Usage: +oddsconfig min 1.5  /  +oddsconfig margin 0.25  /  +oddsconfig reset",
                                       mention_author=False)
        embed = discord.Embed(title=f"{BRAND} • ODDS ENGINE", color=0x9B59B6, description=(
            f"Minimum displayed odds **{fmt_odds(min_odds)}**\nSimulated margin **{margin:.2f}x**\n"
            f"Combined odds target **{fmt_odds(combined_for(margin))}**  (= {FAIR_COMBINED:.2f} − margin)\n"
            f"Each side stays between **{fmt_odds(min_odds)}** and **{fmt_odds(combined_for(margin) - min_odds)}**."))
        embed.set_footer(text=SIM_WARNING)
        await self._reply_embed(ctx, embed)

    # ------------------------------------------------------------------ odds simulator: everyone
    @commands.command(name="oddsview", aliases=["oddsmatch"])
    @commands.guild_only()
    async def oddsview(self, ctx, match_id=None):
        """Show a test match (the latest one when no number is given)."""
        with self._db() as conn:
            if match_id is None:
                row = conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL "
                                   "ORDER BY id DESC LIMIT 1", (ctx.guild.id,)).fetchone()
                if row is None:
                    return await ctx.reply("No test matches yet. Staff can create one with `+oddscreate`.", mention_author=False)
            else:
                row = await self._need_match(ctx, conn, match_id, "+oddsview [match#]")
                if row is None:
                    return
            embed = self._match_embed(conn, row)
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddslist", aliases=["oddsmatches"])
    @commands.guild_only()
    async def oddslist(self, ctx, status=None):
        """List test matches: +oddslist [open|closed|settled]"""
        status = (status or "").casefold()
        if status and status not in ("open", "closed", "settled"):
            return await ctx.reply("Usage: +oddslist [open|closed|settled]", mention_author=False)
        with self._db() as conn:
            query = "SELECT * FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL"
            params = [ctx.guild.id]
            if status:
                query += " AND status=?"
                params.append(status)
            rows = conn.execute(query + " ORDER BY id DESC LIMIT 15", params).fetchall()
            lines = []
            for row in rows:
                odds_a, odds_b = (row["final_odds_a"], row["final_odds_b"]) if row["status"] == "settled" and row["final_odds_a"] \
                    else self._odds_for(conn, row)
                tail = f" • 🏆 {row['winner']}" if row["status"] == "settled" else ""
                lines.append(f"{STATUS_ICON.get(row['status'], '')} **#{row['id']}** {row['team_a']} vs {row['team_b']} • "
                             f"{fmt_odds(odds_a)} / {fmt_odds(odds_b)}{tail}")
        embed = discord.Embed(title=f"{BRAND} • TEST MATCHES", color=0x9B59B6,
                              description="\n".join(lines) or "No test matches found.")
        embed.set_footer(text=SIM_WARNING)
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddshistory", aliases=["oddsgraph", "oddsmoves"])
    @commands.guild_only()
    async def oddshistory(self, ctx, match_id=None):
        """Odds movement for one test match: table of snapshots and a small graph."""
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+oddshistory <match#>")
            if row is None:
                return
            snaps = conn.execute("SELECT * FROM odds_sim_snapshots WHERE match_id=? ORDER BY id", (row["id"],)).fetchall()
            emoji_a, emoji_b = self._emoji(conn, row["team_a"]), self._emoji(conn, row["team_b"])
        lines = ["#  EVENT     POOL A      POOL B     ODDS A  ODDS B  A%"]
        for i, s in enumerate(snaps[-14:], start=max(1, len(snaps) - 13)):
            share = pool_shares(s["pool_a"], s["pool_b"])[0]
            lines.append(f"{i:<2} {s['event']:<9} {s['pool_a']:>10,} {s['pool_b']:>11,}  {s['odds_a']:>5.2f}x  {s['odds_b']:>5.2f}x {share:>4.0f}")
        embed = discord.Embed(title=f"{BRAND} • ODDS HISTORY • MATCH #{row['id']}", color=0x3498DB,
                              description=f"{emoji_a}**{row['team_a']}** vs {emoji_b}**{row['team_b']}**  •  "
                                          f"{STATUS_ICON.get(row['status'], '')} {row['status'].upper()} • 🧪 SIMULATED")
        embed.add_field(name="Snapshots", value="```\n" + "\n".join(lines)[:950] + "\n```", inline=False)
        if len(snaps) >= 2:
            a_series = [s["odds_a"] for s in snaps[-24:]]
            b_series = [s["odds_b"] for s in snaps[-24:]]
            embed.add_field(name="Odds movement", inline=False, value=(
                f"{row['team_a']}: `{spark(a_series)}` {fmt_odds(a_series[0])} → **{fmt_odds(a_series[-1])}**\n"
                f"{row['team_b']}: `{spark(b_series)}` {fmt_odds(b_series[0])} → **{fmt_odds(b_series[-1])}**"))
        embed.set_footer(text=f"{len(snaps)} snapshots stored • {SIM_WARNING}")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsstats", aliases=["oddsstatistics"])
    @commands.guild_only()
    async def oddsstats(self, ctx):
        """Overall simulator statistics for this server."""
        with self._db() as conn:
            gid = ctx.guild.id
            counts = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL GROUP BY status", (gid,))}
            total = sum(counts.values())
            if not total:
                return await ctx.reply("No test matches yet. Staff can create one with `+oddscreate`.", mention_author=False)
            snaps = conn.execute("SELECT COUNT(*) AS n FROM odds_sim_snapshots s JOIN odds_sim_matches m ON m.id=s.match_id "
                                 "WHERE m.guild_id=? AND m.deleted_at IS NULL", (gid,)).fetchone()["n"]
            picks = conn.execute("SELECT COUNT(*) AS n, COUNT(DISTINCT p.user_id) AS u FROM odds_sim_picks p JOIN odds_sim_matches m "
                                 "ON m.id=p.match_id WHERE m.guild_id=? AND m.deleted_at IS NULL", (gid,)).fetchone()
            settled = conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND status='settled' AND deleted_at IS NULL "
                                   "AND final_odds_a IS NOT NULL", (gid,)).fetchall()
            favourites = upsets = 0
            for m in settled:
                fav = m["team_a"] if m["final_odds_a"] < m["final_odds_b"] else m["team_b"] if m["final_odds_b"] < m["final_odds_a"] else None
                if fav is None:
                    continue
                favourites += 1 if m["winner"] == fav else 0
                upsets += 1 if m["winner"] != fav else 0
            pools = conn.execute("SELECT AVG(pool_a+pool_b) AS avg, MAX(pool_a+pool_b) AS big FROM odds_sim_matches "
                                 "WHERE guild_id=? AND deleted_at IS NULL AND pool_a+pool_b>0", (gid,)).fetchone()
            moved = conn.execute("SELECT match_id, MAX(odds_a)-MIN(odds_a) AS swing FROM odds_sim_snapshots WHERE guild_id=? "
                                 "AND match_id IN (SELECT id FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL) "
                                 "GROUP BY match_id ORDER BY swing DESC LIMIT 1", (gid, gid)).fetchone()
            min_odds, margin = self._config(conn, gid)
        embed = discord.Embed(title=f"{BRAND} • SIMULATOR STATISTICS", color=0x9B59B6)
        embed.add_field(name="Matches", inline=True, value=(
            f"Total **{total}**\n🟢 Open **{counts.get('open', 0)}**\n🟠 Closed **{counts.get('closed', 0)}**\n"
            f"🔵 Settled **{counts.get('settled', 0)}**"))
        embed.add_field(name="Activity", inline=True, value=(
            f"Odds snapshots **{snaps:,}**\nTest picks **{picks['n']:,}**\nParticipants **{picks['u']:,}**"))
        embed.add_field(name="Settled results", inline=True, value=(
            f"Favourite won **{favourites}**\nUpset (underdog won) **{upsets}**"))
        embed.add_field(name="Hypothetical pools", inline=False, value=(
            f"Average combined pool **{(pools['avg'] or 0):,.0f}**  •  Largest **{(pools['big'] or 0):,}**"
            + (f"\nBiggest odds swing: match **#{moved['match_id']}** ({moved['swing']:.2f}x on one side)" if moved and moved['swing'] else "")))
        embed.add_field(name="Engine", inline=False, value=(
            f"Minimum **{fmt_odds(min_odds)}** • margin **{margin:.2f}x** • combined **{fmt_odds(combined_for(margin))}**"))
        embed.set_footer(text=SIM_WARNING)
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddspick", aliases=["oddsguess"])
    @commands.guild_only()
    async def oddspick(self, ctx, match_id=None, *, team=None):
        """Make a free test prediction: +oddspick <match#> <team> (no stake, no reward)."""
        usage = "+oddspick <match#> <team>"
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] != "open":
                return await ctx.reply(f"Test match #{row['id']} is **{row['status'].upper()}**, so picks are locked.", mention_author=False)
            chosen = self._pick_team(row, team)
            if chosen is None:
                return await ctx.reply(f"Pick **{row['team_a']}** or **{row['team_b']}**.\nUsage: " + usage, mention_author=False)
            conn.execute("INSERT INTO odds_sim_picks(match_id,guild_id,user_id,team,created_at) VALUES(?,?,?,?,strftime('%s','now')) "
                         "ON CONFLICT(match_id,user_id) DO UPDATE SET team=excluded.team, created_at=excluded.created_at",
                         (row["id"], ctx.guild.id, ctx.author.id, chosen))
            odds = self._odds_for(conn, row)
            odds_text = fmt_odds(odds[0] if chosen == row["team_a"] else odds[1])
            emoji = self._emoji(conn, chosen)
        await ctx.reply(f"🧪 Test pick saved for match **#{row['id']}**: {emoji}**{chosen}** (simulated odds {odds_text}). "
                        "No stake, currency or reward is involved; picks only feed the accuracy board.",
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="oddsboard", aliases=["oddsleaderboard", "oddslb"])
    @commands.guild_only()
    async def oddsboard(self, ctx):
        """Test leaderboard by prediction accuracy (settled matches only, no rewards)."""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT p.user_id AS uid, COUNT(*) AS total, SUM(p.team = m.winner) AS correct "
                "FROM odds_sim_picks p JOIN odds_sim_matches m ON m.id = p.match_id "
                "WHERE m.guild_id=? AND m.status='settled' AND m.deleted_at IS NULL GROUP BY p.user_id", (ctx.guild.id,)).fetchall()
        if not rows:
            return await ctx.reply("No settled test matches with picks yet. Use `+oddspick <match#> <team>` on an open one.",
                                   mention_author=False)
        ranked = sorted(rows, key=lambda r: (-(r["correct"] / r["total"]), -r["correct"], -r["total"], r["uid"]))[:10]
        medals = ["🥇", "🥈", "🥉"]
        lines = [f"{medals[i] if i < 3 else f'`{i + 1}.`'} <@{r['uid']}> — **{r['correct']}/{r['total']}** correct "
                 f"(**{r['correct'] / r['total'] * 100:.0f}%**)" for i, r in enumerate(ranked)]
        embed = discord.Embed(title=f"{BRAND} • PREDICTION ACCURACY (TEST)", description="\n".join(lines), color=0xF1C40F)
        embed.set_footer(text="Accuracy only • " + SIM_WARNING)
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddshelp", aliases=["oddsguide"])
    @commands.guild_only()
    async def oddshelp(self, ctx):
        """All odds simulator commands."""
        embed = discord.Embed(title=f"{BRAND} • ODDS SIMULATOR GUIDE", color=0x9B59B6, description=(
            "A test-only sandbox. Pool totals are made up by staff; nobody stakes or wins anything.\n\n"
            "**Everyone**\n`+oddsview [#]` • `+oddslist [status]` • `+oddshistory #` • `+oddsstats`\n"
            "`+oddspick # <team>` free test prediction • `+oddsboard` accuracy board\n\n"
            "**Staff**\n`+oddscreate A | B` • `+oddstest # <poolA> | <poolB>` • `+oddsclose #` • `+oddsreopen #`\n"
            "`+oddsresult # <winner>` • `+oddsdelete #` • `+oddsconfig [min|margin|reset]`\n\n"
            f"Combined odds stay at **{fmt_odds(combined_for(DEFAULT_MARGIN))}** (margin {DEFAULT_MARGIN:.2f}x); "
            f"no side shows below **{fmt_odds(DEFAULT_MIN_ODDS)}**."))
        embed.set_footer(text=SIM_WARNING)
        await self._reply_embed(ctx, embed)

    async def _send_team_error(self, ctx, match_number, query, result):
        if result["status"] == "multiple":
            choices = "\n".join(
                f"• **{discord.utils.escape_markdown(x)}**"
                for x in result["matches"][:15]
            )
            await ctx.reply(
                f"⚠️ Match **{match_number}**: `{query}` matches multiple teams:\n{choices}\n"
                "Please use a more specific team name.",
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        await ctx.reply(
            f"❌ Match **{match_number}**: No saved team found for `{query}`.\n"
            "Use `+setteamemoji <full team name> <emoji>` first.",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot):
    await bot.add_cog(Betting(bot))
