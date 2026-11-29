import contextlib
import sqlite3
import discord
from discord.ext import commands

# Uses the SAME owner + command whitelist system from utility.py
from cogs.utility import owner_or_whitelisted, is_bot_owner_id, has_command_whitelist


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
SIM_WARNING = "🧪 SIMULATED • bot points only • no real money, currency or cash-out"
FAIR_COMBINED = 4.0          # two outcomes with no margin: 2.00x + 2.00x
DEFAULT_MIN_ODDS = 1.50      # no side is ever displayed below this
DEFAULT_MARGIN = 0.25        # combined odds = FAIR_COMBINED - margin = 3.75x
MAX_POOL = 10 ** 12
STATUS_ICON = {"open": "🟢", "closed": "🟠", "settled": "🔵", "void": "⚪"}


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




# ---- member betting with bot points (no real money, no cash-out) ---------------------------------------------
POINTS_NOTE = "🎟️ BOT POINTS ONLY • no real money, currency or cash-out"
DEFAULT_START_POINTS = 1000
DEFAULT_MIN_BET = 10
DEFAULT_MAX_BET = 500
BET_ICON = {"pending": "⏳", "accepted": "✅", "declined": "❌", "won": "🏆", "lost": "💔", "refunded": "↩️"}
BET_CUSTOM_ID = "ktbet"          # staff buttons: ktbet:accept:<bet id> / ktbet:decline:<bet id>
STAFF_COMMAND = "betreview"      # whitelist this name (+whitelist @Role betreview) to let people accept or decline


def pts(value):
    return format(int(value), ",") + " pts"


def signed_pts(value):
    value = int(value)
    return ("+" if value > 0 else "−" if value < 0 else "") + format(abs(value), ",") + " pts"


def payout_for(stake, odds):
    """Whole points returned (stake included) for a winning bet, rounded half up."""
    return int(stake * odds + 0.5)


class _OwnedView(discord.ui.View):
    """A menu only the person who ran +bet can use; it greys out when idle."""

    def __init__(self, cog, author_id):
        super().__init__(timeout=180)
        self.cog = cog
        self.author_id = author_id
        self.message = None

    async def interaction_check(self, interaction):
        if interaction.user.id == self.author_id:
            return True
        await interaction.response.send_message("This is someone else's bet menu. Type `+bet` to open your own.", ephemeral=True)
        return False

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        try:
            if self.message is not None:
                await self.message.edit(view=self)
        except Exception:
            pass


class _MatchSelect(discord.ui.Select):
    def __init__(self, options):
        super().__init__(placeholder="Choose a match to bet on…", min_values=1, max_values=1, options=options)

    async def callback(self, interaction):
        await self.view.cog.bet_show_match(interaction, int(self.values[0]))


class PickMatchView(_OwnedView):
    def __init__(self, cog, author_id, options):
        super().__init__(cog, author_id)
        self.add_item(_MatchSelect(options))


class SideView(_OwnedView):
    """Two buttons (one per team) with the live odds on them, plus refresh and back."""

    def __init__(self, cog, author_id, match_id, team_a, team_b, odds_a, odds_b):
        super().__init__(cog, author_id)
        self.match_id = match_id
        for team, odds in ((team_a, odds_a), (team_b, odds_b)):
            button = discord.ui.Button(label=(team + " @ " + fmt_odds(odds))[:80], style=discord.ButtonStyle.primary)
            button.callback = self._team_callback(team)
            self.add_item(button)
        refresh = discord.ui.Button(label="Refresh odds", style=discord.ButtonStyle.secondary)
        refresh.callback = self._refresh
        back = discord.ui.Button(label="Other matches", style=discord.ButtonStyle.secondary)
        back.callback = self._back
        self.add_item(refresh)
        self.add_item(back)

    def _team_callback(self, team):
        async def callback(interaction):
            await interaction.response.send_modal(AmountModal(self.cog, self.match_id, team))
        return callback

    async def _refresh(self, interaction):
        await self.cog.bet_show_match(interaction, self.match_id)

    async def _back(self, interaction):
        await self.cog.bet_show_list(interaction)


class AmountModal(discord.ui.Modal):
    def __init__(self, cog, match_id, team):
        super().__init__(title=("Bet on " + team)[:45])
        self.cog = cog
        self.match_id = match_id
        self.team = team
        self.amount = discord.ui.TextInput(label="Points to bet", placeholder="e.g. 200", min_length=1, max_length=12)
        self.add_item(self.amount)

    async def on_submit(self, interaction):
        await self.cog.bet_confirm_screen(interaction, self.match_id, self.team, str(self.amount.value))


class ConfirmView(_OwnedView):
    def __init__(self, cog, author_id, match_id, team, stake):
        super().__init__(cog, author_id)
        self.match_id, self.team, self.stake = match_id, team, stake
        yes = discord.ui.Button(label="Confirm bet", style=discord.ButtonStyle.success)
        yes.callback = self._confirm
        no = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        no.callback = self._cancel
        self.add_item(yes)
        self.add_item(no)

    async def _confirm(self, interaction):
        await self.cog.bet_submit(interaction, self.match_id, self.team, self.stake)

    async def _cancel(self, interaction):
        await interaction.response.edit_message(content="Bet cancelled. Nothing was taken from your points.", embed=None, view=None)
        self.stop()


