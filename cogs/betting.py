import asyncio
import contextlib
import re
import sqlite3
import discord
from discord.ext import commands

# Uses the SAME owner + command whitelist system from utility.py
from cogs.utility import owner_or_whitelisted, is_bot_owner_id, has_command_whitelist


DB_PATH = "betting.db"
TEAM_DB_PATH = "team_registration.db"      # approved teams, written by teams1.py

HEADER_EMOJI = "<:emoji_60:1562481891037290637>"
VS_EMOJI = "<:VS128:1559620966709993472>"
ARROW_EMOJI = "<a:arrow_arrow:1565966619291811984>"
LINE = "━━━━━━━━━━━━━━━━━━"


# =====================================================================================================
# KASHMIR TITANS - DYNAMIC ODDS AND HCG BETTING
# The bot records bets and works out odds and returns. It holds no HCG: staff collect and pay it.
# =====================================================================================================
BRAND = "KASHMIR TITANS"   # legacy default only; output uses the server's own brand via _brand()
FAIR_COMBINED = 4.0          # two outcomes with no margin: 2.00x + 2.00x
DEFAULT_MIN_ODDS = 1.50      # no side is ever displayed below this
DEFAULT_MARGIN = 0.50        # combined odds = FAIR_COMBINED - margin = 3.50x
MAX_POOL = 10 ** 12
MIN_BET = 100_000            # smallest single bet, in HCG
MAX_BET = 1_000_000          # largest bet; each member gets one bet per match
LIQUIDITY = 3_000_000        # virtual HCG added to each side when working out odds. It is NOT real money and is never
                             # paid out; it makes every bet (even the 100k minimum) nudge the odds instead of slamming
                             # them into the 1.50x / 2.00x limits. Bigger = slower moves, smaller = bigger moves.
STATUS_ICON = {"open": "🟢", "closed": "🟠", "settled": "🔵", "void": "⚪"}


def combined_for(margin):
    return FAIR_COMBINED - margin


def compute_odds(pool_a, pool_b, min_odds=DEFAULT_MIN_ODDS, margin=DEFAULT_MARGIN, liquidity=LIQUIDITY):
    """(odds_a, odds_b) from the pool totals, rounded as shown.

    The two always add up to 4.00 - margin (3.50x by default): odds_b = 3.50 - odds_a. Equal or empty pools give
    1.75x each. The bigger pool gets the shorter odds, never below min_odds, so money on one side only gives
    1.50x for that side and 2.00x for the other."""
    pool_a, pool_b = max(0, int(pool_a)) + liquidity, max(0, int(pool_b)) + liquidity
    combined = round(combined_for(margin), 2)
    if min_odds * 2 > combined:                       # an impossible setting must not break the maths
        min_odds = combined / 2
    total = pool_a + pool_b
    odds_a = combined / 2 if total <= 0 else combined * pool_b / total
    odds_a = round_odds(min(max(odds_a, min_odds), combined - min_odds))
    return odds_a, round_odds(combined - odds_a)