class StaffBetView(discord.ui.View):
    """Accept / Decline buttons on the staff card. Clicks are handled in Betting.on_interaction, so they keep
    working after a bot restart; the callbacks here do nothing on purpose."""

    def __init__(self, bet_id):
        super().__init__(timeout=None)
        for action, label, style in (("accept", "Accept", discord.ButtonStyle.success),
                                     ("decline", "Decline", discord.ButtonStyle.danger)):
            button = discord.ui.Button(label=label, style=style, custom_id=BET_CUSTOM_ID + ":" + action + ":" + str(bet_id))
            button.callback = self._nothing
            self.add_item(button)

    @staticmethod
    async def _nothing(interaction):
        return None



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
            CREATE TABLE IF NOT EXISTS odds_bets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id INTEGER NOT NULL,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                team TEXT NOT NULL,
                stake INTEGER NOT NULL,
                odds_seen REAL NOT NULL,
                odds_locked REAL,
                status TEXT NOT NULL DEFAULT 'pending',
                payout INTEGER NOT NULL DEFAULT 0,
                handled_by INTEGER,
                handled_at REAL,
                staff_channel_id INTEGER,
                staff_message_id INTEGER,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_odds_bets_match ON odds_bets(match_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_odds_bets_user ON odds_bets(guild_id, user_id, id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bet_accounts (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                points INTEGER NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bet_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                balance INTEGER NOT NULL,
                reason TEXT NOT NULL,
                bet_id INTEGER,
                created_at REAL NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bet_config (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER,
                start_points INTEGER NOT NULL DEFAULT 1000,
                min_bet INTEGER NOT NULL DEFAULT 10,
                max_bet INTEGER NOT NULL DEFAULT 500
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
        pool_a, pool_b = self._live_pools(conn, row)
        return compute_odds(pool_a, pool_b, min_odds, margin)

    def _fetch(self, conn, guild_id, match_id):
        if match_id is None:
            return None
        return conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND id=? AND deleted_at IS NULL",
                            (int(guild_id), int(match_id))).fetchone()

    def _snapshot(self, conn, row, event, actor_id):
        odds_a, odds_b = self._odds_for(conn, row)
        pool_a, pool_b = self._live_pools(conn, row)
        conn.execute(
            "INSERT INTO odds_sim_snapshots(match_id,guild_id,event,pool_a,pool_b,odds_a,odds_b,actor_id,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,strftime('%s','now'))",
            (row["id"], row["guild_id"], event, pool_a, pool_b, odds_a, odds_b, actor_id))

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
            pool_a, pool_b = self._live_pools(conn, row)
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
                   f"Minimum **{fmt_odds(min_odds)}**\nPool total **{pool_a + pool_b:,}** (staff seed + accepted bets)"),
            inline=False)
        bets = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(stake),0) AS pts FROM odds_bets WHERE match_id=? "
                            "AND status IN ('accepted','won','lost')", (row["id"],)).fetchone()
        waiting = conn.execute("SELECT COUNT(*) AS n FROM odds_bets WHERE match_id=? AND status='pending'", (row["id"],)).fetchone()["n"]
        if bets["n"] or waiting:
            embed.add_field(name="Bets", inline=False, value=(
                f"**{bets['n']}** accepted • **{pts(bets['pts'])}** staked" + (f" • **{waiting}** waiting for staff" if waiting else "")))
        if settled:
            embed.add_field(
                name="Result",
                value=(f"Official winner: **{row['winner']}**\nOdds just before settlement: "
                       f"**{row['team_a']} {fmt_odds(odds_a)}** • **{row['team_b']} {fmt_odds(odds_b)}**\n"
                       + ("Bet results are below; payouts were credited as bot points." if bets["n"] else "No bets were placed on this match.")),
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
        """Set the staff seed pools (accepted bets are added on top): +oddstest <match#> <pool A> | <pool B>"""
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
            before_share = pool_shares(*self._live_pools(conn, row))
            conn.execute("UPDATE odds_sim_matches SET pool_a=?, pool_b=?, updated_at=strftime('%s','now') "
                         "WHERE guild_id=? AND id=? AND status='open'", (values[0], values[1], ctx.guild.id, row["id"]))
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._snapshot(conn, row, "POOLS", ctx.author.id)
            after = self._odds_for(conn, row)
            share = pool_shares(*self._live_pools(conn, row))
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
        """Reopen a closed, voided or settled match (winnings from a settled one are taken back)."""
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
            if target == "closed" and row["status"] in ("settled", "void"):
                return await ctx.reply(f"A {row['status']} match cannot be closed. Reopen it first if that was a mistake.",
                                       mention_author=False)
            if target == "closed":
                conn.execute("UPDATE odds_sim_matches SET status='closed', closed_at=strftime('%s','now'), "
                             "updated_at=strftime('%s','now') WHERE guild_id=? AND id=?", (ctx.guild.id, row["id"]))
                event = "CLOSED"
            else:
                if row["status"] == "settled":
                    self._reverse_settlement(conn, row)
                conn.execute("UPDATE odds_sim_matches SET status='open', winner=NULL, settled_at=NULL, closed_at=NULL, "
                             "final_pool_a=NULL, final_pool_b=NULL, final_odds_a=NULL, final_odds_b=NULL, "
                             "updated_at=strftime('%s','now') WHERE guild_id=? AND id=?", (ctx.guild.id, row["id"]))
                event = "REOPENED"
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._snapshot(conn, row, event, ctx.author.id)
            embed = self._match_embed(conn, row, title="🔒 " if target == "closed" else "🔓 ")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsresult", aliases=["oddssettle", "setwinner"])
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
            live_a, live_b = self._live_pools(conn, row)
            conn.execute(
                "UPDATE odds_sim_matches SET status='settled', winner=?, settled_at=strftime('%s','now'), "
                "updated_at=strftime('%s','now'), final_pool_a=?, final_pool_b=?, final_odds_a=?, final_odds_b=? "
                "WHERE guild_id=? AND id=?", (chosen, live_a, live_b, odds_a, odds_b, ctx.guild.id, row["id"]))
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._settle_bets(conn, row, chosen)
            self._snapshot(conn, row, "SETTLED", ctx.author.id)
            picks = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(team=?),0) AS ok FROM odds_sim_picks WHERE match_id=?",
                                 (chosen, row["id"])).fetchone()
            embed = self._match_embed(conn, row, title="🏁 ")
            embed.add_field(name="Test predictions", inline=False,
                            value=f"**{int(picks['ok'])}** of **{int(picks['n'])}** free test picks were correct (no rewards).")
            summary = self._bets_summary(conn, row)
            has_bets = bool(conn.execute("SELECT 1 FROM odds_bets WHERE match_id=? LIMIT 1", (row["id"],)).fetchone())
            bet_channel = self._bet_config(conn, ctx.guild.id)["channel_id"]
        await self._reply_embed(ctx, embed)
        if has_bets:
            await self._reply_embed(ctx, summary)
            if bet_channel and bet_channel != ctx.channel.id:
                channel = ctx.guild.get_channel(int(bet_channel))
                if channel is not None:
                    try:
                        await channel.send(embed=summary, allowed_mentions=discord.AllowedMentions.none())
                    except Exception:
                        pass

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
            refunded = self._refund_match(conn, row, "match deleted")
            self._snapshot(conn, row, "DELETED", ctx.author.id)
            conn.execute("UPDATE odds_sim_matches SET deleted_at=strftime('%s','now') WHERE guild_id=? AND id=?",
                         (ctx.guild.id, row["id"]))
        extra = f" {refunded} unsettled bet(s) were refunded." if refunded else ""
        await ctx.reply(f"🗑️ Deleted match **#{row['id']}** ({row['team_a']} vs {row['team_b']}).{extra}", mention_author=False,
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
        """All odds and betting commands."""
        embed = discord.Embed(title=f"{BRAND} • ODDS & BETTING GUIDE", color=0x9B59B6, description=(
            "Everything uses **bot points** only: no real money, currency or cash-out.\n\n"
            "**Betting (everyone)**\n`+bet` pick a match, a team and an amount; staff accept or decline it\n"
            "`+mybets [@user]` • `+betbalance [@user]` • `+matchbets #` who bet what, and who won or lost • `+betboard`\n\n"
            "**Matches (everyone)**\n`+oddsview [#]` • `+oddslist [status]` • `+oddshistory #` • `+oddsstats`\n"
            "`+oddspick # <team>` free prediction • `+oddsboard` accuracy board\n\n"
            "**Staff**\n`+setbetchannel #channel` • `+betconfig [start|min|max]` • `+betgive @user ±points` • `+betpending`\n"
            "`+oddscreate A | B` • `+oddstest # <seedA> | <seedB>` • `+oddsclose #` • `+oddsreopen #`\n"
            "`+setwinner # <team>` (also `+oddsresult`) • `+oddsvoid #` • `+oddsdelete #` • `+oddsconfig`\n"
            f"Accept/Decline buttons need the `{STAFF_COMMAND}` permission.\n\n"
            f"Combined odds stay at **{fmt_odds(combined_for(DEFAULT_MARGIN))}**; no side shows below **{fmt_odds(DEFAULT_MIN_ODDS)}**."))
        embed.set_footer(text=POINTS_NOTE)
        await self._reply_embed(ctx, embed)

    # ------------------------------------------------------------------ bets: points, settings, ledger
    def _bet_config(self, conn, guild_id):
        row = conn.execute("SELECT channel_id, start_points, min_bet, max_bet FROM bet_config WHERE guild_id=?",
                           (int(guild_id),)).fetchone()
        if row:
            return {"channel_id": row["channel_id"], "start": int(row["start_points"]),
                    "min": int(row["min_bet"]), "max": int(row["max_bet"])}
        return {"channel_id": None, "start": DEFAULT_START_POINTS, "min": DEFAULT_MIN_BET, "max": DEFAULT_MAX_BET}

    def _save_bet_config(self, conn, guild_id, cfg):
        conn.execute(
            "INSERT INTO bet_config(guild_id,channel_id,start_points,min_bet,max_bet) VALUES(?,?,?,?,?) "
            "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id, start_points=excluded.start_points, "
            "min_bet=excluded.min_bet, max_bet=excluded.max_bet",
            (int(guild_id), cfg["channel_id"], cfg["start"], cfg["min"], cfg["max"]))

    def _balance(self, conn, guild_id, user_id):
        cfg = self._bet_config(conn, guild_id)
        conn.execute("INSERT OR IGNORE INTO bet_accounts(guild_id,user_id,points,created_at) VALUES(?,?,?,strftime('%s','now'))",
                     (int(guild_id), int(user_id), cfg["start"]))
        return int(conn.execute("SELECT points FROM bet_accounts WHERE guild_id=? AND user_id=?",
                                (int(guild_id), int(user_id))).fetchone()["points"])

    def _adjust(self, conn, guild_id, user_id, delta, reason, bet_id=None):
        """Move points and write the ledger line. Returns the new balance."""
        self._balance(conn, guild_id, user_id)
        conn.execute("UPDATE bet_accounts SET points = points + ? WHERE guild_id=? AND user_id=?",
                     (int(delta), int(guild_id), int(user_id)))
        balance = int(conn.execute("SELECT points FROM bet_accounts WHERE guild_id=? AND user_id=?",
                                   (int(guild_id), int(user_id))).fetchone()["points"])
        conn.execute("INSERT INTO bet_ledger(guild_id,user_id,delta,balance,reason,bet_id,created_at) "
                     "VALUES(?,?,?,?,?,?,strftime('%s','now'))",
                     (int(guild_id), int(user_id), int(delta), balance, reason, bet_id))
        return balance

    def _live_pools(self, conn, row):
        """Staff seed pools plus every accepted bet: the totals the odds are made from."""
        sums = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN team=? THEN stake END),0) AS a, COALESCE(SUM(CASE WHEN team=? THEN stake END),0) AS b "
            "FROM odds_bets WHERE match_id=? AND status IN ('accepted','won','lost')",
            (row["team_a"], row["team_b"], row["id"])).fetchone()
        return int(row["pool_a"]) + int(sums["a"]), int(row["pool_b"]) + int(sums["b"])

    def _odds_for_team(self, conn, row, team):
        odds = self._odds_for(conn, row)
        return odds[0] if team == row["team_a"] else odds[1]

    def _bet_total_on_match(self, conn, match_id, user_id):
        return int(conn.execute("SELECT COALESCE(SUM(stake),0) AS n FROM odds_bets WHERE match_id=? AND user_id=? "
                                "AND status IN ('pending','accepted')", (match_id, int(user_id))).fetchone()["n"])

    def _check_stake(self, conn, row, user_id, stake, cfg):
        """An error message, or None when this stake is allowed."""
        if row["status"] != "open":
            return f"Match #{row['id']} is **{row['status'].upper()}**, so betting is closed."
        if stake is None or stake <= 0:
            return "Enter a whole number of points, for example `200`."
        if stake < cfg["min"]:
            return f"The minimum bet is **{pts(cfg['min'])}**."
        already = self._bet_total_on_match(conn, row["id"], user_id)
        if already + stake > cfg["max"]:
            left = max(0, cfg["max"] - already)
            return f"The limit is **{pts(cfg['max'])}** per match (you have {pts(already)} on this one). You can add up to **{pts(left)}**."
        balance = self._balance(conn, row["guild_id"], user_id)
        if stake > balance:
            return f"You only have **{pts(balance)}**."
        return None

    # ------------------------------------------------------------------ bets: embeds
    def _bet_match_embed(self, conn, row, user_id):
        embed = self._match_embed(conn, row, title="🎟️ ")
        cfg = self._bet_config(conn, row["guild_id"])
        balance = self._balance(conn, row["guild_id"], user_id)
        embed.add_field(name="Your bet", inline=False, value=(
            f"Balance **{pts(balance)}**  •  Bet size **{pts(cfg['min'])}** to **{pts(cfg['max'])}** per match\n"
            "Odds move as staff accept bets. Your payout uses the odds locked when staff **accept** your bet."))
        embed.set_footer(text=POINTS_NOTE)
        return embed

    def _staff_embed(self, conn, bet, row):
        user_mention = "<@" + str(bet["user_id"]) + ">"
        colour = {"pending": 0xF1C40F, "accepted": 0x2ECC71, "declined": 0xE74C3C, "won": 0x3498DB, "lost": 0x95A5A6,
                  "refunded": 0x95A5A6}.get(bet["status"], 0x95A5A6)
        odds_now = self._odds_for_team(conn, row, bet["team"])
        locked = bet["odds_locked"]
        embed = discord.Embed(
            title=f"{BRAND} • BET #{bet['id']} • {BET_ICON.get(bet['status'], '')} {bet['status'].upper()}",
            color=colour,
            description=(f"{user_mention} bet on {self._emoji(conn, bet['team'])}**{bet['team']}**\n"
                         f"Match **#{row['id']}**: {self._emoji(conn, row['team_a'])}{row['team_a']}  {VS_EMOJI}  "
                         f"{self._emoji(conn, row['team_b'])}{row['team_b']}"))
        embed.add_field(name="Stake", value=f"**{pts(bet['stake'])}**", inline=True)
        embed.add_field(name="Odds", inline=True, value=(
            f"Seen **{fmt_odds(bet['odds_seen'])}**\n" + (f"Locked **{fmt_odds(locked)}**" if locked else f"Now **{fmt_odds(odds_now)}**")))
        use = locked or odds_now
        embed.add_field(name="Return if it wins", value=f"**{pts(payout_for(bet['stake'], use))}**", inline=True)
        if bet["status"] in ("won", "lost"):
            embed.add_field(name="Result", inline=False, value=f"Paid out **{pts(bet['payout'])}** ({signed_pts(bet['payout'] - bet['stake'])})")
        if bet["handled_by"]:
            embed.add_field(name="Reviewed by", value="<@" + str(bet["handled_by"]) + ">", inline=False)
        embed.set_footer(text=POINTS_NOTE)
        return embed

    def _bets_summary(self, conn, row):
        """Embed with who bet what and, once settled, who won and who lost."""
        bets = conn.execute("SELECT * FROM odds_bets WHERE match_id=? ORDER BY id", (row["id"],)).fetchall()
        embed = discord.Embed(title=f"{BRAND} • BETS ON MATCH #{row['id']} • {row['status'].upper()}", color=0x3498DB,
                              description=f"{self._emoji(conn, row['team_a'])}**{row['team_a']}** {VS_EMOJI} "
                                          f"{self._emoji(conn, row['team_b'])}**{row['team_b']}**")
        shown = [b for b in bets if b["status"] in ("accepted", "won", "lost")]
        pending = sum(1 for b in bets if b["status"] == "pending")
        if not shown and not pending:
            embed.add_field(name="Bets", value="No bets on this match yet.", inline=False)
            embed.set_footer(text=POINTS_NOTE)
            return embed
        staked = sum(b["stake"] for b in shown)
        embed.add_field(name="Totals", inline=False, value=(
            f"Accepted bets **{len(shown)}**  •  staked **{pts(staked)}**" + (f"  •  pending **{pending}**" if pending else "")))
        if row["status"] == "settled":
            people = {}
            for b in shown:
                people.setdefault(b["user_id"], 0)
                people[b["user_id"]] += b["payout"] - b["stake"]
            winners = sorted(((n, u) for u, n in people.items() if n > 0), reverse=True)
            losers = sorted((n, u) for u, n in people.items() if n < 0)
            paid = sum(b["payout"] for b in shown)
            embed.add_field(name="🏆 Winners", inline=False, value="\n".join(
                f"<@{u}> {signed_pts(n)}" for n, u in winners[:12]) or "Nobody won.")
            embed.add_field(name="💔 Losers", inline=False, value="\n".join(
                f"<@{u}> {signed_pts(n)}" for n, u in losers[:12]) or "Nobody lost.")
            embed.add_field(name="Paid out", value=f"**{pts(paid)}** of **{pts(staked)}** staked", inline=False)
        else:
            lines = [f"{BET_ICON.get(b['status'], '')} <@{b['user_id']}> **{pts(b['stake'])}** on {b['team']} @ {fmt_odds(b['odds_locked'] or b['odds_seen'])}"
                     for b in shown[-15:]]
            embed.add_field(name="Accepted bets", inline=False, value="\n".join(lines)[:1000] or "None yet.")
        embed.set_footer(text=POINTS_NOTE)
        return embed

    # ------------------------------------------------------------------ bets: the +bet flow
    def _open_matches(self, conn, guild_id):
        return conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND status='open' AND deleted_at IS NULL "
                            "ORDER BY id DESC LIMIT 25", (int(guild_id),)).fetchall()

    def _pick_options(self, conn, rows):
        options = []
        for row in rows:
            odds = self._odds_for(conn, row)
            options.append(discord.SelectOption(
                label=f"#{row['id']}  {row['team_a']} vs {row['team_b']}"[:100], value=str(row["id"]),
                description=f"{row['team_a']} {fmt_odds(odds[0])} • {row['team_b']} {fmt_odds(odds[1])}"[:100]))
        return options

    @commands.command(name="bet", aliases=["placebet"])
    @commands.guild_only()
    async def bet(self, ctx):
        """Place a bet with bot points: pick a match, a team and an amount; staff then accept or decline."""
        with self._db() as conn:
            cfg = self._bet_config(conn, ctx.guild.id)
            rows = self._open_matches(conn, ctx.guild.id)
            balance = self._balance(conn, ctx.guild.id, ctx.author.id)
            options = self._pick_options(conn, rows) if rows else []
        if not cfg["channel_id"]:
            return await ctx.reply("Betting isn't set up yet. Staff must run `+setbetchannel #channel` first.", mention_author=False)
        if not options:
            return await ctx.reply("There are no open matches to bet on right now.", mention_author=False)
        embed = discord.Embed(title=f"{BRAND} • PLACE A BET", color=0x2ECC71, description=(
            f"Pick a match below. Your balance: **{pts(balance)}**\nStaff review every bet; odds update as bets are accepted."))
        embed.set_footer(text=POINTS_NOTE)
        view = PickMatchView(self, ctx.author.id, options)
        view.message = await ctx.reply(embed=embed, view=view, mention_author=False)

    async def bet_show_list(self, interaction):
        with self._db() as conn:
            rows = self._open_matches(conn, interaction.guild.id)
            balance = self._balance(conn, interaction.guild.id, interaction.user.id)
            options = self._pick_options(conn, rows) if rows else []
        if not options:
            return await interaction.response.edit_message(content="There are no open matches right now.", embed=None, view=None)
        embed = discord.Embed(title=f"{BRAND} • PLACE A BET", color=0x2ECC71,
                              description=f"Pick a match below. Your balance: **{pts(balance)}**")
        embed.set_footer(text=POINTS_NOTE)
        view = PickMatchView(self, interaction.user.id, options)
        view.message = interaction.message
        await interaction.response.edit_message(embed=embed, view=view)

    async def bet_show_match(self, interaction, match_id):
        with self._db() as conn:
            row = self._fetch(conn, interaction.guild.id, match_id)
            if row is None or row["status"] != "open":
                return await interaction.response.send_message("That match is no longer open for betting.", ephemeral=True)
            odds = self._odds_for(conn, row)
            embed = self._bet_match_embed(conn, row, interaction.user.id)
        view = SideView(self, interaction.user.id, match_id, row["team_a"], row["team_b"], odds[0], odds[1])
        view.message = interaction.message
        await interaction.response.edit_message(embed=embed, view=view)

    async def bet_confirm_screen(self, interaction, match_id, team, raw_amount):
        stake = parse_amount(raw_amount)
        with self._db() as conn:
            row = self._fetch(conn, interaction.guild.id, match_id)
            if row is None:
                return await interaction.response.send_message("That match no longer exists.", ephemeral=True)
            cfg = self._bet_config(conn, interaction.guild.id)
            error = self._check_stake(conn, row, interaction.user.id, stake, cfg)
            if error:
                return await interaction.response.send_message(error, ephemeral=True)
            odds = self._odds_for_team(conn, row, team)
            balance = self._balance(conn, interaction.guild.id, interaction.user.id)
            emoji = self._emoji(conn, team)
        embed = discord.Embed(title=f"{BRAND} • CONFIRM YOUR BET", color=0xF1C40F, description=(
            f"Match **#{row['id']}**: {row['team_a']} vs {row['team_b']}\n"
            f"Your pick: {emoji}**{team}**"))
        embed.add_field(name="Stake", value=f"**{pts(stake)}**", inline=True)
        embed.add_field(name="Odds now", value=f"**{fmt_odds(odds)}**", inline=True)
        embed.add_field(name="Return if it wins", value=f"**{pts(payout_for(stake, odds))}**", inline=True)
        embed.add_field(name="After this bet", inline=False, value=(
            f"Your balance becomes **{pts(balance - stake)}**. The stake is held while staff review it; "
            "it comes back if staff decline. Your odds are locked when staff accept, so they can differ slightly from the odds above."))
        embed.set_footer(text=POINTS_NOTE)
        view = ConfirmView(self, interaction.user.id, match_id, team, stake)
        view.message = interaction.message
        await interaction.response.edit_message(embed=embed, view=view)

    async def bet_submit(self, interaction, match_id, team, stake):
        await interaction.response.defer()
        result = await self._place_bet(interaction.guild, interaction.user, match_id, team, stake)
        if isinstance(result, str):
            return await interaction.edit_original_response(content=result, embed=None, view=None)
        embed = discord.Embed(title=f"{BRAND} • BET SENT TO STAFF", color=0xF1C40F, description=(
            f"Bet **#{result['id']}**: **{pts(stake)}** on **{team}** is waiting for staff approval.\n"
            f"Balance now **{pts(result['balance'])}**. You'll get a message when staff decide, and `+mybets` shows its status."))
        embed.set_footer(text=POINTS_NOTE)
        await interaction.edit_original_response(content=None, embed=embed, view=None)

    async def _place_bet(self, guild, user, match_id, team, stake):
        """Hold the stake, save the bet as pending and post it for staff. A dict on success, else an error string."""
        with self._db() as conn:
            cfg = self._bet_config(conn, guild.id)
            row = self._fetch(conn, guild.id, match_id)
            if row is None:
                return "That match no longer exists."
            if team not in (row["team_a"], row["team_b"]):
                return "That team isn't in this match."
            if not cfg["channel_id"]:
                return "Betting isn't set up: staff must run `+setbetchannel #channel`."
            error = self._check_stake(conn, row, user.id, stake, cfg)
            if error:
                return error
            odds = self._odds_for_team(conn, row, team)
            balance = self._adjust(conn, guild.id, user.id, -stake, f"stake held • match #{row['id']}")
            cur = conn.execute(
                "INSERT INTO odds_bets(match_id,guild_id,user_id,team,stake,odds_seen,status,created_at) "
                "VALUES(?,?,?,?,?,?,'pending',strftime('%s','now'))", (row["id"], guild.id, user.id, team, stake, odds))
            bet_id = cur.lastrowid
            conn.execute("UPDATE bet_ledger SET bet_id=? WHERE id=(SELECT MAX(id) FROM bet_ledger WHERE guild_id=? AND user_id=?)",
                         (bet_id, guild.id, user.id))
            bet = conn.execute("SELECT * FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
            embed = self._staff_embed(conn, bet, row)
        channel = guild.get_channel(int(cfg["channel_id"]))
        try:
            if channel is None:
                channel = await guild.fetch_channel(int(cfg["channel_id"]))
            message = await channel.send(embed=embed, view=StaffBetView(bet_id), allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            with self._db() as conn:
                conn.execute("UPDATE odds_bets SET status='declined', handled_at=strftime('%s','now') WHERE id=?", (bet_id,))
                self._adjust(conn, guild.id, user.id, stake, "refund • staff channel unavailable", bet_id)
            print(f"[betting] could not post bet #{bet_id}: {type(exc).__name__}: {exc}", flush=True)
            return "I couldn't post your bet to the staff channel, so nothing was taken. Ask staff to check my permissions there."
        with self._db() as conn:
            conn.execute("UPDATE odds_bets SET staff_channel_id=?, staff_message_id=? WHERE id=?", (channel.id, message.id, bet_id))
        return {"id": bet_id, "balance": balance}

    # ------------------------------------------------------------------ bets: staff accept / decline buttons
    def _is_staff(self, interaction):
        gid, member = interaction.guild.id if interaction.guild else None, interaction.user
        return bool(is_bot_owner_id(self.bot, member.id) or has_command_whitelist(self.bot, gid, member, STAFF_COMMAND))

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        try:
            if interaction.type != discord.InteractionType.component or interaction.guild is None:
                return
            custom_id = str((interaction.data or {}).get("custom_id", ""))
            if not custom_id.startswith(BET_CUSTOM_ID + ":"):
                return
            _tag, action, raw = custom_id.split(":", 2)
            if action in ("accept", "decline") and raw.isdigit():
                await self.staff_decision(interaction, action, int(raw))
        except Exception as exc:
            print(f"[betting] button failed: {type(exc).__name__}: {exc}", flush=True)
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message("Something went wrong handling that bet. Check the logs.", ephemeral=True)
            except Exception:
                pass

    async def staff_decision(self, interaction, action, bet_id):
        if not self._is_staff(interaction):
            return await interaction.response.send_message(
                "Only staff can accept or decline bets. (Staff need the `betreview` permission via `+whitelist`.)", ephemeral=True)
        gid = interaction.guild.id
        with self._db() as conn:
            bet = conn.execute("SELECT * FROM odds_bets WHERE id=? AND guild_id=?", (bet_id, gid)).fetchone()
            if bet is None:
                return await interaction.response.send_message("That bet no longer exists.", ephemeral=True)
            row = conn.execute("SELECT * FROM odds_sim_matches WHERE id=? AND guild_id=?", (bet["match_id"], gid)).fetchone()
            if bet["status"] != "pending":
                who = f" by <@{bet['handled_by']}>" if bet["handled_by"] else ""
                return await interaction.response.send_message(f"This bet was already **{bet['status']}**{who}.", ephemeral=True)
            if action == "accept":
                if row is None or row["deleted_at"] is not None or row["status"] in ("settled", "void"):
                    return await interaction.response.send_message("This match is over, so the bet can't be accepted.", ephemeral=True)
                odds = self._odds_for_team(conn, row, bet["team"])
                changed = conn.execute(
                    "UPDATE odds_bets SET status='accepted', odds_locked=?, handled_by=?, handled_at=strftime('%s','now') "
                    "WHERE id=? AND status='pending'", (odds, interaction.user.id, bet_id)).rowcount
                if changed:
                    self._snapshot(conn, self._fetch(conn, gid, row["id"]), "BET #" + str(bet_id), interaction.user.id)
            else:
                changed = conn.execute(
                    "UPDATE odds_bets SET status='declined', handled_by=?, handled_at=strftime('%s','now') "
                    "WHERE id=? AND status='pending'", (interaction.user.id, bet_id)).rowcount
                if changed:
                    self._adjust(conn, gid, bet["user_id"], bet["stake"], f"refund • bet #{bet_id} declined", bet_id)
            bet = conn.execute("SELECT * FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
            embed = self._staff_embed(conn, bet, row)
            user_embed = self._bettor_notice(conn, bet, row)
        await interaction.response.edit_message(embed=embed, view=None)
        await self._notify(interaction.guild, bet["user_id"], user_embed)

    def _bettor_notice(self, conn, bet, row):
        accepted = bet["status"] == "accepted"
        embed = discord.Embed(
            title=f"{BRAND} • BET #{bet['id']} {'ACCEPTED ✅' if accepted else 'DECLINED ❌'}",
            color=0x2ECC71 if accepted else 0xE74C3C,
            description=f"Match #{row['id']}: **{row['team_a']}** vs **{row['team_b']}**\nYour pick: **{bet['team']}** • stake **{pts(bet['stake'])}**")
        if accepted:
            embed.add_field(name="Locked odds", value=f"**{fmt_odds(bet['odds_locked'])}**", inline=True)
            embed.add_field(name="Return if it wins", value=f"**{pts(payout_for(bet['stake'], bet['odds_locked']))}**", inline=True)
        else:
            embed.add_field(name="Refund", value=f"**{pts(bet['stake'])}** is back in your balance.", inline=False)
        embed.set_footer(text=POINTS_NOTE)
        return embed

    async def _notify(self, guild, user_id, embed):
        """Tell the bettor by DM; people with closed DMs can still see it in +mybets."""
        try:
            user = guild.get_member(int(user_id)) or await self.bot.fetch_user(int(user_id))
            await user.send(embed=embed)
        except Exception:
            pass

    # ------------------------------------------------------------------ bets: settlement helpers
    def _settle_bets(self, conn, row, winner):
        """Pay winners, close losers, return unreviewed stakes. Called inside the settle transaction."""
        for bet in conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted') ORDER BY id",
                                (row["id"],)).fetchall():
            if bet["status"] == "pending":
                conn.execute("UPDATE odds_bets SET status='refunded', handled_at=strftime('%s','now') WHERE id=?", (bet["id"],))
                self._adjust(conn, row["guild_id"], bet["user_id"], bet["stake"], f"refund • bet #{bet['id']} was never reviewed", bet["id"])
            elif bet["team"] == winner:
                payout = payout_for(bet["stake"], bet["odds_locked"] or bet["odds_seen"])
                conn.execute("UPDATE odds_bets SET status='won', payout=?, handled_at=strftime('%s','now') WHERE id=?", (payout, bet["id"]))
                self._adjust(conn, row["guild_id"], bet["user_id"], payout, f"win • bet #{bet['id']}", bet["id"])
            else:
                conn.execute("UPDATE odds_bets SET status='lost', payout=0, handled_at=strftime('%s','now') WHERE id=?", (bet["id"],))

    def _reverse_settlement(self, conn, row):
        """Undo winnings when a settled match is reopened (a wrong winner was entered)."""
        for bet in conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('won','lost') ORDER BY id", (row["id"],)).fetchall():
            if bet["status"] == "won":
                self._adjust(conn, row["guild_id"], bet["user_id"], -bet["payout"], f"settlement reversed • bet #{bet['id']}", bet["id"])
            conn.execute("UPDATE odds_bets SET status='accepted', payout=0 WHERE id=?", (bet["id"],))

    def _refund_match(self, conn, row, reason):
        """Give every unsettled stake back (match deleted or voided)."""
        count = 0
        for bet in conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted') ORDER BY id", (row["id"],)).fetchall():
            conn.execute("UPDATE odds_bets SET status='refunded', handled_at=strftime('%s','now') WHERE id=?", (bet["id"],))
            self._adjust(conn, row["guild_id"], bet["user_id"], bet["stake"], f"refund • {reason} • bet #{bet['id']}", bet["id"])
            count += 1
        return count

    # ------------------------------------------------------------------ bets: commands
    @commands.command(name="setbetchannel", aliases=["betchannel"])
    @commands.guild_only()
    async def setbetchannel(self, ctx, channel: discord.TextChannel = None):
        """Staff: choose the channel where new bets appear with Accept / Decline buttons."""
        if not await self._allowed(ctx, "setbetchannel"):
            return
        if channel is None:
            return await ctx.reply("Usage: +setbetchannel #channel", mention_author=False)
        me = ctx.guild.me
        perms = channel.permissions_for(me) if me else None
        if perms is not None and not (perms.send_messages and perms.embed_links):
            return await ctx.reply(f"I need **Send Messages** and **Embed Links** in {channel.mention}.", mention_author=False)
        with self._db() as conn:
            cfg = self._bet_config(conn, ctx.guild.id)
            cfg["channel_id"] = channel.id
            self._save_bet_config(conn, ctx.guild.id, cfg)
        await ctx.reply(f"✅ New bets will appear in {channel.mention} for staff to accept or decline. "
                        f"People with the `{STAFF_COMMAND}` permission (`+whitelist @Role {STAFF_COMMAND}`) and the bot owner can press the buttons.",
                        mention_author=False)

    @commands.command(name="betconfig", aliases=["betsettings"])
    @commands.guild_only()
    async def betconfig(self, ctx, setting=None, value=None):
        """Staff: show or change start points and min/max bet: +betconfig [start|min|max <points>]"""
        if not await self._allowed(ctx, "betconfig"):
            return
        with self._db() as conn:
            cfg = self._bet_config(conn, ctx.guild.id)
            word = (setting or "").casefold()
            if word:
                amount = parse_amount(value)
                if word not in ("start", "min", "max") or amount is None or (word != "start" and amount < 1):
                    return await ctx.reply("Usage: +betconfig start 1000  /  +betconfig min 10  /  +betconfig max 500", mention_author=False)
                cfg[word] = amount
                if cfg["min"] > cfg["max"]:
                    return await ctx.reply("The minimum bet can't be above the maximum.", mention_author=False)
                self._save_bet_config(conn, ctx.guild.id, cfg)
        channel = f"<#{cfg['channel_id']}>" if cfg["channel_id"] else "not set (`+setbetchannel`)"
        embed = discord.Embed(title=f"{BRAND} • BETTING SETTINGS", color=0x9B59B6, description=(
            f"Staff channel: {channel}\nStarting points for new members: **{pts(cfg['start'])}** (only affects people who haven't bet yet)\n"
            f"Bet size: **{pts(cfg['min'])}** to **{pts(cfg['max'])}** per match"))
        embed.set_footer(text=POINTS_NOTE)
        await self._reply_embed(ctx, embed)

    @commands.command(name="betgive", aliases=["betadjust"])
    @commands.guild_only()
    async def betgive(self, ctx, member: discord.Member = None, amount=None):
        """Staff: add or remove bot points: +betgive @user 500  /  +betgive @user -200"""
        if not await self._allowed(ctx, "betgive"):
            return
        text = str(amount or "")
        sign = -1 if text.startswith("-") else 1
        value = parse_amount(text.lstrip("+-"))
        if member is None or value is None or value == 0:
            return await ctx.reply("Usage: +betgive @user <points>   (use a minus to remove points)", mention_author=False)
        with self._db() as conn:
            balance = self._adjust(conn, ctx.guild.id, member.id, sign * value, f"staff adjustment by {ctx.author.id}")
        await ctx.reply(f"✅ {member.mention} now has **{pts(balance)}** ({signed_pts(sign * value)}).", mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="betpending", aliases=["pendingbets"])
    @commands.guild_only()
    async def betpending(self, ctx):
        """Staff: list bets still waiting for review (with a link to each staff card)."""
        if not await self._allowed(ctx, "betpending"):
            return
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM odds_bets WHERE guild_id=? AND status='pending' ORDER BY id LIMIT 20", (ctx.guild.id,)).fetchall()
        lines = []
        for b in rows:
            link = (f" [open](https://discord.com/channels/{ctx.guild.id}/{b['staff_channel_id']}/{b['staff_message_id']})"
                    if b["staff_message_id"] else "")
            lines.append(f"⏳ **#{b['id']}** <@{b['user_id']}> {pts(b['stake'])} on {b['team']} (match #{b['match_id']}){link}")
        await ctx.reply("\n".join(lines) or "No bets are waiting for review.", mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="oddsvoid", aliases=["betvoid"])
    @commands.guild_only()
    async def oddsvoid(self, ctx, match_id=None):
        """Staff: cancel a match and refund every stake (for abandoned or cancelled matches)."""
        if not await self._allowed(ctx, "oddsvoid"):
            return
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+oddsvoid <match#>")
            if row is None:
                return
            if row["status"] in ("settled", "void"):
                return await ctx.reply(f"Match #{row['id']} is already {row['status'].upper()}.", mention_author=False)
            refunded = self._refund_match(conn, row, "match voided")
            conn.execute("UPDATE odds_sim_matches SET status='void', updated_at=strftime('%s','now') WHERE guild_id=? AND id=?",
                         (ctx.guild.id, row["id"]))
            self._snapshot(conn, self._fetch(conn, ctx.guild.id, row["id"]), "VOID", ctx.author.id)
        await ctx.reply(f"⚪ Match **#{row['id']}** voided. **{refunded}** bet(s) refunded.", mention_author=False)

    @commands.command(name="mybets", aliases=["bets", "mybet"])
    @commands.guild_only()
    async def mybets(self, ctx, member: discord.Member = None):
        """Your bets, results and points (or another member's)."""
        member = member or ctx.author
        with self._db() as conn:
            balance = self._balance(conn, ctx.guild.id, member.id)
            rows = conn.execute("SELECT b.*, m.team_a, m.team_b FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                                "WHERE b.guild_id=? AND b.user_id=? AND m.deleted_at IS NULL ORDER BY b.id DESC LIMIT 12",
                                (ctx.guild.id, member.id)).fetchall()
            totals = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(payout - stake),0) AS net, COALESCE(SUM(status='won'),0) AS w, "
                                  "COALESCE(SUM(status='lost'),0) AS l FROM odds_bets WHERE guild_id=? AND user_id=? AND status IN ('won','lost')",
                                  (ctx.guild.id, member.id)).fetchone()
        lines = []
        for b in rows:
            tail = ""
            if b["status"] in ("won", "lost"):
                tail = f" → **{signed_pts(b['payout'] - b['stake'])}**"
            elif b["odds_locked"]:
                tail = f" @ {fmt_odds(b['odds_locked'])}"
            lines.append(f"{BET_ICON.get(b['status'], '')} **#{b['id']}** match {b['match_id']} • {pts(b['stake'])} on {b['team']}{tail}")
        embed = discord.Embed(title=f"{BRAND} • BETS • {member.name.upper()}", color=0x3498DB, description="\n".join(lines) or "No bets yet. Use `+bet`.")
        embed.add_field(name="Balance", value=f"**{pts(balance)}**", inline=True)
        embed.add_field(name="Settled", value=f"**{int(totals['w'])}** won • **{int(totals['l'])}** lost", inline=True)
        embed.add_field(name="Net result", value=f"**{signed_pts(totals['net'])}**", inline=True)
        embed.set_footer(text=POINTS_NOTE)
        await self._reply_embed(ctx, embed)

    @commands.command(name="betbalance", aliases=["betpoints", "betwallet"])
    @commands.guild_only()
    async def betbalance(self, ctx, member: discord.Member = None):
        """Your bot-points balance."""
        member = member or ctx.author
        with self._db() as conn:
            balance = self._balance(conn, ctx.guild.id, member.id)
        await ctx.reply(f"🎟️ {member.mention} has **{pts(balance)}**.", mention_author=False,
                        allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="matchbets", aliases=["betlist", "oddsbets"])
    @commands.guild_only()
    async def matchbets(self, ctx, match_id=None):
        """Everyone's bets on a match; after settlement it shows who won and who lost."""
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+matchbets <match#>")
            if row is None:
                return
            embed = self._bets_summary(conn, row)
        await self._reply_embed(ctx, embed)

    @commands.command(name="betboard", aliases=["betlb", "betleaders"])
    @commands.guild_only()
    async def betboard(self, ctx):
        """Bettors ranked by net points won from settled bets."""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT user_id, SUM(payout - stake) AS net, SUM(status='won') AS w, SUM(status='lost') AS l FROM odds_bets "
                "WHERE guild_id=? AND status IN ('won','lost') GROUP BY user_id ORDER BY net DESC, w DESC, user_id LIMIT 10",
                (ctx.guild.id,)).fetchall()
        if not rows:
            return await ctx.reply("No settled bets yet.", mention_author=False)
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for i, r in enumerate(rows):
            rank = medals[i] if i < 3 else "`" + str(i + 1) + ".`"
            lines.append(f"{rank} <@{r['user_id']}> **{signed_pts(r['net'])}** • {int(r['w'])}W {int(r['l'])}L")
        embed = discord.Embed(title=f"{BRAND} • BET LEADERBOARD", description="\n".join(lines), color=0xF1C40F)
        embed.set_footer(text=POINTS_NOTE)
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