def cover_odds(odds_a, odds_b, real_a, real_b):
    """Cap each side's odds so its winners can never be paid more than ALL the real HCG staked on the match.

    real_a / real_b are real bets only (no staff seed, no virtual liquidity). A side's odds are limited to
    (total staked) / (staked on that side), rounded DOWN to 2 decimals, and never below 1.00x (stake back). The odds
    shown are therefore the odds paid, and the server can never lose. A side with no bets is not capped."""
    total = max(0, int(real_a)) + max(0, int(real_b))
    shown = []
    for odds, side in ((odds_a, real_a), (odds_b, real_b)):
        side = max(0, int(side))
        if side > 0:
            odds = min(odds, max(1.0, (total * 100 // side) / 100))
        shown.append(round_odds(odds))
    return shown[0], shown[1]


def pool_shares(pool_a, pool_b):
    total = max(0, int(pool_a)) + max(0, int(pool_b))
    if total <= 0:
        return 50.0, 50.0
    share = pool_a / total * 100
    return share, 100 - share


def fmt_odds(value):
    return format(value, ".2f") + "x"


def round_odds(value):
    """The odds exactly as they are shown, so shown odds x stake always equals the shown return."""
    return float(format(value, ".2f"))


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




# ---- member betting in HCG ----------------------------------------------------------------------------------
BET_ICON = {"pending": "⏳", "accepted": "✅", "declined": "❌", "won": "🏆", "lost": "💔", "refunded": "↩️", "cancelled": "🚫"}
BET_CUSTOM_ID = "ktbet"          # staff buttons: ktbet:accept:<bet id> / ktbet:decline:<bet id>
STAFF_COMMAND = "betreview"      # whitelist this name (+whitelist @Role betreview) to let people accept or decline


def hcg(value):
    return format(int(value), ",") + " HCG"


def signed_hcg(value):
    value = int(value)
    return ("+" if value > 0 else "−" if value < 0 else "") + format(abs(value), ",") + " HCG"


def clean_odds(text):
    """'1.5', '1.50x', ' 2 ' -> '1.50' / '2.00' (a string for the announcement), else None."""
    text = (text or "").strip().lower().rstrip("x").strip()
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or not (1.01 <= value <= 100):
        return None
    return format(value, ".2f")


def payout_for(stake, odds):
    """Whole HCG returned (stake included) for a winning bet, using the odds as shown, rounded half up."""
    cents = int(round(round_odds(odds) * 100))
    return (int(stake) * cents + 50) // 100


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
        if self.message is not None:
            self.cog._menus.pop(self.message.id, None)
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
    """Two buttons (one per team) with the odds a bet would get, plus refresh and back."""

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
        self.amount = discord.ui.TextInput(label="HCG to bet (100k to 1m)", placeholder="e.g. 100k, 500,000 or 1m",
                                           min_length=1, max_length=12)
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
        if self.is_finished():                      # a double click must not place two bets
            return
        self.stop()
        await self.cog.bet_submit(interaction, self.match_id, self.team, self.stake)

    async def _cancel(self, interaction):
        self.cog._swap_menu(interaction.message)
        self.stop()
        await interaction.response.edit_message(content="Bet cancelled.", embed=None, view=None)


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
        self._menus = {}          # message id -> the +bet menu currently on it
        self._dm_locks = {}       # match id -> lock, so DM edits can't overtake each other
        self._setup_database()

    def _setup_database(self):
        conn = sqlite3.connect(DB_PATH)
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

    def _find_team(self, guild_id, query):
        """One of this server's approved teams: exact name, then start of the name, then part of it."""
        wanted = (query or "").strip().casefold()
        if not wanted:
            return {"status": "not_found"}
        try:
            with contextlib.closing(sqlite3.connect("file:" + TEAM_DB_PATH + "?mode=ro", uri=True, timeout=10)) as conn:
                names = [r[0] for r in conn.execute(
                    "SELECT name FROM registered_teams WHERE guild_id=? AND status='approved' "
                    "ORDER BY LENGTH(name), name COLLATE NOCASE", (int(guild_id),))]
        except sqlite3.Error as exc:
            print(f"[betting] could not read approved teams: {type(exc).__name__}: {exc}", flush=True)
            return {"status": "not_found"}
        for test in (lambda n: n == wanted, lambda n: n.startswith(wanted), lambda n: wanted in n):
            hits = [n for n in names if test(n.casefold())]
            if len(hits) == 1:
                return {"status": "found", "team_name": hits[0]}
            if hits:
                return {"status": "multiple", "matches": hits}
        return {"status": "not_found"}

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
            odds1, odds2 = clean_odds(odds1), clean_odds(odds2)
            if odds1 is None or odds2 is None:
                await ctx.reply(f"❌ Match **{index}**: odds must be numbers between 1.01 and 100, like `1.50`.",
                                mention_author=False)
                return

            team1 = self._find_team(ctx.guild.id, team1_query)
            if team1["status"] != "found":
                await self._send_team_error(ctx, index, team1_query, team1)
                return

            team2 = self._find_team(ctx.guild.id, team2_query)
            if team2["status"] != "found":
                await self._send_team_error(ctx, index, team2_query, team2)
                return

            matches.append((team1, odds1, team2, odds2))

        # EXACT STYLE BASED ON YOUR FORMAT
        output = (
            f"# {HEADER_EMOJI} `{self._brand(ctx)} - BETTING [ROUND {round_number}]` "
            f"{HEADER_EMOJI}\n\n"
            f"{LINE}\n"
        )

        for number, (team1, odds1, team2, odds2) in enumerate(matches, start=1):
            output += (
                f"\n"
                f"### {number}. {team1['team_name'].upper()} {VS_EMOJI} {team2['team_name'].upper()}\n\n"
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


    # ------------------------------------------------------------------ odds: storage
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
            "final_pool_a": "INTEGER", "final_pool_b": "INTEGER", "final_odds_a": "REAL", "final_odds_b": "REAL",
            "number": "INTEGER"})
        # The number members and staff see. It starts equal to the internal id and staff can change it.
        conn.execute("UPDATE odds_sim_matches SET number=id WHERE number IS NULL")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_odds_match_number ON odds_sim_matches(guild_id, number) "
                     "WHERE deleted_at IS NULL")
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
        self._add_columns(conn, "odds_bets", {"dm_channel_id": "INTEGER", "dm_message_id": "INTEGER", "dm_state": "TEXT"})
        conn.execute("CREATE INDEX IF NOT EXISTS idx_odds_bets_match ON odds_bets(match_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_odds_bets_user ON odds_bets(guild_id, user_id, id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bet_config (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER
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
        """The odds shown AND paid: the market odds, capped so winners are always covered by the real stakes."""
        min_odds, margin = self._config(conn, row["guild_id"])
        pool_a, pool_b = self._live_pools(conn, row)
        real_a, real_b = self._real_stakes(conn, row)
        odds_a, odds_b = compute_odds(pool_a, pool_b, min_odds, margin)
        return cover_odds(odds_a, odds_b, real_a, real_b)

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

    def _number_of(self, internal_id):
        """The match number shown to people for an internal match id (falls back to the id)."""
        try:
            with self._db() as conn:
                row = conn.execute("SELECT number FROM odds_sim_matches WHERE id=?", (int(internal_id),)).fetchone()
            return row["number"] if row and row["number"] is not None else internal_id
        except Exception:
            return internal_id

    def _fetch_number(self, conn, guild_id, number):
        if number is None:
            return None
        return conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND number=? AND deleted_at IS NULL",
                            (int(guild_id), int(number))).fetchone()

    @staticmethod
    def _parse_id(text):
        text = str(text or "").strip().lstrip("#")
        return int(text) if text.isdigit() and len(text) < 12 else None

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

    # ------------------------------------------------------------------ odds: embeds
    def _brand(self, source):
        """The server's own brand (never a hardcoded name). `source` is a ctx, a guild or a match row."""
        from .brand import display_brand
        guild = getattr(source, "guild", None)
        if guild is None and hasattr(source, "keys") and "guild_id" in source.keys():
            guild = self.bot.get_guild(int(source["guild_id"]))
        if guild is None and hasattr(source, "name") and hasattr(source, "id"):
            guild = source
        return str(display_brand(guild)).upper() if guild is not None else "GOOGLI MANAGER"

    def _match_embed(self, conn, row, title=None, note=None):
        min_odds, margin = self._config(conn, row["guild_id"])
        settled = row["status"] == "settled"
        if settled and row["final_odds_a"] is not None:
            pool_a, pool_b = row["final_pool_a"], row["final_pool_b"]
            odds_a, odds_b = row["final_odds_a"], row["final_odds_b"]
        else:
            pool_a, pool_b = self._live_pools(conn, row)
            odds_a, odds_b = self._odds_for(conn, row)
        share_a, share_b = pool_shares(pool_a, pool_b)
        colour = {"open": 0x2ECC71, "closed": 0xE67E22, "settled": 0x3498DB}.get(row["status"], 0x95A5A6)
        embed = discord.Embed(
            title=(title or "") + f"{self._brand(row)} • MATCH #{row['number']}",
            description=(f"**{row['team_a']}**  {VS_EMOJI}  **{row['team_b']}**\n"
                         f"{STATUS_ICON.get(row['status'], '')} **{row['status'].upper()}**"
                         + (("\n" + note) if note else "")),
            color=colour)
        for team, pool, odds, share in ((row["team_a"], pool_a, odds_a, share_a), (row["team_b"], pool_b, odds_b, share_b)):
            mark = "  🏆" if settled and row["winner"] == team else ""
            embed.add_field(
                name=f"{team}{mark}",
                value=f"Odds **{fmt_odds(odds)}**\nPool **{hcg(pool)}**\nShare **{share:.1f}%**",
                inline=True)
        embed.add_field(
            name="Market",
            value=(f"Combined **{fmt_odds(odds_a + odds_b)}**  •  Margin **{margin:.2f}x**  •  "
                   f"Minimum **{fmt_odds(min_odds)}**\nPool total **{hcg(pool_a + pool_b)}**\n"
                   "A side's odds are capped so winners can always be paid from the HCG staked."),
            inline=False)
        bets = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(stake),0) AS total FROM odds_bets WHERE match_id=? "
                            "AND status IN ('accepted','won','lost')", (row["id"],)).fetchone()
        waiting = conn.execute("SELECT COUNT(*) AS n FROM odds_bets WHERE match_id=? AND status='pending'", (row["id"],)).fetchone()["n"]
        if bets["n"] or waiting:
            embed.add_field(name="Bets", inline=False, value=(
                f"**{bets['n']}** accepted • **{hcg(bets['total'])}** staked" + (f" • **{waiting}** waiting for staff" if waiting else "")))
        if row["status"] in ("open", "closed"):
            result_a, result_b, total = self._exposure(conn, row)
            if total:
                embed.add_field(name="Server result if…", value=self._exposure_text(row, result_a, result_b), inline=False)
        if settled:
            embed.add_field(
                name="Result",
                value=(f"Official winner: **{row['winner']}**\nOdds just before settlement: "
                       f"**{row['team_a']} {fmt_odds(odds_a)}** • **{row['team_b']} {fmt_odds(odds_b)}**\n"
                       + ("Bet results are below." if bets["n"] else "No bets were placed on this match.")),
                inline=False)
        return embed

    async def _reply_embed(self, ctx, embed):
        await ctx.reply(embed=embed, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    async def _need_match(self, ctx, conn, raw_id, usage):
        """The match, or None after telling the user what was wrong."""
        match_id = self._parse_id(raw_id)
        if match_id is None:
            await ctx.reply("Usage: " + usage, mention_author=False)
            return None
        row = self._fetch_number(conn, ctx.guild.id, match_id)
        if row is None:
            await ctx.reply(f"Match **#{match_id}** was not found in this server.", mention_author=False)
        return row

    # ------------------------------------------------------------------ odds: staff commands
    @commands.command(name="oddscreate", aliases=["oddsnew"])
    @commands.guild_only()
    async def oddscreate(self, ctx, *, teams=None):
        """Create a match: +oddscreate [number] Team A | Team B  (the number is optional and can be changed later)"""
        if not await self._allowed(ctx, "oddscreate"):
            return
        usage = "+oddscreate [number] Team A | Team B   e.g. `+oddscreate 12 Titans | Strikers`"
        text = (teams or "").strip()
        wanted = None
        lead = re.match(r"^#?(\d{1,9})\s+(.+\|.+)$", text, re.S)
        if lead:
            wanted, text = int(lead.group(1)), lead.group(2)
        parts = [x.strip() for x in text.split("|")]
        if len(parts) != 2 or not all(parts):
            return await ctx.reply("Usage: " + usage, mention_author=False)
        if wanted is not None and wanted < 1:
            return await ctx.reply("The match number must be 1 or higher.", mention_author=False)
        names = []
        for query in parts:
            result = self._find_team(ctx.guild.id, query)
            if result["status"] != "found":
                return await self._send_team_error(ctx, wanted or 1, query, result)
            names.append(result["team_name"])
        if names[0].casefold() == names[1].casefold():
            return await ctx.reply("Choose two different teams.", mention_author=False)
        with self._db() as conn:
            if wanted is None:
                wanted = conn.execute("SELECT COALESCE(MAX(number),0)+1 AS n FROM odds_sim_matches WHERE guild_id=?",
                                      (ctx.guild.id,)).fetchone()["n"]
            elif self._fetch_number(conn, ctx.guild.id, wanted) is not None:
                return await ctx.reply(f"Match number **#{wanted}** is already used in this server. Pick another number, "
                                       "or change that match first with `+oddsnumber`.", mention_author=False)
            cur = conn.execute(
                "INSERT INTO odds_sim_matches(guild_id,team_a,team_b,created_by,created_at,updated_at,number) "
                "VALUES(?,?,?,?,strftime('%s','now'),strftime('%s','now'),?)",
                (ctx.guild.id, names[0], names[1], ctx.author.id, wanted))
            row = self._fetch(conn, ctx.guild.id, cur.lastrowid)
            self._snapshot(conn, row, "CREATED", ctx.author.id)
            embed = self._match_embed(conn, row, title="🆕 ")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsnumber", aliases=["oddsrenumber", "oddsrenum", "oddssetnumber"])
    @commands.guild_only()
    async def oddsnumber(self, ctx, old_number=None, new_number=None):
        """Change a match's number: +oddsnumber <current number> <new number>"""
        if not await self._allowed(ctx, "oddsnumber"):
            return
        usage = "+oddsnumber <current number> <new number>   e.g. `+oddsnumber 3 12`"
        with self._db() as conn:
            row = await self._need_match(ctx, conn, old_number, usage)
            if row is None:
                return
            new = self._parse_id(new_number)
            if new is None or new < 1:
                return await ctx.reply("Give the new number as a whole number, 1 or higher.\nUsage: " + usage,
                                       mention_author=False)
            if new == row["number"]:
                return await ctx.reply(f"Match is already **#{new}**.", mention_author=False)
            if self._fetch_number(conn, ctx.guild.id, new) is not None:
                return await ctx.reply(f"Match number **#{new}** is already used in this server. Pick a free number.",
                                       mention_author=False)
            conn.execute("UPDATE odds_sim_matches SET number=?, updated_at=strftime('%s','now') WHERE id=?", (new, row["id"]))
            old = row["number"]
            internal = row["id"]
            row = self._fetch(conn, ctx.guild.id, internal)
            embed = self._match_embed(conn, row, title="🔢 ", note=f"Number changed from **#{old}** to **#{new}**.")
        await self._reply_embed(ctx, embed)
        try:
            await self._odds_changed(ctx.guild, internal)       # staff cards and DMs show the new number
        except Exception as exc:
            print(f"[betting] refresh after renumber failed: {type(exc).__name__}: {exc}", flush=True)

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
                return await ctx.reply(f"Match #{row['number']} is **{row['status'].upper()}**. "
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
            embed.insert_field_at(0, name="Previous → updated odds", inline=False, value=(
                f"**{row['team_a']}**: {fmt_odds(before[0])} → **{fmt_odds(after[0])}**\n"
                f"**{row['team_b']}**: {fmt_odds(before[1])} → **{fmt_odds(after[1])}**"))
            embed.insert_field_at(1, name="Pool distribution", inline=False, value=(
                f"{row['team_a']} **{share[0]:.1f}%** (was {before_share[0]:.1f}%)  •  "
                f"{row['team_b']} **{share[1]:.1f}%** (was {before_share[1]:.1f}%)"))
            match_id = row["id"]
        await self._reply_embed(ctx, embed)
        await self._odds_changed(ctx.guild, match_id)

    @commands.command(name="oddsclose")
    @commands.guild_only()
    async def oddsclose(self, ctx, match_id=None):
        """Close a match (no more bets, pool changes or picks)."""
        await self._set_state(ctx, match_id, "oddsclose", "closed")

    @commands.command(name="oddsreopen", aliases=["oddsopen"])
    @commands.guild_only()
    async def oddsreopen(self, ctx, match_id=None):
        """Reopen a closed or voided match. On a settled one it undoes the result and leaves betting closed."""
        await self._set_state(ctx, match_id, "oddsreopen", "open")

    async def _set_state(self, ctx, match_id, command, target):
        if not await self._allowed(ctx, command):
            return
        usage = "+" + command + " <match#>"
        take_back, note = {}, None
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] == target:
                return await ctx.reply(f"Match #{row['number']} is already **{target.upper()}**.", mention_author=False)
            if target == "closed" and row["status"] in ("settled", "void"):
                return await ctx.reply(f"A {row['status']} match cannot be closed. Reopen it first if that was a mistake.",
                                       mention_author=False)
            if target == "closed":
                conn.execute("UPDATE odds_sim_matches SET status='closed', closed_at=strftime('%s','now'), "
                             "updated_at=strftime('%s','now') WHERE guild_id=? AND id=?", (ctx.guild.id, row["id"]))
                event = "CLOSED"
            else:
                new_status = "open"
                if row["status"] == "settled":
                    take_back = self._reverse_settlement(conn, row)
                    new_status = "closed"       # the result is known, so betting must stay shut
                    note = "Result undone; betting stays closed. Use `+setwinner` with the correct team."
                conn.execute("UPDATE odds_sim_matches SET status=?, winner=NULL, settled_at=NULL, "
                             "final_pool_a=NULL, final_pool_b=NULL, final_odds_a=NULL, final_odds_b=NULL, "
                             "updated_at=strftime('%s','now') WHERE guild_id=? AND id=?", (new_status, ctx.guild.id, row["id"]))
                event = "REOPENED"
            row = self._fetch(conn, ctx.guild.id, row["id"])
            self._snapshot(conn, row, event, ctx.author.id)
            embed = self._match_embed(conn, row, title="🔒 " if row["status"] == "closed" else "🔓 ", note=note)
            match_id = row["id"]
        await self._reply_embed(ctx, embed)
        if take_back:
            await self._send_lines(ctx, "⚠️ Result undone. If these winnings were already paid, collect them back:",
                                   [f"<@{u}> **{hcg(n)}**" for u, n in take_back.items()])
        await self._odds_changed(ctx.guild, match_id)

    @commands.command(name="oddsresult", aliases=["oddssettle", "setwinner"])
    @commands.guild_only()
    async def oddsresult(self, ctx, match_id=None, *, winner=None):
        """Settle a match with the official winner: +setwinner <match#> <team>"""
        if not await self._allowed(ctx, "oddsresult"):
            return
        usage = "+oddsresult <match#> <winning team>"
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] == "settled":
                return await ctx.reply(f"Match #{row['number']} is already settled (winner: **{row['winner']}**). "
                                       "Use `+oddsreopen` first to change it.", mention_author=False)
            chosen = self._pick_team(row, winner)
            if chosen is None:
                return await ctx.reply(f"Winner must be **{row['team_a']}** or **{row['team_b']}**.\nUsage: " + usage,
                                       mention_author=False)
            # FIX: waiting bets are cancelled first, so the final odds (and every payout) come only from reviewed bets
            conn.execute("UPDATE odds_bets SET status='cancelled', handled_at=strftime('%s','now') "
                         "WHERE match_id=? AND status='pending'", (row["id"],))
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
            if picks["n"]:
                embed.add_field(name="Predictions", inline=False,
                                value=f"**{int(picks['ok'])}** of **{int(picks['n'])}** picks were correct.")
            summary = self._bets_summary(conn, row)
            has_bets = bool(conn.execute("SELECT 1 FROM odds_bets WHERE match_id=? LIMIT 1", (row["id"],)).fetchone())
            bet_channel = self._bet_channel_id(conn, ctx.guild.id)
            match_id = row["id"]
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
        await self._odds_changed(ctx.guild, match_id)

    @staticmethod
    def _team_code(name):
        """HV for High Voltages, DE for Destiny: initials of a long name, first two letters of a short one."""
        words = [w for w in re.split(r"[^A-Za-z0-9]+", str(name)) if w]
        if len(words) >= 2:
            return "".join(w[0] for w in words[:3]).upper()
        return (words[0][:2] if words else "??").upper()

    @staticmethod
    def _k(value):
        """167000 -> 167K, 242150 -> 242.15K, 1500000 -> 1.5M."""
        value = int(value)
        if abs(value) >= 1_000_000:
            return f"{value / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
        if abs(value) >= 1000:
            return f"{value / 1000:.2f}".rstrip("0").rstrip(".") + "K"
        return str(value)

    @commands.command(name="winners", aliases=["betwinners", "paylist", "betpayouts", "winnerslist"])
    @commands.guild_only()
    async def winners(self, ctx, match_id=None):
        """Post the winners list of a settled match, ready to pay: +winners [match#]"""
        if not await self._allowed(ctx, "winners"):
            return
        with self._db() as conn:
            if match_id is None:
                row = conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL AND "
                                   "status='settled' ORDER BY id DESC LIMIT 1", (ctx.guild.id,)).fetchone()
                if row is None:
                    return await ctx.reply("No settled match yet. Settle one with `+setwinner <match#> <team>` first.",
                                           mention_author=False)
            else:
                row = await self._need_match(ctx, conn, match_id, "+winners [match#]")
                if row is None:
                    return
            if row["status"] != "settled":
                return await ctx.reply(f"Match **#{row['number']}** is not settled yet. Use `+setwinner "
                                       f"{row['number']} <team>` first.", mention_author=False)
            bets = conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('won','lost') ORDER BY id",
                                (row["id"],)).fetchall()
            row = dict(row)
        if not bets:
            return await ctx.reply(f"Match **#{row['number']}** had no accepted bets.", mention_author=False)
        code = {row["team_a"]: self._team_code(row["team_a"]), row["team_b"]: self._team_code(row["team_b"])}
        if code[row["team_a"]] == code[row["team_b"]]:
            code = {row["team_a"]: row["team_a"][:3].upper(), row["team_b"]: row["team_b"][:3].upper()}
        arrow = "<a:arrow_arrow:1565966619291811984>"
        won = [b for b in bets if b["status"] == "won"]
        lost = [b for b in bets if b["status"] == "lost"]
        staked = sum(b["stake"] for b in bets)
        paid = sum(b["payout"] for b in won)
        winner = row["winner"]
        header = (f"{VS_EMOJI} **{self._brand(ctx)} • MATCH #{row['number']}** {VS_EMOJI}\n"
                  f"**{row['team_a']}** ({code[row['team_a']]}) vs **{row['team_b']}** ({code[row['team_b']]})\n"
                  f"🏆 Winner: **{winner}** ({code.get(winner, '')})\n"
                  f"📊 Final odds: **{code[row['team_a']]} {fmt_odds(row['final_odds_a'])}** • "
                  f"**{code[row['team_b']]} {fmt_odds(row['final_odds_b'])}**\n"
                  f"💰 Bets **{len(bets)}** • staked **{self._k(staked)}** • to pay **{self._k(paid)}**\n")
        users = discord.AllowedMentions(users=True, roles=False, everyone=False)
        quiet = discord.AllowedMentions.none()

        async def send(text, mentions):
            await ctx.send(text, allowed_mentions=mentions)

        async def send_blocks(first, blocks, mentions):
            message = first
            for block in blocks:
                if len(message) + len(block) + 1 > 1900:
                    await send(message, mentions)
                    message = ""
                message += ("\n" if message else "") + block
            if message.strip():
                await send(message, mentions)

        blocks = [f"{i}. <@{b['user_id']}> betted {self._k(b['stake'])} on **{code.get(b['team'], b['team'])}**\n"
                  f"{arrow} WON **__{self._k(b['payout'])}__**\n" for i, b in enumerate(won, 1)]
        if blocks:
            await send_blocks(header + "\n**✅ WINNERS (to pay)**\n", blocks, users)
        else:
            await send(header + "\nNobody won this match.", quiet)
        if lost:
            blocks = [f"{i}. <@{b['user_id']}> betted {self._k(b['stake'])} on **{code.get(b['team'], b['team'])}**\n"
                      f"{arrow} LOST **__{self._k(b['stake'])}__**\n" for i, b in enumerate(lost, 1)]
            await send_blocks("**❌ LOST**\n", blocks, quiet)

    @commands.command(name="oddsdelete")
    @commands.guild_only()
    async def oddsdelete(self, ctx, match_id=None):
        """Delete a match (it disappears from every list; the rows stay in the database)."""
        if not await self._allowed(ctx, "oddsdelete"):
            return
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+oddsdelete <match#>")
            if row is None:
                return
            to_return, cancelled = self._refund_match(conn, row)
            self._snapshot(conn, row, "DELETED", ctx.author.id)
            conn.execute("UPDATE odds_sim_matches SET deleted_at=strftime('%s','now') WHERE guild_id=? AND id=?",
                         (ctx.guild.id, row["id"]))
        await self._send_refunds(ctx, f"🗑️ Deleted match **#{row['number']}** ({row['team_a']} vs {row['team_b']}).",
                                 to_return, cancelled)
        await self._odds_changed(ctx.guild, row["id"])

    @commands.command(name="oddsdeleteall", aliases=["betresetall"])
    @commands.guild_only()
    async def oddsdeleteall(self, ctx, *flags):
        """Staff: delete EVERY match and bet on this server.
        +oddsdeleteall (preview only) • +oddsdeleteall confirm • +oddsdeleteall confirm purge (erase from the database)"""
        if not await self._allowed(ctx, "oddsdeleteall"):
            return
        words = {str(w).casefold() for w in flags}
        confirm, purge = "confirm" in words, "purge" in words
        gid = ctx.guild.id
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL ORDER BY id", (gid,)).fetchall()
            if not rows and not (confirm and purge):
                return await ctx.reply("There are no matches to delete.", mention_author=False)
            waiting = conn.execute(
                "SELECT COALESCE(SUM(b.status='pending'),0) AS n_wait, COALESCE(SUM(b.status='accepted'),0) AS n_acc, "
                "COALESCE(SUM(CASE WHEN b.status='accepted' THEN b.stake END),0) AS back "
                "FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                "WHERE m.guild_id=? AND m.deleted_at IS NULL AND b.status IN ('pending','accepted')", (gid,)).fetchone()
            owed = conn.execute(
                "SELECT COALESCE(SUM(b.payout),0) AS owed, COUNT(*) AS n FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                "WHERE m.guild_id=? AND m.deleted_at IS NULL AND b.status='won'", (gid,)).fetchone()
        if not confirm:
            return await ctx.reply(
                f"⚠️ **This would delete {len(rows)} match(es)** on this server.\n"
                f"• Unsettled bets: **{int(waiting['n_acc'])}** accepted (**{hcg(waiting['back'])}** to give back) and "
                f"**{int(waiting['n_wait'])}** waiting (cancelled).\n"
                f"• Settled matches: **{int(owed['n'])}** winning bet(s) worth **{hcg(owed['owed'])}** will disappear from "
                "`+mybets`, `+betboard` and the summaries. **Pay winners first.**\n"
                "• Bettors' DMs are edited to show the refund / cancellation.\n\n"
                "Run `+oddsdeleteall confirm` to delete (data stays in the database), or "
                "`+oddsdeleteall confirm purge` to erase everything permanently (cannot be undone).",
                mention_author=False)
        to_return, cancelled = {}, 0
        with self._db() as conn:
            for row in rows:
                part, count = self._refund_match(conn, row)
                cancelled += count
                for user_id, amount in part.items():
                    to_return[user_id] = to_return.get(user_id, 0) + amount
                conn.execute("UPDATE odds_sim_matches SET deleted_at=strftime('%s','now') WHERE guild_id=? AND id=?", (gid, row["id"]))
        await self._send_refunds(ctx, f"🗑️ Deleted **{len(rows)}** match(es).", to_return, cancelled)
        for row in rows:                               # bettors' DMs now show REFUNDED / CANCELLED
            try:
                await self._odds_changed(ctx.guild, row["id"])
            except Exception as exc:
                print(f"[betting] refresh after delete-all failed for match #{row['number']}: {type(exc).__name__}: {exc}", flush=True)
        if purge:
            with self._db() as conn:
                for table in ("odds_bets", "odds_sim_snapshots", "odds_sim_picks", "odds_sim_matches"):
                    conn.execute("DELETE FROM " + table + " WHERE guild_id=?", (gid,))
            await ctx.send("🧹 Purged: every match, bet, pick and odds snapshot for this server was erased from the database.",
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
                    return await ctx.reply("Usage: +oddsconfig min 1.5  /  +oddsconfig margin 0.5  /  +oddsconfig reset",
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
                return await ctx.reply("Usage: +oddsconfig min 1.5  /  +oddsconfig margin 0.5  /  +oddsconfig reset",
                                       mention_author=False)
        embed = discord.Embed(title=f"{self._brand(ctx)} • ODDS ENGINE", color=0x9B59B6, description=(
            f"Minimum displayed odds **{fmt_odds(min_odds)}**\nMargin **{margin:.2f}x**\n"
            f"Combined odds target **{fmt_odds(combined_for(margin))}**  (= {FAIR_COMBINED:.2f} − margin)\n"
            f"Each side stays between **{fmt_odds(min_odds)}** and **{fmt_odds(combined_for(margin) - min_odds)}**."))
        await self._reply_embed(ctx, embed)
        if word:                                      # settings changed, so live odds may have moved
            with self._db() as conn:
                ids = [r["match_id"] for r in conn.execute(
                    "SELECT DISTINCT match_id FROM odds_bets WHERE guild_id=? AND status IN ('pending','accepted')",
                    (ctx.guild.id,))]
            for match_id in ids:
                await self._odds_changed(ctx.guild, match_id)

    # ------------------------------------------------------------------ odds: everyone
    @commands.command(name="oddsview", aliases=["oddsmatch"])
    @commands.guild_only()
    async def oddsview(self, ctx, match_id=None):
        """Show a match (the latest one when no number is given)."""
        with self._db() as conn:
            if match_id is None:
                row = conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL "
                                   "ORDER BY id DESC LIMIT 1", (ctx.guild.id,)).fetchone()
                if row is None:
                    return await ctx.reply("No matches yet. Staff can create one with `+oddscreate`.", mention_author=False)
            else:
                row = await self._need_match(ctx, conn, match_id, "+oddsview [match#]")
                if row is None:
                    return
            embed = self._match_embed(conn, row)
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddslist", aliases=["oddsmatches"])
    @commands.guild_only()
    async def oddslist(self, ctx, status=None):
        """List matches: +oddslist [open|closed|settled]"""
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
                lines.append(f"{STATUS_ICON.get(row['status'], '')} **#{row['number']}** {row['team_a']} vs {row['team_b']} • "
                             f"{fmt_odds(odds_a)} / {fmt_odds(odds_b)}{tail}")
        embed = discord.Embed(title=f"{self._brand(ctx)} • MATCHES", color=0x9B59B6,
                              description="\n".join(lines) or "No matches found.")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddshistory", aliases=["oddsgraph", "oddsmoves"])
    @commands.guild_only()
    async def oddshistory(self, ctx, match_id=None):
        """Odds movement for one match: table of snapshots and a small graph."""
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+oddshistory <match#>")
            if row is None:
                return
            snaps = conn.execute("SELECT * FROM odds_sim_snapshots WHERE match_id=? ORDER BY id", (row["id"],)).fetchall()
        lines = ["#  EVENT     POOL A      POOL B     ODDS A  ODDS B  A%"]
        for i, s in enumerate(snaps[-14:], start=max(1, len(snaps) - 13)):
            share = pool_shares(s["pool_a"], s["pool_b"])[0]
            lines.append(f"{i:<2} {s['event']:<9} {s['pool_a']:>10,} {s['pool_b']:>11,}  {s['odds_a']:>5.2f}x  {s['odds_b']:>5.2f}x {share:>4.0f}")
        embed = discord.Embed(title=f"{self._brand(ctx)} • ODDS HISTORY • MATCH #{row['number']}", color=0x3498DB,
                              description=f"**{row['team_a']}** vs **{row['team_b']}**  •  "
                                          f"{STATUS_ICON.get(row['status'], '')} {row['status'].upper()}")
        embed.add_field(name="Snapshots", value="```\n" + "\n".join(lines)[:950] + "\n```", inline=False)
        if len(snaps) >= 2:
            a_series = [s["odds_a"] for s in snaps[-24:]]
            b_series = [s["odds_b"] for s in snaps[-24:]]
            embed.add_field(name="Odds movement", inline=False, value=(
                f"{row['team_a']}: `{spark(a_series)}` {fmt_odds(a_series[0])} → **{fmt_odds(a_series[-1])}**\n"
                f"{row['team_b']}: `{spark(b_series)}` {fmt_odds(b_series[0])} → **{fmt_odds(b_series[-1])}**"))
        embed.set_footer(text=f"{len(snaps)} snapshots stored")
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddsstats", aliases=["oddsstatistics"])
    @commands.guild_only()
    async def oddsstats(self, ctx):
        """Overall odds statistics for this server."""
        with self._db() as conn:
            gid = ctx.guild.id
            counts = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL GROUP BY status", (gid,))}
            total = sum(counts.values())
            if not total:
                return await ctx.reply("No matches yet. Staff can create one with `+oddscreate`.", mention_author=False)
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
        embed = discord.Embed(title=f"{self._brand(ctx)} • ODDS STATISTICS", color=0x9B59B6)
        embed.add_field(name="Matches", inline=True, value=(
            f"Total **{total}**\n🟢 Open **{counts.get('open', 0)}**\n🟠 Closed **{counts.get('closed', 0)}**\n"
            f"🔵 Settled **{counts.get('settled', 0)}**"))
        embed.add_field(name="Activity", inline=True, value=(
            f"Odds snapshots **{snaps:,}**\nPicks **{picks['n']:,}**\nParticipants **{picks['u']:,}**"))
        embed.add_field(name="Settled results", inline=True, value=(
            f"Favourite won **{favourites}**\nUpset (underdog won) **{upsets}**"))
        embed.add_field(name="Staff starting pools (HCG)", inline=False, value=(
            f"Average combined pool **{(pools['avg'] or 0):,.0f}**  •  Largest **{(pools['big'] or 0):,}**"
            + (f"\nBiggest odds swing: match **#{self._number_of(moved['match_id'])}** ({moved['swing']:.2f}x on one side)" if moved and moved['swing'] else "")))
        embed.add_field(name="Engine", inline=False, value=(
            f"Minimum **{fmt_odds(min_odds)}** • margin **{margin:.2f}x** • combined **{fmt_odds(combined_for(margin))}**"))
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddspick", aliases=["oddsguess"])
    @commands.guild_only()
    async def oddspick(self, ctx, match_id=None, *, team=None):
        """Predict a winner: +oddspick <match#> <team>"""
        usage = "+oddspick <match#> <team>"
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, usage)
            if row is None:
                return
            if row["status"] != "open":
                return await ctx.reply(f"Match #{row['number']} is **{row['status'].upper()}**, so picks are locked.", mention_author=False)
            chosen = self._pick_team(row, team)
            if chosen is None:
                return await ctx.reply(f"Pick **{row['team_a']}** or **{row['team_b']}**.\nUsage: " + usage, mention_author=False)
            conn.execute("INSERT INTO odds_sim_picks(match_id,guild_id,user_id,team,created_at) VALUES(?,?,?,?,strftime('%s','now')) "
                         "ON CONFLICT(match_id,user_id) DO UPDATE SET team=excluded.team, created_at=excluded.created_at",
                         (row["id"], ctx.guild.id, ctx.author.id, chosen))
            odds = self._odds_for(conn, row)
            odds_text = fmt_odds(odds[0] if chosen == row["team_a"] else odds[1])
        await ctx.reply(f"✅ Pick saved for match **#{row['number']}**: **{chosen}** (odds {odds_text}).",
                        mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="oddsboard", aliases=["oddsleaderboard", "oddslb"])
    @commands.guild_only()
    async def oddsboard(self, ctx):
        """Prediction accuracy leaderboard (settled matches only)."""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT p.user_id AS uid, COUNT(*) AS total, SUM(p.team = m.winner) AS correct "
                "FROM odds_sim_picks p JOIN odds_sim_matches m ON m.id = p.match_id "
                "WHERE m.guild_id=? AND m.status='settled' AND m.deleted_at IS NULL GROUP BY p.user_id", (ctx.guild.id,)).fetchall()
        if not rows:
            return await ctx.reply("No settled matches with picks yet. Use `+oddspick <match#> <team>` on an open one.",
                                   mention_author=False)
        ranked = sorted(rows, key=lambda r: (-(r["correct"] / r["total"]), -r["correct"], -r["total"], r["uid"]))[:10]
        medals = ["🥇", "🥈", "🥉"]
        lines = [f"{medals[i] if i < 3 else f'`{i + 1}.`'} <@{r['uid']}> — **{r['correct']}/{r['total']}** correct "
                 f"(**{r['correct'] / r['total'] * 100:.0f}%**)" for i, r in enumerate(ranked)]
        embed = discord.Embed(title=f"{self._brand(ctx)} • PREDICTION ACCURACY", description="\n".join(lines), color=0xF1C40F)
        await self._reply_embed(ctx, embed)

    @commands.command(name="oddshelp", aliases=["oddsguide"])
    @commands.guild_only()
    async def oddshelp(self, ctx):
        """All odds and betting commands."""
        embed = discord.Embed(title=f"{self._brand(ctx)} • ODDS & BETTING GUIDE", color=0x9B59B6, description=(
            f"**Betting** (one bet per match, {hcg(MIN_BET)} to {hcg(MAX_BET)})\n"
            "`+bet` pick a match, a team and an amount; staff accept or decline it\n"
            "`+mybets [@user]` • `+matchbets #` • `+betboard`\n"
            "`+betsummary [@user]` your totals, profit and loss • `+betsummary server` (or `+betserver`) the whole server\n"
            "Odds move as bets are accepted; you're paid at the final odds.\n\n"
            "**Matches**\n`+oddsview [#]` • `+oddslist [status]` • `+oddshistory #` • `+oddsstats`\n"
            "`+oddspick # <team>` • `+oddsboard`\n\n"
            "**Staff**\n`+setbetchannel #channel` • `+betpending`\n"
            "`+oddscreate A | B` • `+oddstest # <seedA> | <seedB>` • `+oddsclose #` • `+oddsreopen #`\n"
            "`+setwinner # <team>` • `+oddsvoid #` • `+oddsdelete #` • `+oddsdeleteall` • `+oddsconfig`\n"
            f"Accept/Decline buttons need the `{STAFF_COMMAND}` permission.\n\n"
            f"Odds are worked out from the pools (combined **{fmt_odds(combined_for(DEFAULT_MARGIN))}**, minimum **{fmt_odds(DEFAULT_MIN_ODDS)}**), "
            "then capped so winners can always be paid from the HCG staked. A heavily backed side can therefore show below the minimum."))
        await self._reply_embed(ctx, embed)

    # ------------------------------------------------------------------ bets: settings and limits
    def _bet_channel_id(self, conn, guild_id):
        row = conn.execute("SELECT channel_id FROM bet_config WHERE guild_id=?", (int(guild_id),)).fetchone()
        return row["channel_id"] if row else None

    def _real_stakes(self, conn, row):
        """Real HCG on each side: waiting, accepted, won and lost bets. No staff seed pools, no virtual liquidity."""
        sums = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN team=? THEN stake END),0) AS a, COALESCE(SUM(CASE WHEN team=? THEN stake END),0) AS b "
            "FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted','won','lost')",
            (row["team_a"], row["team_b"], row["id"])).fetchone()
        return int(sums["a"]), int(sums["b"])

    def _live_pools(self, conn, row):
        """Staff seed pools plus every bet that is waiting or accepted: the totals the odds are made from.

        FIX 1: waiting ('pending') bets used to be left out, so odds only moved after staff pressed Accept. They now
        count the moment a bet is placed. A declined bet leaves the pool again (see staff_decision)."""
        sums = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN team=? THEN stake END),0) AS a, COALESCE(SUM(CASE WHEN team=? THEN stake END),0) AS b "
            "FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted','won','lost')",
            (row["team_a"], row["team_b"], row["id"])).fetchone()
        return int(row["pool_a"]) + int(sums["a"]), int(row["pool_b"]) + int(sums["b"])

    def _exposure(self, conn, row):
        """Server result in HCG if team A wins / if team B wins, at the current odds, from real bets only
        (waiting + accepted). Positive = the server keeps HCG, negative = the server pays out more than it took in."""
        odds_a, odds_b = self._odds_for(conn, row)
        stakes = {row["team_a"]: 0, row["team_b"]: 0}
        paid = {row["team_a"]: 0, row["team_b"]: 0}
        for b in conn.execute("SELECT team, stake FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted')",
                              (row["id"],)).fetchall():
            if b["team"] in stakes:
                stakes[b["team"]] += b["stake"]
                paid[b["team"]] += payout_for(b["stake"], odds_a if b["team"] == row["team_a"] else odds_b)
        total = sum(stakes.values())
        return total - paid[row["team_a"]], total - paid[row["team_b"]], total

    @staticmethod
    def _exposure_text(row, result_a, result_b):
        def part(team, value):
            return f"{'🟢' if value >= 0 else '🔴'} If **{team}** wins: **{signed_hcg(value)}**"
        return part(row["team_a"], result_a) + "\n" + part(row["team_b"], result_b)

    def _odds_for_team(self, conn, row, team):
        odds = self._odds_for(conn, row)
        return odds[0] if team == row["team_a"] else odds[1]

    def _odds_with(self, conn, row, team, stake):
        """The odds `team` would have once a bet of `stake` on it is counted."""
        min_odds, margin = self._config(conn, row["guild_id"])
        pool_a, pool_b = self._live_pools(conn, row)
        real_a, real_b = self._real_stakes(conn, row)
        if team == row["team_a"]:
            pool_a, real_a = pool_a + stake, real_a + stake
        else:
            pool_b, real_b = pool_b + stake, real_b + stake
        odds = cover_odds(*compute_odds(pool_a, pool_b, min_odds, margin), real_a, real_b)
        return odds[0] if team == row["team_a"] else odds[1]

    @staticmethod
    def _existing_bet_error(conn, match_id, user_id):
        """Why this member can't bet on the match again, or None. Declined and refunded bets don't count."""
        bet = conn.execute("SELECT status FROM odds_bets WHERE match_id=? AND user_id=? "
                           "AND status IN ('pending','accepted','won','lost') LIMIT 1", (match_id, int(user_id))).fetchone()
        if bet is None:
            return None
        state = "is waiting for staff" if bet["status"] == "pending" else "is already placed"
        shown = conn.execute("SELECT number FROM odds_sim_matches WHERE id=?", (int(match_id),)).fetchone()
        number = shown["number"] if shown and shown["number"] is not None else match_id
        return f"Your bet on match #{number} {state}. You can only bet once on a match."

    def _check_stake(self, conn, row, user_id, stake):
        """An error message, or None when this stake is allowed."""
        if row["status"] != "open":
            return f"Match #{row['number']} is **{row['status'].upper()}**, so betting is closed."
        again = self._existing_bet_error(conn, row["id"], user_id)
        if again:
            return again
        if stake is None or stake <= 0:
            return "Enter an amount in HCG, for example `100k`, `500,000` or `1m`."
        if stake < MIN_BET:
            return f"The minimum bet is **{hcg(MIN_BET)}**."
        if stake > MAX_BET:
            return f"The maximum bet is **{hcg(MAX_BET)}**."
        return None

    # ------------------------------------------------------------------ bets: embeds
    def _member_odds(self, conn, row):
        """(odds_a, odds_b, real_a, real_b) as members see them in +bet.

        Until somebody has bet, a winner could only be paid their own stake back, so both sides show 1.00x
        (the odds a first bettor really gets) instead of the market's 1.75x. Odds rise as bets arrive on the other side."""
        real_a, real_b = self._real_stakes(conn, row)
        if real_a + real_b <= 0:
            return 1.0, 1.0, 0, 0
        odds_a, odds_b = self._odds_for(conn, row)
        return odds_a, odds_b, real_a, real_b

    def _bet_match_embed(self, conn, row):
        odds_a, odds_b, real_a, real_b = self._member_odds(conn, row)
        embed = discord.Embed(title=f"🎟️ {self._brand(row)} • MATCH #{row['number']}", color=0x2ECC71,
                              description=f"**{row['team_a']}**  {VS_EMOJI}  **{row['team_b']}**")
        for team, odds, real in ((row["team_a"], odds_a, real_a), (row["team_b"], odds_b, real_b)):
            note = " *(no one has bet yet)*" if real_a + real_b == 0 else " *(no bets on this side yet)*" if real == 0 else ""
            embed.add_field(name=team, value=f"Odds now **{fmt_odds(odds)}**{note}\nPool **{hcg(real)}**", inline=True)
        count = conn.execute("SELECT COUNT(*) AS n FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted')",
                             (row["id"],)).fetchone()["n"]
        embed.add_field(name="Total pool", inline=True, value=f"**{hcg(real_a + real_b)}**\n{count} bet{'s' if count != 1 else ''}")
        rules = ("Odds move as others bet. You're paid at the **final** odds."
                 if real_a + real_b else
                 "No bets yet, so odds start at **1.00x** and rise as bets come in on the other side. You're paid at the **final** odds.")
        embed.add_field(name="Your bet", inline=False, value=(
            f"**{hcg(MIN_BET)}** to **{hcg(MAX_BET)}** • one bet per match\n" + rules))
        return embed

    def _staff_embed(self, conn, bet, row):
        user_mention = "<@" + str(bet["user_id"]) + ">"
        colour = {"pending": 0xF1C40F, "accepted": 0x2ECC71, "declined": 0xE74C3C, "won": 0x3498DB}.get(bet["status"], 0x95A5A6)
        embed = discord.Embed(
            title=f"{self._brand(row)} • BET #{bet['id']} • {BET_ICON.get(bet['status'], '')} {bet['status'].upper()}",
            color=colour,
            description=(f"{user_mention} bet on **{bet['team']}**\n"
                         f"Match **#{row['number']}**: {row['team_a']}  {VS_EMOJI}  {row['team_b']}"))
        embed.add_field(name="Stake", value=f"**{hcg(bet['stake'])}**", inline=True)
        if bet["status"] == "pending":
            odds = self._odds_for_team(conn, row, bet["team"])      # this bet is already counted in the pool
            embed.add_field(name="Odds now", value=f"**{fmt_odds(odds)}**", inline=True)
            embed.add_field(name="Return at these odds", value=f"**{hcg(payout_for(bet['stake'], odds))}**", inline=True)
            result_a, result_b, total = self._exposure(conn, row)
            embed.add_field(name=f"Server result at today's odds ({hcg(total)} staked)", inline=False,
                            value=self._exposure_text(row, result_a, result_b))
        elif bet["status"] == "accepted":             # no number here: it would go stale as odds move
            embed.add_field(name="Odds", value="Final odds apply at the result", inline=True)
        elif bet["status"] in ("won", "lost"):
            embed.add_field(name="Final odds", value=f"**{fmt_odds(bet['odds_locked'])}**", inline=True)
            embed.add_field(name="Result", inline=False, value=f"Return **{hcg(bet['payout'])}** ({signed_hcg(bet['payout'] - bet['stake'])})")
        if bet["handled_by"]:
            embed.add_field(name="Reviewed by", value="<@" + str(bet["handled_by"]) + ">", inline=False)
        return embed

    @staticmethod
    def _add_lines(embed, name, lines, empty):
        """A list spread over as many fields as it needs (Discord allows 1024 characters in each)."""
        chunks, used, shown = [""], 0, 0
        for line in lines:
            if used + len(line) > 2200:
                break
            if len(chunks[-1]) + len(line) + 1 > 1000:
                chunks.append("")
            chunks[-1] += line + "\n"
            used += len(line) + 1
            shown += 1
        if shown < len(lines):
            chunks[-1] += f"…and {len(lines) - shown} more"
        for index, chunk in enumerate(chunks):
            embed.add_field(name=name if index == 0 else "\u200b", value=chunk or empty, inline=False)

    def _bets_summary(self, conn, row):
        """Embed with who bet what and, once settled, who is owed what and who lost."""
        bets = conn.execute("SELECT * FROM odds_bets WHERE match_id=? ORDER BY id", (row["id"],)).fetchall()
        embed = discord.Embed(title=f"{self._brand(row)} • BETS ON MATCH #{row['number']} • {row['status'].upper()}", color=0x3498DB,
                              description=f"**{row['team_a']}** {VS_EMOJI} **{row['team_b']}**")
        shown = [b for b in bets if b["status"] in ("accepted", "won", "lost")]
        pending = sum(1 for b in bets if b["status"] == "pending")
        if not shown and not pending:
            embed.add_field(name="Bets", value="No accepted bets on this match.", inline=False)
            return embed
        staked = sum(b["stake"] for b in shown)
        embed.add_field(name="Totals", inline=False, value=(
            f"Accepted bets **{len(shown)}**  •  staked **{hcg(staked)}**" + (f"  •  pending **{pending}**" if pending else "")))
        if row["status"] == "settled":
            winners, losers = {}, {}
            for b in shown:
                book, amount = (winners, b["payout"]) if b["status"] == "won" else (losers, b["stake"])
                book[b["user_id"]] = book.get(b["user_id"], 0) + amount
            self._add_lines(embed, "🏆 Winners (to pay)", [
                f"<@{u}> **{hcg(n)}**" for u, n in sorted(winners.items(), key=lambda x: -x[1])], "Nobody won.")
            self._add_lines(embed, "💔 Lost", [
                f"<@{u}> {hcg(n)}" for u, n in sorted(losers.items(), key=lambda x: -x[1])], "Nobody lost.")
            paid_out = sum(winners.values())
            embed.add_field(name="Total to pay", value=f"**{hcg(paid_out)}**", inline=False)
            embed.add_field(name="Server result", inline=False,
                            value=f"**{signed_hcg(staked - paid_out)}**  (stakes collected {hcg(staked)} − winnings paid {hcg(paid_out)})")
        else:
            lines = [f"{BET_ICON.get(b['status'], '')} <@{b['user_id']}> **{hcg(b['stake'])}** on {b['team']} "
                     f"@ {fmt_odds(self._odds_for_team(conn, row, b['team']))}"
                     for b in shown]
            self._add_lines(embed, "Accepted bets", lines, "None yet.")
        return embed

    # ------------------------------------------------------------------ bets: the +bet flow
    def _open_matches(self, conn, guild_id):
        return conn.execute("SELECT * FROM odds_sim_matches WHERE guild_id=? AND status='open' AND deleted_at IS NULL "
                            "ORDER BY id DESC LIMIT 25", (int(guild_id),)).fetchall()

    def _pick_options(self, conn, rows):
        options = []
        for row in rows:
            odds_a, odds_b, real_a, real_b = self._member_odds(conn, row)
            lead = "No bets yet" if real_a + real_b == 0 else "Pool " + hcg(real_a + real_b)
            options.append(discord.SelectOption(
                label=f"#{row['number']}  {row['team_a']} vs {row['team_b']}"[:100], value=str(row["id"]),
                description=f"{lead} • {row['team_a']} {fmt_odds(odds_a)} • {row['team_b']} {fmt_odds(odds_b)}"[:100]))
        return options

    def _swap_menu(self, message, view=None):
        """Retire the menu that was on this message, so its timeout can't draw over the next screen."""
        if message is None:
            return
        old = self._menus.pop(message.id, None)
        if old is not None and old is not view:
            old.stop()
        if view is not None:
            view.message = message
            self._menus[message.id] = view

    @commands.command(name="bet", aliases=["placebet"])
    @commands.guild_only()
    async def bet(self, ctx):
        """Place an HCG bet: pick a match, a team and an amount; staff then accept or decline."""
        with self._db() as conn:
            channel_id = self._bet_channel_id(conn, ctx.guild.id)
            rows = self._open_matches(conn, ctx.guild.id)
            options = self._pick_options(conn, rows) if rows else []
        if not channel_id:
            return await ctx.reply("Betting isn't set up yet. Staff must run `+setbetchannel #channel` first.", mention_author=False)
        if not options:
            return await ctx.reply("There are no open matches to bet on right now.", mention_author=False)
        embed = discord.Embed(title=f"{self._brand(ctx)} • PLACE A BET", color=0x2ECC71, description=(
            f"Pick a match below. Bet **{hcg(MIN_BET)}** to **{hcg(MAX_BET)}** per match."))
        view = PickMatchView(self, ctx.author.id, options)
        self._swap_menu(await ctx.reply(embed=embed, view=view, mention_author=False), view)

    async def bet_show_list(self, interaction):
        with self._db() as conn:
            rows = self._open_matches(conn, interaction.guild.id)
            options = self._pick_options(conn, rows) if rows else []
        if not options:
            return await interaction.response.edit_message(content="There are no open matches right now.", embed=None, view=None)
        embed = discord.Embed(title=f"{self._brand(interaction)} • PLACE A BET", color=0x2ECC71,
                              description=f"Pick a match below. Bet **{hcg(MIN_BET)}** to **{hcg(MAX_BET)}** per match.")
        view = PickMatchView(self, interaction.user.id, options)
        self._swap_menu(interaction.message, view)
        await interaction.response.edit_message(embed=embed, view=view)

    async def bet_show_match(self, interaction, match_id):
        with self._db() as conn:
            row = self._fetch(conn, interaction.guild.id, match_id)
            if row is None or row["status"] != "open":
                return await interaction.response.send_message("That match is no longer open for betting.", ephemeral=True)
            again = self._existing_bet_error(conn, row["id"], interaction.user.id)
            if again:
                return await interaction.response.send_message(again, ephemeral=True)
            odds = self._member_odds(conn, row)
            embed = self._bet_match_embed(conn, row)
        view = SideView(self, interaction.user.id, match_id, row["team_a"], row["team_b"], odds[0], odds[1])
        self._swap_menu(interaction.message, view)
        await interaction.response.edit_message(embed=embed, view=view)

    async def bet_confirm_screen(self, interaction, match_id, team, raw_amount):
        stake = parse_amount(raw_amount)
        with self._db() as conn:
            row = self._fetch(conn, interaction.guild.id, match_id)
            if row is None:
                return await interaction.response.send_message("That match no longer exists.", ephemeral=True)
            error = self._check_stake(conn, row, interaction.user.id, stake)
            if error:
                return await interaction.response.send_message(error, ephemeral=True)
            odds = self._odds_with(conn, row, team, stake)
        embed = discord.Embed(title=f"{self._brand(interaction)} • CONFIRM YOUR BET", color=0xF1C40F, description=(
            f"Match **#{row['number']}**: {row['team_a']} vs {row['team_b']}\n"
            f"Your pick: **{team}**"))
        embed.add_field(name="Stake", value=f"**{hcg(stake)}**", inline=True)
        embed.add_field(name="Odds with your bet", value=f"**{fmt_odds(odds)}**", inline=True)
        embed.add_field(name="Return at these odds", value=f"**{hcg(payout_for(stake, odds))}**", inline=True)
        notes = ("Odds move as others bet. You're paid at the **final** odds. You can't change or repeat this bet.\n"
                 "A side's odds can't be higher than the HCG staked can pay, so a heavily backed side shows lower odds.")
        if odds <= 1.0:
            notes = ("Nobody has bet against this side yet, so right now it pays **1.00x** (your stake back). "
                     "The odds rise if others bet on the other team, and you're paid at the **final** odds.\n") + notes
        embed.add_field(name="\u200b", inline=False, value=notes)
        view = ConfirmView(self, interaction.user.id, match_id, team, stake)
        self._swap_menu(interaction.message, view)
        await interaction.response.edit_message(embed=embed, view=view)

    async def bet_submit(self, interaction, match_id, team, stake):
        self._swap_menu(interaction.message)
        await interaction.response.defer()
        result = await self._place_bet(interaction.guild, interaction.user, match_id, team, stake)
        if isinstance(result, str):
            return await interaction.edit_original_response(content=result, embed=None, view=None)
        embed = discord.Embed(title=f"{self._brand(interaction)} • BET SENT TO STAFF", color=0xF1C40F, description=(
            f"Bet **#{result['id']}**: **{hcg(stake)}** on **{team}** is waiting for staff approval.\n"
            + ("I've DMed you this bet. That one message updates as the odds move and when staff decide."
               if result.get("dm") else "I couldn't DM you (your DMs may be closed). Use `+mybets` to follow it.")))
        await interaction.edit_original_response(content=None, embed=embed, view=None)

    async def _place_bet(self, guild, user, match_id, team, stake):
        """Save the bet as pending and post it for staff. A dict on success, else an error string."""
        with self._db() as conn:
            channel_id = self._bet_channel_id(conn, guild.id)
            row = self._fetch(conn, guild.id, match_id)
            if row is None:
                return "That match no longer exists."
            if team not in (row["team_a"], row["team_b"]):
                return "That team isn't in this match."
            if not channel_id:
                return "Betting isn't set up: staff must run `+setbetchannel #channel`."
            error = self._check_stake(conn, row, user.id, stake)
            if error:
                return error
            odds = self._odds_with(conn, row, team, stake)
            cur = conn.execute(
                "INSERT INTO odds_bets(match_id,guild_id,user_id,team,stake,odds_seen,status,created_at) "
                "VALUES(?,?,?,?,?,?,'pending',strftime('%s','now'))", (row["id"], guild.id, user.id, team, stake, odds))
            bet_id = cur.lastrowid
            bet = conn.execute("SELECT * FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
            self._snapshot(conn, row, "BET #" + str(bet_id), user.id)      # odds history now shows the move
            embed = self._staff_embed(conn, bet, row)
        channel = guild.get_channel(int(channel_id))
        try:
            if channel is None:
                channel = await guild.fetch_channel(int(channel_id))
            message = await channel.send(embed=embed, view=StaffBetView(bet_id), allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            with self._db() as conn:
                conn.execute("UPDATE odds_bets SET status='declined', handled_at=strftime('%s','now') WHERE id=?", (bet_id,))
                gone = self._fetch(conn, guild.id, row["id"])
                if gone is not None:
                    self._snapshot(conn, gone, "DECL #" + str(bet_id), user.id)
            print(f"[betting] could not post bet #{bet_id}: {type(exc).__name__}: {exc}", flush=True)
            return "I couldn't post your bet to the staff channel, so it was not placed. Ask staff to check my permissions there."
        with self._db() as conn:
            conn.execute("UPDATE odds_bets SET staff_channel_id=?, staff_message_id=? WHERE id=?", (channel.id, message.id, bet_id))
        # FIX 1 + 2: the pool just changed, so refresh every waiting staff card and every bettor's DM, and give this
        # bettor their one DM (it is edited from now on, never re-sent).
        dm_ok = False
        try:
            dm_ok = await self._send_bet_dm(guild, bet_id)
            await self._odds_changed(guild, row["id"])
        except Exception as exc:
            print(f"[betting] odds refresh after bet #{bet_id} failed: {type(exc).__name__}: {exc}", flush=True)
        return {"id": bet_id, "dm": dm_ok}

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
                if conn.execute("SELECT 1 FROM odds_bets WHERE match_id=? AND user_id=? AND status='accepted'",
                                (bet["match_id"], bet["user_id"])).fetchone():
                    return await interaction.response.send_message(
                        "This member already has an accepted bet on this match. Decline this one.", ephemeral=True)
                changed = conn.execute(
                    "UPDATE odds_bets SET status='accepted', handled_by=?, handled_at=strftime('%s','now') "
                    "WHERE id=? AND status='pending'", (interaction.user.id, bet_id)).rowcount
                # nothing to snapshot: the bet was already in the pool while it waited, so accepting changes no odds
            else:
                changed = conn.execute(
                    "UPDATE odds_bets SET status='declined', handled_by=?, handled_at=strftime('%s','now') "
                    "WHERE id=? AND status='pending'", (interaction.user.id, bet_id)).rowcount
                if changed and row is not None and row["deleted_at"] is None:      # its stake leaves the pool
                    self._snapshot(conn, self._fetch(conn, gid, row["id"]), "DECL #" + str(bet_id), interaction.user.id)
            bet = conn.execute("SELECT * FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
            embed = self._staff_embed(conn, bet, row)
        try:
            await interaction.response.edit_message(embed=embed, view=None)
        except Exception as exc:                      # the decision is saved, so the bettor must still be told
            print(f"[betting] could not update card for bet #{bet_id}: {type(exc).__name__}: {exc}", flush=True)
        if not await self._send_bet_dm(interaction.guild, bet_id):
            try:
                await interaction.followup.send(f"I couldn't DM <@{bet['user_id']}> (their DMs may be closed). "
                                                "They can check `+mybets`.", ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())
            except Exception:
                pass
        if bet["status"] == "declined":               # FIX: a declined stake leaves the pool, so the odds just moved back
            await self._odds_changed(interaction.guild, bet["match_id"])

    async def _odds_changed(self, guild, match_id):
        """Bring a match's waiting staff cards and bettors' DMs up to date."""
        await self._refresh_pending_cards(guild, match_id)
        await self._refresh_dms(match_id)

    async def _refresh_pending_cards(self, guild, match_id):
        """Redraw a match's waiting staff cards so their 'Now' odds and return are never stale."""
        with self._db() as conn:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM odds_bets WHERE match_id=? AND guild_id=? AND staff_message_id IS NOT NULL "
                "AND (status='pending' OR (status='cancelled' AND handled_at >= CAST(strftime('%s','now') AS INTEGER) - 300)) "
                "ORDER BY id", (match_id, guild.id))]
        for bet_id in ids:
            await self._redraw_card(guild, bet_id)

    async def _redraw_card(self, guild, bet_id):
        for _attempt in range(2):                     # again if someone reviewed it while we were editing
            with self._db() as conn:
                bet = conn.execute("SELECT * FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
                row = conn.execute("SELECT * FROM odds_sim_matches WHERE id=?", (bet["match_id"],)).fetchone()
                embed = self._staff_embed(conn, bet, row)
            changes = {"embed": embed} if bet["status"] == "pending" else {"embed": embed, "view": None}
            try:
                channel = guild.get_channel(int(bet["staff_channel_id"]))
                if channel is None:
                    channel = await guild.fetch_channel(int(bet["staff_channel_id"]))
                await channel.get_partial_message(int(bet["staff_message_id"])).edit(**changes)
            except Exception as exc:
                print(f"[betting] could not refresh card for bet #{bet_id}: {type(exc).__name__}: {exc}", flush=True)
                return
            with self._db() as conn:
                if conn.execute("SELECT status FROM odds_bets WHERE id=?", (bet_id,)).fetchone()["status"] == bet["status"]:
                    return

    def _bet_notice(self, conn, bet_id):
        """(bet, embed, state) for the bettor's DM. `state` changes only when the DM needs an edit."""
        bet = conn.execute("SELECT * FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
        row = conn.execute("SELECT * FROM odds_sim_matches WHERE id=?", (bet["match_id"],)).fetchone()
        status = bet["status"]
        title, colour = {"pending": ("WAITING FOR STAFF ⏳", 0xF1C40F),
                         "accepted": ("ACCEPTED ✅", 0x2ECC71), "declined": ("DECLINED ❌", 0xE74C3C),
                         "won": ("WON 🏆", 0x3498DB), "lost": ("LOST 💔", 0x95A5A6),
                         "refunded": ("REFUNDED ↩️", 0x95A5A6),
                         "cancelled": ("CANCELLED 🚫", 0x95A5A6)}.get(status, (status.upper(), 0x95A5A6))
        embed = discord.Embed(
            title=f"{self._brand(row)} • BET #{bet['id']} {title}", color=colour,
            description=f"Match #{row['number']}: **{row['team_a']}** vs **{row['team_b']}**\nYour pick: **{bet['team']}** • stake **{hcg(bet['stake'])}**")
        odds = None
        if status in ("pending", "accepted"):
            odds = self._odds_for_team(conn, row, bet["team"])
            embed.add_field(name="Odds now", value=f"**{fmt_odds(odds)}**", inline=True)
            embed.add_field(name="Return if it wins", value=f"**{hcg(payout_for(bet['stake'], odds))}**", inline=True)
            embed.add_field(name="\u200b", inline=False, value=(
                ("Staff haven't reviewed this yet. " if status == "pending" else "")
                + "This message updates as odds move. You're paid at the final odds."))
        elif status in ("won", "lost"):
            odds = bet["odds_locked"]
            embed.add_field(name="Final odds", value=f"**{fmt_odds(odds)}**", inline=True)
            embed.add_field(name="You receive", value=f"**{hcg(bet['payout'])}**", inline=True)
        elif status == "refunded":
            embed.add_field(name="Stake to be returned", value=f"**{hcg(bet['stake'])}**", inline=True)
        return bet, embed, status + ("" if odds is None else " " + fmt_odds(odds))

    async def _sync_dm(self, bet_id, resend=True):
        """Make the bettor's ONE DM for this bet match the bet. The caller holds the match's DM lock.

        FIX 2: the DM that already exists is edited. A new DM is sent only when there is none yet (or, with
        resend=True, when the bettor deleted it). Returns True when the bettor has an up-to-date DM."""
        with self._db() as conn:
            bet, embed, state = self._bet_notice(conn, bet_id)
        if bet["dm_message_id"] is not None and bet["dm_channel_id"] is not None:
            if state == bet["dm_state"]:
                return True
            try:
                channel = self.bot.get_partial_messageable(int(bet["dm_channel_id"]))
                await channel.get_partial_message(int(bet["dm_message_id"])).edit(embed=embed)
            except discord.NotFound:                  # the bettor deleted the DM
                with self._db() as conn:
                    conn.execute("UPDATE odds_bets SET dm_channel_id=NULL, dm_message_id=NULL, dm_state=NULL WHERE id=?", (bet_id,))
                if not resend:
                    return False
            except Exception as exc:
                print(f"[betting] could not edit DM for bet #{bet_id}: {type(exc).__name__}: {exc}", flush=True)
                return False
            else:
                with self._db() as conn:
                    conn.execute("UPDATE odds_bets SET dm_state=? WHERE id=?", (state, bet_id))
                return True
        try:
            user_id = int(bet["user_id"])
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            message = await user.send(embed=embed)
        except Exception as exc:
            print(f"[betting] could not DM {bet['user_id']}: {type(exc).__name__}: {exc}", flush=True)
            return False
        with self._db() as conn:
            conn.execute("UPDATE odds_bets SET dm_channel_id=?, dm_message_id=?, dm_state=? WHERE id=?",
                         (message.channel.id, message.id, state, bet_id))
        return True

    async def _send_bet_dm(self, guild, bet_id):
        """Send (first time) or edit (every later time) the bettor's DM. False when it could not be delivered."""
        with self._db() as conn:
            found = conn.execute("SELECT match_id FROM odds_bets WHERE id=?", (bet_id,)).fetchone()
        if found is None:
            return False
        async with self._dm_locks.setdefault(found["match_id"], asyncio.Lock()):
            return await self._sync_dm(bet_id, resend=True)

    async def _refresh_dms(self, match_id):
        """Edit every bettor's DM on this match whose odds or status changed (waiting bets included)."""
        async with self._dm_locks.setdefault(match_id, asyncio.Lock()):
            with self._db() as conn:
                ids = [r["id"] for r in conn.execute(
                    "SELECT id FROM odds_bets WHERE match_id=? AND dm_message_id IS NOT NULL ORDER BY id", (match_id,))]
            for bet_id in ids:
                await self._sync_dm(bet_id, resend=False)

    # ------------------------------------------------------------------ bets: settlement helpers
    def _settle_bets(self, conn, row, winner):
        """Pay each side at the final odds (stake x final odds). Bets never reviewed are cancelled. Called inside the
        settle transaction. The final odds are already capped by cover_odds, so the server cannot lose; the check
        below only absorbs 1-HCG rounding differences."""
        final = {row["team_a"]: row["final_odds_a"], row["team_b"]: row["final_odds_b"]}
        bets = conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted') ORDER BY id",
                            (row["id"],)).fetchall()
        payouts = {b["id"]: payout_for(b["stake"], final[b["team"]])
                   for b in bets if b["status"] == "accepted" and b["team"] == winner}
        pot = sum(b["stake"] for b in bets if b["status"] == "accepted")
        owed = sum(payouts.values())
        if owed > pot:
            payouts = {i: p * pot // owed for i, p in payouts.items()}
        for bet in bets:
            odds, payout = None, 0
            if bet["status"] == "pending":
                status = "cancelled"
            else:
                odds = final[bet["team"]]
                status = "won" if bet["team"] == winner else "lost"
                payout = payouts.get(bet["id"], 0)
            conn.execute("UPDATE odds_bets SET status=?, payout=?, odds_locked=?, handled_at=strftime('%s','now') WHERE id=?",
                         (status, payout, odds, bet["id"]))

    def _reverse_settlement(self, conn, row):
        """Undo a result when a settled match is reopened. Returns {user: HCG that had been due to them}."""
        due = {}
        for bet in conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('won','lost') ORDER BY id", (row["id"],)).fetchall():
            if bet["status"] == "won":
                due[bet["user_id"]] = due.get(bet["user_id"], 0) + bet["payout"]
            conn.execute("UPDATE odds_bets SET status='accepted', payout=0, odds_locked=NULL WHERE id=?", (bet["id"],))
        return due

    def _refund_match(self, conn, row):
        """Close every unsettled bet (match deleted or voided).

        Returns ({user: accepted HCG to give back}, number of waiting bets cancelled)."""
        to_return, cancelled = {}, 0
        for bet in conn.execute("SELECT * FROM odds_bets WHERE match_id=? AND status IN ('pending','accepted') ORDER BY id", (row["id"],)).fetchall():
            if bet["status"] == "accepted":
                status = "refunded"
                to_return[bet["user_id"]] = to_return.get(bet["user_id"], 0) + bet["stake"]
            else:
                status, cancelled = "cancelled", cancelled + 1
            conn.execute("UPDATE odds_bets SET status=?, handled_at=strftime('%s','now') WHERE id=?", (status, bet["id"]))
        return to_return, cancelled

    async def _send_lines(self, ctx, header, lines):
        """A header and any number of lines, split into as many messages as needed."""
        message = header
        for line in lines:
            if len(message) + len(line) + 1 > 1900:
                await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())
                message = line
            else:
                message += "\n" + line
        await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())

    async def _send_refunds(self, ctx, header, to_return, cancelled):
        if cancelled:
            header += f" **{cancelled}** waiting bet(s) cancelled."
        if to_return:
            header += "\nReturn these stakes:"
        await self._send_lines(ctx, header, [f"<@{u}> **{hcg(n)}**" for u, n in to_return.items()])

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
            conn.execute("INSERT INTO bet_config(guild_id,channel_id) VALUES(?,?) "
                         "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id", (ctx.guild.id, channel.id))
        await ctx.reply(f"✅ New bets will appear in {channel.mention} for staff to accept or decline. "
                        f"People with the `{STAFF_COMMAND}` permission (`+whitelist @Role {STAFF_COMMAND}`) and the bot owner can press the buttons.",
                        mention_author=False)

    @commands.command(name="betpending", aliases=["pendingbets"])
    @commands.guild_only()
    async def betpending(self, ctx):
        """Staff: list bets still waiting for review (with a link to each staff card)."""
        if not await self._allowed(ctx, "betpending"):
            return
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM odds_bets WHERE guild_id=? AND status='pending' ORDER BY id LIMIT 60", (ctx.guild.id,)).fetchall()
        lines = []
        for b in rows:
            link = (f" [open](https://discord.com/channels/{ctx.guild.id}/{b['staff_channel_id']}/{b['staff_message_id']})"
                    if b["staff_message_id"] else "")
            lines.append(f"⏳ **#{b['id']}** <@{b['user_id']}> {hcg(b['stake'])} on {b['team']} (match #{self._number_of(b['match_id'])}){link}")
        if not lines:
            return await ctx.reply("No bets are waiting for review.", mention_author=False)
        await self._send_lines(ctx, "**Waiting for review:**", lines)      # one message can't hold a long list

    @commands.command(name="oddsvoid", aliases=["betvoid"])
    @commands.guild_only()
    async def oddsvoid(self, ctx, match_id=None):
        """Staff: cancel a match and list the stakes to return (abandoned or cancelled matches)."""
        if not await self._allowed(ctx, "oddsvoid"):
            return
        with self._db() as conn:
            row = await self._need_match(ctx, conn, match_id, "+oddsvoid <match#>")
            if row is None:
                return
            if row["status"] in ("settled", "void"):
                return await ctx.reply(f"Match #{row['number']} is already {row['status'].upper()}.", mention_author=False)
            to_return, cancelled = self._refund_match(conn, row)
            conn.execute("UPDATE odds_sim_matches SET status='void', updated_at=strftime('%s','now') WHERE guild_id=? AND id=?",
                         (ctx.guild.id, row["id"]))
            self._snapshot(conn, self._fetch(conn, ctx.guild.id, row["id"]), "VOID", ctx.author.id)
        await self._send_refunds(ctx, f"⚪ Match **#{row['number']}** voided.", to_return, cancelled)
        await self._odds_changed(ctx.guild, row["id"])

    @commands.command(name="mybets", aliases=["bets", "mybet"])
    @commands.guild_only()
    async def mybets(self, ctx, member: discord.Member = None):
        """Your bets and results (or another member's)."""
        member = member or ctx.author
        with self._db() as conn:
            rows = conn.execute("SELECT b.* FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                                "WHERE b.guild_id=? AND b.user_id=? AND m.deleted_at IS NULL ORDER BY b.id DESC LIMIT 12",
                                (ctx.guild.id, member.id)).fetchall()
            totals = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(payout - stake),0) AS net, COALESCE(SUM(b.status='won'),0) AS w, "
                                  "COALESCE(SUM(b.status='lost'),0) AS l FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                                  "WHERE b.guild_id=? AND b.user_id=? AND b.status IN ('won','lost') AND m.deleted_at IS NULL",
                                  (ctx.guild.id, member.id)).fetchone()
            live = {b["id"]: self._odds_for_team(conn, self._fetch(conn, ctx.guild.id, b["match_id"]), b["team"])
                    for b in rows if b["status"] in ("pending", "accepted")}
        lines = []
        for b in rows:
            tail = ""
            if b["status"] in ("won", "lost"):
                tail = f" → **{signed_hcg(b['payout'] - b['stake'])}**"
            elif b["id"] in live:
                tail = f" @ {fmt_odds(live[b['id']])} now"
            lines.append(f"{BET_ICON.get(b['status'], '')} **#{b['id']}** match {self._number_of(b['match_id'])} • {hcg(b['stake'])} on {b['team']}{tail}")
        embed = discord.Embed(title=f"{self._brand(ctx)} • BETS • {member.name.upper()}", color=0x3498DB, description="\n".join(lines) or "No bets yet. Use `+bet`.")
        embed.add_field(name="Settled", value=f"**{int(totals['w'])}** won • **{int(totals['l'])}** lost", inline=True)
        embed.add_field(name="Net result", value=f"**{signed_hcg(totals['net'])}**", inline=True)
        await self._reply_embed(ctx, embed)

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

    # ------------------------------------------------------------------ bets: summaries
    @staticmethod
    def _bet_totals(conn, where, params):
        """One row of betting totals. `where` filters odds_bets (alias b); deleted matches are always left out.
        Staked = accepted + won + lost bets. Net = returned - stake over settled (won/lost) bets only."""
        return conn.execute(
            "SELECT COUNT(DISTINCT CASE WHEN b.status NOT IN ('declined','cancelled') THEN b.user_id END) AS bettors, "
            "COUNT(DISTINCT CASE WHEN b.status NOT IN ('declined','cancelled') THEN b.match_id END) AS matches, "
            "COALESCE(SUM(b.status='won'),0) AS won, COALESCE(SUM(b.status='lost'),0) AS lost, "
            "COALESCE(SUM(b.status='accepted'),0) AS active, COALESCE(SUM(b.status='pending'),0) AS pending, "
            "COALESCE(SUM(b.status='declined'),0) AS declined, COALESCE(SUM(b.status='refunded'),0) AS refunded, "
            "COALESCE(SUM(CASE WHEN b.status IN ('accepted','won','lost') THEN b.stake END),0) AS staked, "
            "COALESCE(SUM(CASE WHEN b.status IN ('won','lost') THEN b.stake END),0) AS settled_stake, "
            "COALESCE(SUM(CASE WHEN b.status='accepted' THEN b.stake END),0) AS active_stake, "
            "COALESCE(SUM(CASE WHEN b.status='pending' THEN b.stake END),0) AS pending_stake, "
            "COALESCE(SUM(CASE WHEN b.status='refunded' THEN b.stake END),0) AS refunded_stake, "
            "COALESCE(SUM(CASE WHEN b.status='won' THEN b.payout END),0) AS returned, "
            "COALESCE(MAX(CASE WHEN b.status='won' THEN b.payout - b.stake END),0) AS best_win, "
            "COALESCE(MAX(CASE WHEN b.status='lost' THEN b.stake END),0) AS worst_loss "
            "FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
            "WHERE b.guild_id=? AND m.deleted_at IS NULL" + where, params).fetchone()

    @commands.command(name="betsummary", aliases=["mybetsummary"])
    @commands.guild_only()
    async def betsummary(self, ctx, *, target=None):
        """Betting summary: +betsummary [@member] for one person, +betsummary server for the whole server."""
        word = (target or "").strip()
        if word.casefold() in ("server", "all", "guild", "everyone"):
            return await self._server_summary(ctx)
        member = ctx.author
        if word:
            try:
                member = await commands.MemberConverter().convert(ctx, word)
            except commands.BadArgument:
                return await ctx.reply("Usage: +betsummary [@member]  or  +betsummary server", mention_author=False)
        with self._db() as conn:
            t = self._bet_totals(conn, " AND b.user_id=?", (ctx.guild.id, member.id))
        if not (t["won"] or t["lost"] or t["active"] or t["pending"] or t["refunded"] or t["declined"]):
            who = "You haven't" if member.id == ctx.author.id else f"{member.display_name} hasn't"
            return await ctx.reply(f"{who} placed any bets yet. Use `+bet`.", mention_author=False)
        net = int(t["returned"]) - int(t["settled_stake"])
        settled = int(t["won"]) + int(t["lost"])
        embed = discord.Embed(title=f"{self._brand(ctx)} • BET SUMMARY • {member.display_name.upper()}",
                              color=0x2ECC71 if net > 0 else 0xE74C3C if net < 0 else 0x3498DB)
        embed.add_field(name="Overall", inline=False, value=(
            f"Total staked **{hcg(t['staked'])}**  •  Returned **{hcg(t['returned'])}**\n"
            f"Profit / loss **{signed_hcg(net)}**"
            + (f"  •  ROI **{net / t['settled_stake'] * 100:+.1f}%**" if t["settled_stake"] else "")))
        embed.add_field(name="Record", inline=True, value=(
            f"🏆 **{int(t['won'])}** won\n💔 **{int(t['lost'])}** lost\n"
            + (f"Win rate **{t['won'] / settled * 100:.0f}%**" if settled else "No settled bets yet")))
        embed.add_field(name="Still running", inline=True, value=(
            f"✅ **{int(t['active'])}** accepted • {hcg(t['active_stake'])}\n"
            f"⏳ **{int(t['pending'])}** waiting • {hcg(t['pending_stake'])}"))
        extras = []
        if t["best_win"]:
            extras.append(f"Best win **{signed_hcg(t['best_win'])}**")
        if t["worst_loss"]:
            extras.append(f"Worst loss **{signed_hcg(-t['worst_loss'])}**")
        if t["refunded"]:
            extras.append(f"↩️ **{int(t['refunded'])}** refunded ({hcg(t['refunded_stake'])})")
        if t["declined"]:
            extras.append(f"❌ **{int(t['declined'])}** declined")
        if extras:
            embed.add_field(name="Highlights", value="\n".join(extras), inline=False)
        embed.set_footer(text="Profit/loss counts settled bets only. Staked = accepted, won and lost bets.")
        await self._reply_embed(ctx, embed)

    @commands.command(name="betserver", aliases=["serverbets", "betserversummary"])
    @commands.guild_only()
    async def betserver(self, ctx):
        """Betting summary for the whole server: staked, paid out, profit and loss."""
        await self._server_summary(ctx)

    async def _server_summary(self, ctx):
        gid = ctx.guild.id
        with self._db() as conn:
            t = self._bet_totals(conn, "", (gid,))
            counts = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM odds_sim_matches WHERE guild_id=? AND deleted_at IS NULL GROUP BY status", (gid,))}
            ranked = conn.execute(
                "SELECT b.user_id AS uid, SUM(b.payout - b.stake) AS net FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                "WHERE b.guild_id=? AND b.status IN ('won','lost') AND m.deleted_at IS NULL GROUP BY b.user_id "
                "ORDER BY net DESC, b.user_id", (gid,)).fetchall()
            biggest = conn.execute(
                "SELECT b.user_id AS uid, b.stake AS stake, b.payout AS payout, b.match_id AS mid FROM odds_bets b "
                "JOIN odds_sim_matches m ON m.id=b.match_id WHERE b.guild_id=? AND b.status='won' AND m.deleted_at IS NULL "
                "ORDER BY b.payout - b.stake DESC, b.id LIMIT 1", (gid,)).fetchone()
        if not (t["won"] or t["lost"] or t["active"] or t["pending"] or t["refunded"] or t["declined"]):
            return await ctx.reply("No bets have been placed on this server yet.", mention_author=False)
        collected = int(t["settled_stake"]) - int(t["returned"])      # lost stakes kept minus winnings paid (stakes of winners go back)
        embed = discord.Embed(title=f"{self._brand(ctx)} • SERVER BETTING SUMMARY",
                              color=0x2ECC71 if collected > 0 else 0xE74C3C if collected < 0 else 0x3498DB)
        embed.add_field(name="Server profit / loss", inline=False, value=(
            f"**{signed_hcg(collected)}**  (lost stakes kept − winnings paid out)\n"
            f"Bettors together: **{signed_hcg(-collected)}**"))
        embed.add_field(name="Money", inline=True, value=(
            f"Staked **{hcg(t['staked'])}**\nSettled **{hcg(t['settled_stake'])}**\nPaid to winners **{hcg(t['returned'])}**"))
        embed.add_field(name="Still open", inline=True, value=(
            f"Accepted **{hcg(t['active_stake'])}** ({int(t['active'])})\nWaiting **{hcg(t['pending_stake'])}** ({int(t['pending'])})"))
        settled = int(t["won"]) + int(t["lost"])
        embed.add_field(name="Bets", inline=True, value=(
            f"**{int(t['bettors'])}** bettors • **{int(t['matches'])}** matches\n"
            f"🏆 {int(t['won'])} won • 💔 {int(t['lost'])} lost"
            + (f"\nBettor win rate **{t['won'] / settled * 100:.0f}%**" if settled else "")))
        embed.add_field(name="Matches", inline=False, value=(
            f"🟢 {counts.get('open', 0)} open • 🟠 {counts.get('closed', 0)} closed • "
            f"🔵 {counts.get('settled', 0)} settled • ⚪ {counts.get('void', 0)} void"))
        lines = []
        if ranked and ranked[0]["net"] > 0:
            lines.append(f"Top winner <@{ranked[0]['uid']}> **{signed_hcg(ranked[0]['net'])}**")
        if ranked and ranked[-1]["net"] < 0:
            lines.append(f"Biggest loser <@{ranked[-1]['uid']}> **{signed_hcg(ranked[-1]['net'])}**")
        if biggest is not None:
            lines.append(f"Biggest single win <@{biggest['uid']}> **{signed_hcg(biggest['payout'] - biggest['stake'])}** (match #{self._number_of(biggest['mid'])})")
        if t["refunded"]:
            lines.append(f"↩️ **{int(t['refunded'])}** refunded bets ({hcg(t['refunded_stake'])}) are not counted in profit/loss")
        if lines:
            embed.add_field(name="Highlights", value="\n".join(lines), inline=False)
        embed.set_footer(text="Profit/loss counts settled bets only. The bot holds no HCG: staff collect and pay it.")
        await self._reply_embed(ctx, embed)

    @commands.command(name="betboard", aliases=["betlb", "betleaders"])
    @commands.guild_only()
    async def betboard(self, ctx):
        """Bettors ranked by net HCG won from settled bets."""
        with self._db() as conn:
            rows = conn.execute(
                "SELECT user_id, SUM(payout - stake) AS net, SUM(b.status='won') AS w, SUM(b.status='lost') AS l "
                "FROM odds_bets b JOIN odds_sim_matches m ON m.id=b.match_id "
                "WHERE b.guild_id=? AND b.status IN ('won','lost') AND m.deleted_at IS NULL "
                "GROUP BY user_id ORDER BY net DESC, w DESC, user_id LIMIT 10",
                (ctx.guild.id,)).fetchall()
        if not rows:
            return await ctx.reply("No settled bets yet.", mention_author=False)
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for i, r in enumerate(rows):
            rank = medals[i] if i < 3 else "`" + str(i + 1) + ".`"
            lines.append(f"{rank} <@{r['user_id']}> **{signed_hcg(r['net'])}** • {int(r['w'])}W {int(r['l'])}L")
        embed = discord.Embed(title=f"{self._brand(ctx)} • BET LEADERBOARD", description="\n".join(lines), color=0xF1C40F)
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
            f"❌ Match **{match_number}**: No approved team found for `{query}`.",
            mention_author=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot):
    await bot.add_cog(Betting(bot))
