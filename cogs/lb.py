"""Kashmir Titans paginated leaderboard for GOOGLI MANAGER.

Uses the existing stats_imports/player_match_stats tables. +lb now sends the
Kashmir Titans card image (cogs/lb_card.py) for every category and statistic.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import sqlite3
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import discord
from discord.ext import commands

# Use the exact fantasy-point formula that +stats uses (batting + bowling).
from .stats import fantasy_raw_points
from .lb_card import render_card

BLUE = discord.Colour.from_rgb(20, 117, 255)

# Batter-side catch metrics live in the Batting category but come from batcatches' table.
# Value = index into (catches_dropped, catches_taken) as a batter.
BATTER_IMPACT_KEYS = {"bc_dropped": 0, "bc_taken": 1}
# Stats imports less than this far apart belong to the same matchday. An import
# made after a longer gap starts a new matchday, and the movement arrows then
# show how the latest matchday changed the standings.
MATCHDAY_GAP_MINUTES = 30
PAGE_SIZE = 10  # players per card page: the gold box (first of the page) + 9 rows
EMBED_PAGE_SIZE = 10  # Fielding and Team Fielding stay as the classic embed
EMBED_CATEGORIES = ("Fielding", "Team Fielding")

METRICS = {
    "Batting": [
        ("runs", "Runs"),
        ("bat_avg", "Batting Average"),
        ("fifties", "Most 50s"),
        ("hundreds", "Most 100s"),
        ("ducks", "Ducks"),
        ("highest", "Highest Runs"),
        ("lowest_strike_rate", "Lowest Strike Rate (minimum 50 runs)"),
        ("strike_rate", "Highest Strike Rate (minimum 50 runs)"),
        ("bc_dropped", "Most Catches Dropped (as Batter)"),
        ("bc_taken", "Most Catches Taken (as Batter)"),
    ],
    "Bowling": [
        ("wickets", "Wickets"),
        ("bowl_avg", "Average (minimum 10 wickets)"),
        ("bowl_sr", "Strike Rate (minimum 10 wickets)"),
        ("economy", "Economy (minimum 10 overs)"),
        ("best_figures", "Bowling Figures"),
        ("overs", "Most Overs Bowled"),
        ("runs_leaked", "Most Runs Leaked"),
    ],
    "Fielding": [
        ("fld_caught", "Most Catches Caught"),
        ("fld_dropped", "Most Catches Dropped"),
        ("fld_eff", "Highest Catch Efficiency"),
    ],
    "Fantasy Points": [("fantasy", "Total Fantasy Points")],
    "Team Fielding": [
        ("team_best_fielder", "Team's Best Fielder"),
        ("team_eff", "Best Team Catch Efficiency"),
        ("team_caught", "Most Catches as a Team"),
        ("team_dropped", "Most Catch Drops as a Team"),
        ("team_opps", "Most Catch Opportunities as a Team"),
    ],
}

# The first menu selects the competition; the next two menus select the
# statistical category and the individual metric within that competition.
LAST_GATE_METRICS = {
    "Batting": [
        ("runs", "Runs"), ("bat_avg", "Batting Average"),
        ("fifties", "Most 50s"), ("hundreds", "Most 100s"),
        ("ducks", "Ducks"), ("highest", "Highest Runs"),
        ("lowest_strike_rate", "Lowest Strike Rate (minimum 50 runs)"),
        ("strike_rate", "Highest Strike Rate (minimum 50 runs)"),
        ("bc_dropped", "Most Catches Dropped (as Batter)"),
        ("bc_taken", "Most Catches Taken (as Batter)"),
    ],
    "Bowling": [
        ("wickets", "Wickets"), ("bowl_avg", "Bowling Average (minimum 5 wickets)"),
        ("bowl_sr", "Bowling Strike Rate (minimum 5 wickets)"), ("economy", "Economy (minimum 6 overs)"),
        ("best_figures", "Bowling Figures"), ("overs", "Most Overs Bowled"),
        ("runs_leaked", "Most Runs Leaked"),
    ],
    "Fielding": [
        ("fld_caught", "Most Catches Caught"),
        ("fld_dropped", "Most Catches Dropped"),
        ("fld_eff", "Highest Catch Efficiency"),
    ],
    "Fantasy Points": [("fantasy", "Total Fantasy Points")],
}
COMPETITION_LABELS = {
    "KASHMIR TITANS S1": "MAIN TOURNAMENT",
    "THE LAST GATE": "THE LAST GATE",
}


def _ensure_rank_tables(db) -> None:
    """Tables used for rank-movement arrows (shared by +lb and +lbreset)."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS lb_rank_history ("
        "guild_id INTEGER NOT NULL, category TEXT NOT NULL, metric_key TEXT NOT NULL, "
        "user_id INTEGER NOT NULL, rank INTEGER NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP, "
        "PRIMARY KEY (guild_id, category, metric_key, user_id))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS lb_rank_display_delta ("
        "guild_id INTEGER NOT NULL, category TEXT NOT NULL, metric_key TEXT NOT NULL, "
        "user_id INTEGER NOT NULL, delta INTEGER NOT NULL, "
        "PRIMARY KEY (guild_id, category, metric_key, user_id))"
    )
    # When +lbreset was last run (unix seconds): arrows stay neutral until a new matchday starts.
    db.execute(
        "CREATE TABLE IF NOT EXISTS lb_rank_reset ("
        "guild_id INTEGER PRIMARY KEY, ts REAL NOT NULL)"
    )
    # Token (matchday) the saved ranks/arrows belong to.
    db.execute(
        "CREATE TABLE IF NOT EXISTS lb_rank_state ("
        "guild_id INTEGER NOT NULL, category TEXT NOT NULL, metric_key TEXT NOT NULL, "
        "fingerprint TEXT NOT NULL, PRIMARY KEY (guild_id, category, metric_key))"
    )


def _norm(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (tuple, list)):
        return tuple(_norm(v) for v in value)
    return value


def _fingerprint(computed: list[tuple[int, Any]]) -> str:
    """Stable hash of an ordered standings list [(user_id, value), ...]."""
    payload = repr([(int(uid), _norm(value)) for uid, value in computed])
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _save_rank_state(db, scope: tuple[int, str, str], fingerprint: str,
                     ranks: dict[int, int], deltas: dict[int, int | None]) -> None:
    """Replace the saved ranks, arrows and fingerprint for one statistic (caller commits)."""
    guild_id, category, metric_key = scope
    for table in ("lb_rank_history", "lb_rank_display_delta"):
        db.execute(
            f"DELETE FROM {table} WHERE guild_id = ? AND category = ? AND metric_key = ?", scope
        )
    db.executemany(
        "INSERT INTO lb_rank_history (guild_id, category, metric_key, user_id, rank) "
        "VALUES (?, ?, ?, ?, ?)",
        [(guild_id, category, metric_key, uid, rank) for uid, rank in ranks.items()],
    )
    db.executemany(
        "INSERT INTO lb_rank_display_delta (guild_id, category, metric_key, user_id, delta) "
        "VALUES (?, ?, ?, ?, ?)",
        [(guild_id, category, metric_key, uid, int(delta or 0)) for uid, delta in deltas.items()],
    )
    db.execute(
        "INSERT INTO lb_rank_state (guild_id, category, metric_key, fingerprint) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(guild_id, category, metric_key) "
        "DO UPDATE SET fingerprint = excluded.fingerprint",
        (guild_id, category, metric_key, fingerprint),
    )


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".") or "0"
    return str(value)


def _totals(rows: list[dict]) -> dict[str, float | int]:
    runs = sum(r["runs"] for r in rows)
    faced = sum(r["balls_faced"] for r in rows)
    conceded = sum(r["runs_conceded"] for r in rows)
    bowled = sum(r["balls_bowled"] for r in rows)
    wickets = sum(r["wickets"] for r in rows)
    dismissals = sum(1 for r in rows if not r["not_out"])
    return {
        "runs": runs,
        "balls_faced": faced,
        "runs_conceded": conceded,
        "balls_bowled": bowled,
        "wickets": wickets,
        "bat_avg": runs / dismissals if dismissals else runs,
        "strike_rate": runs * 100 / faced if faced else 0,
        "bowl_avg": conceded / wickets if wickets else 0,
        "economy": conceded * 6 / bowled if bowled else 0,
        "bowl_sr": bowled / wickets if wickets else 0,
    }


def _fielding_fantasy_points(rec: tuple[int, int] | None) -> float:
    """Fielding fantasy points exactly as +stats: caught * 5 - dropped * 10."""
    if not rec:
        return 0
    caught, dropped = rec
    return caught * 5 - dropped * 10


def _fantasy_points(rows: list[dict]) -> float:
    """Batting + bowling fantasy points using the +stats formula itself.

    Fielding points are added separately in LeaderboardView.make_payload().
    """
    return fantasy_raw_points(rows)[2]


def _value(key: str, rows: list[dict]) -> float | int | tuple[int, int]:
    t = _totals(rows)
    if key in ("runs", "bat_avg", "strike_rate", "bowl_avg", "economy", "bowl_sr", "wickets"):
        return t[key]
    if key == "highest":
        return max((r["runs"] for r in rows), default=0)
    if key == "lowest_strike_rate":
        faced = sum(r["balls_faced"] for r in rows)
        runs = t["runs"]
        return runs * 100 / faced if faced else 0
    if key == "fifties":
        return sum(1 for r in rows if 50 <= r["runs"] < 100)
    if key == "hundreds":
        return sum(1 for r in rows if r["runs"] >= 100)
    if key == "ducks":
        return sum(1 for r in rows if r["runs"] == 0 and not r["not_out"])
    if key == "overs":
        return t["balls_bowled"] / 6
    if key == "runs_leaked":
        return t["runs_conceded"]
    if key == "best_figures":
        best = max(((r["wickets"], -r["runs_conceded"]) for r in rows), default=(0, 0))
        return best[0], -best[1]
    if key == "fantasy":
        return _fantasy_points(rows)
    return 0


def _eligible(key: str, rows: list[dict], last_gate: bool = False) -> bool:
    t = _totals(rows)
    if key in ("runs", "bat_avg", "highest", "strike_rate", "lowest_strike_rate", "fifties", "hundreds", "ducks"):
        if key in ("strike_rate", "lowest_strike_rate"):
            return t["runs"] >= 50 and t["balls_faced"] > 0
        if key == "ducks":
            return any(r["runs"] == 0 and not r["not_out"] for r in rows)
        return t["runs"] > 0
    if key in ("bowl_avg", "bowl_sr"):
        return t["wickets"] >= (5 if last_gate else 10)
    if key == "economy":
        return t["balls_bowled"] >= (36 if last_gate else 60)  # 6 overs in Last Gate, 10 in main
    if key in ("wickets", "best_figures", "overs", "runs_leaked"):
        return t["balls_bowled"] > 0 or t["wickets"] > 0
    return bool(rows)


def _fielding_value(key: str, rec: tuple[int, int]) -> int | tuple[float, int, int]:
    """rec = (catches_caught, catches_dropped) from the fielding_stats table."""
    caught, dropped = rec
    if key == "fld_caught":
        return caught
    if key == "fld_dropped":
        return dropped
    attempts = caught + dropped
    pct = caught * 100 / attempts if attempts else 0.0  # no division by zero
    return pct, caught, attempts


def _fielding_eligible(key: str, rec: tuple[int, int]) -> bool:
    caught, dropped = rec
    if key == "fld_caught":
        return caught > 0
    if key == "fld_dropped":
        return dropped > 0
    return caught + dropped > 0


def _team_db_path() -> Path | None:
    """Locate team_registration.db the same way the +stats team lookup does."""
    path = Path(__file__).resolve().parent.parent / "team_registration.db"
    if path.is_file():
        return path
    fallback = Path("team_registration.db")
    return fallback if fallback.is_file() else None


def _team_rosters(guild_id: int) -> dict[int, dict]:
    """Approved teams of this server: {team_id: {"name": str, "members": [user_id, ...]}}.

    A player belongs to one team. Same membership rule as +stats: captain,
    vice-captain, or a team_players entry (captains are assigned first).
    """
    path = _team_db_path()
    if path is None:
        return {}
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=3)
        teams = conn.execute(
            "SELECT id, name, captain_id, vice_captain_id FROM registered_teams "
            "WHERE guild_id = ? AND status = 'approved' ORDER BY name COLLATE NOCASE",
            (int(guild_id),),
        ).fetchall()
        players = conn.execute(
            "SELECT p.team_id, p.user_id FROM team_players p "
            "JOIN registered_teams t ON t.id = p.team_id "
            "WHERE t.guild_id = ? AND t.status = 'approved' ORDER BY p.team_id, p.user_id",
            (int(guild_id),),
        ).fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return {}
    finally:
        if conn is not None:
            conn.close()

    result = {int(t[0]): {"name": str(t[1]), "members": []} for t in teams}
    assigned: set[int] = set()

    def add(team_id: int, user_id) -> None:
        if user_id is None:
            return
        user_id = int(user_id)
        if user_id in assigned or team_id not in result:
            return
        assigned.add(user_id)
        result[team_id]["members"].append(user_id)

    for t in teams:
        add(int(t[0]), t[2])
    for t in teams:
        add(int(t[0]), t[3])
    for team_id, user_id in players:
        add(int(team_id), user_id)
    return result


def _team_fielding(guild_id: int, fielding_by_user: dict[int, tuple[int, int]]) -> dict[int, dict]:
    """Team totals built from each current member's saved fielding totals."""
    teams: dict[int, dict] = {}
    for team_id, info in _team_rosters(guild_id).items():
        caught = dropped = 0
        best = None  # (user_id, caught, dropped)
        for uid in info["members"]:
            c, d = fielding_by_user.get(uid, (0, 0))
            caught += c
            dropped += d
            if (c or d) and (best is None or (c, -d) > (best[1], -best[2])):
                best = (uid, c, d)
        teams[team_id] = {"name": info["name"], "caught": caught, "dropped": dropped, "best": best}
    return teams


def _team_value(key: str, team: dict, guild) -> Any:
    """Return the leaderboard value for one team, or None if it doesn't qualify."""
    caught, dropped = team["caught"], team["dropped"]
    attempts = caught + dropped
    if key == "team_caught":
        return caught if caught > 0 else None
    if key == "team_dropped":
        return dropped if dropped > 0 else None
    if key == "team_opps":
        return attempts if attempts > 0 else None
    if key == "team_eff":
        if attempts <= 0:
            return None
        return caught * 100 / attempts, caught, attempts
    if key == "team_best_fielder":
        best = team["best"]
        if best is None or best[1] <= 0:
            return None
        member = guild.get_member(best[0]) if guild else None
        name = member.name if member else f"Unknown player ({str(best[0])[-4:]})"
        return best[1], name
    return None


def _sort_key(key: str, value: Any):
    if key == "team_best_fielder":
        return (-value[0], value[1].casefold())
    if key in ("fld_eff", "team_eff"):
        # Highest efficiency first; ties go to the player with more attempts.
        return (-value[0], -value[2])
    if key == "lowest_strike_rate":
        return (value,)
    if key in ("bowl_avg", "bowl_sr", "economy"):
        return (value == 0, value)
    if key == "best_figures":
        return (-value[0], value[1])
    return (-value,)


def _display(key: str, value: Any) -> str:
    if key == "team_best_fielder":
        return f"{discord.utils.escape_markdown(value[1])} ({value[0]} catches)"
    if key in ("fld_eff", "team_eff"):
        return f"{value[0]:.2f}% ({value[1]}/{value[2]})"
    if key == "best_figures":
        return f"{value[0]}/{value[1]}"
    return _fmt(value)


def _display_plain(key: str, value: Any) -> str:
    """Same text as _display but without Discord markdown escapes (for the image)."""
    if key == "team_best_fielder":
        return f"{value[1]} ({value[0]} catches)"
    return _display(key, value)


from . import competitions as comps

def competition_title(view):
    return comps.label(view.cog.bot.db,view.ctx.guild.id,view.competition)

def rank_scope(key):
    return "KASHMIR TITANS S1" if key==comps.MAIN else key

class CompetitionSelect(discord.ui.Select):
    def __init__(self, view: "LeaderboardView"):
        self.parent_view = view
        options = comps.options(view.cog.bot.db,view.ctx.guild.id,view.competition)
        super().__init__(placeholder="Choose competition", min_values=1, max_values=1,
                         options=options, row=0)

    async def callback(self, interaction: discord.Interaction):
        view = self.parent_view
        if self.values[0] not in comps.catalog(view.cog.bot.db,view.ctx.guild.id):
            return await interaction.response.send_message("Competition archived or unavailable. Open +lb again.",ephemeral=True)
        await interaction.response.defer()
        async with view.page_lock:
            if self.values[0] not in comps.catalog(view.cog.bot.db,view.ctx.guild.id):
                return await interaction.followup.send("Competition unavailable.",ephemeral=True)
            view.competition = self.values[0]
            view.metrics = LAST_GATE_METRICS if view.competition == comps.GATE else METRICS
            view.category = "Batting"
            view.metric_key, view.metric_label = view.metrics[view.category][0]
            view.rows_by_user = view.cog._rows(view.ctx.guild.id, view.competition)
            view.fielding_by_user = view.cog._fielding_rows(view.ctx.guild.id, view.competition)
            view.batter_impact_by_user = view.cog._batter_impact_rows(view.ctx.guild.id, view.competition)
            view.page = 0
            await view.refresh(interaction)


class CategorySelect(discord.ui.Select):
    def __init__(self, view: "LeaderboardView"):
        self.parent_view = view
        category_emojis = {
            "Batting": "<:cricketbat:1561294474951393360>",
            "Bowling": "<:cricketball:1561294577392951338>",
            "Fantasy Points": "<:Crown:1561296003104243803>",
            "Fielding": "🧤",
            "Team Fielding": "🛡️",
        }
        options = [discord.SelectOption(label=name, emoji=category_emojis[name],
                                        default=name == view.category)
                   for name in view.metrics]
        super().__init__(placeholder="Choose category", min_values=1, max_values=1,
                         options=options, row=1)

    async def callback(self, interaction: discord.Interaction):
        view = self.parent_view
        await interaction.response.defer()
        async with view.page_lock:
            if self.values[0] not in view.metrics:
                return await interaction.followup.send("Menu changed. Choose a current category.",ephemeral=True)
            view.category = self.values[0]
            view.metric_key, view.metric_label = view.metrics[view.category][0]
            view.page = 0
            await view.refresh(interaction)


class MetricSelect(discord.ui.Select):
    def __init__(self, view: "LeaderboardView"):
        self.parent_view = view
        options = [discord.SelectOption(label=label, value=key, default=key == view.metric_key)
                   for key, label in view.metrics[view.category]]
        super().__init__(placeholder="Choose statistic", min_values=1, max_values=1,
                         options=options, row=2)

    async def callback(self, interaction: discord.Interaction):
        view=self.parent_view
        await interaction.response.defer()
        async with view.page_lock:
            available=dict(view.metrics[view.category])
            if self.values[0] not in available:
                return await interaction.followup.send("Menu changed. Choose a current statistic.",ephemeral=True)
            view.metric_key=self.values[0]
            view.metric_label=available[view.metric_key]
            view.page=0
            await view.refresh(interaction)


class PageButton(discord.ui.Button):
    LABELS = {"first": "⏮ First", "prev": "◀ Previous", "next": "Next ▶", "last": "Last ⏭"}

    def __init__(self, kind: str):
        self.kind = kind
        super().__init__(label=self.LABELS[kind], style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction: discord.Interaction):
        view: LeaderboardView = self.view  # type: ignore[assignment]
        await interaction.response.defer()
        async with view.page_lock:
            if self.kind == "first":
                view.page = 0
            elif self.kind == "prev":
                view.page -= 1
            elif self.kind == "next":
                view.page += 1
            else:
                view.page = 10 ** 9
            await view.refresh(interaction)


class LeaderboardView(discord.ui.View):
    def __init__(self, cog: "LeaderboardCog", ctx: commands.Context, modern_background: bool = True):
        super().__init__(timeout=300)
        self.cog = cog
        self.modern_background = bool(modern_background)
        self.ctx = ctx
        self.owner_id = ctx.author.id
        self.page_lock=asyncio.Lock()
        self.competition = comps.default(cog.bot.db,ctx.guild.id)
        self.metrics = LAST_GATE_METRICS if self.competition == comps.GATE else METRICS
        self.category = "Batting"
        self.metric_key, self.metric_label = self.metrics[self.category][0]
        self.page = 0
        self.team_names: dict[int, str] = {}
        self._rank_delta_cache: dict[tuple[str, str, str], dict[int, int | None]] = {}
        # Every +lb message owns its own competition data; one user's menu cannot
        # change the rows displayed by another user's leaderboard.
        self.rows_by_user = cog._rows(ctx.guild.id,self.competition)
        self.fielding_by_user = cog._fielding_rows(ctx.guild.id,self.competition)
        self.batter_impact_by_user = cog._batter_impact_rows(ctx.guild.id,self.competition)
        self._rebuild_items()

    def _rebuild_items(self):
        self.clear_items()
        self.add_item(CompetitionSelect(self))
        self.add_item(CategorySelect(self))
        self.add_item(MetricSelect(self))
        for kind in ("first", "prev", "next", "last"):
            self.add_item(PageButton(kind))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.competition not in comps.catalog(self.cog.bot.db,self.ctx.guild.id):
            await interaction.response.send_message("This competition is archived. Open a new leaderboard.",ephemeral=True)
            return False
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the person who ran `+lb` can use these menus.", ephemeral=True)
            return False
        return True

    def _classic_embed(self, computed: list) -> discord.Embed:
        """The original embed leaderboard, still used for Fielding and Team Fielding."""
        guild = self.ctx.guild
        total = len(computed)
        pages = max(1, (total + EMBED_PAGE_SIZE - 1) // EMBED_PAGE_SIZE)
        self.page = max(0, min(self.page, pages - 1))
        current = computed[self.page * EMBED_PAGE_SIZE:(self.page + 1) * EMBED_PAGE_SIZE]

        noun = "teams" if self.category == "Team Fielding" else "players"
        embed = discord.Embed(
            title=f"# **`{competition_title(self)}`**",
            description=f"**{self.category.upper()} LEADERBOARD — {self.metric_label.upper()}**\n"
                        f"**{total} {noun} in this category**\n\n",
            colour=BLUE,
        )
        lines = []
        for index, (uid, value) in enumerate(current, start=self.page * EMBED_PAGE_SIZE + 1):
            if self.category == "Team Fielding":
                username = self.team_names.get(uid, f"Team {uid}")
            else:
                member = guild.get_member(uid) if guild else None
                username = member.name if member else f"Unknown player ({str(uid)[-4:]})"
            lines.append(f"`{index}.` **{discord.utils.escape_markdown(username)}** → `{_display(self.metric_key, value)}`")
        embed.description += "\n".join(lines) if lines else "No players qualify for this statistic yet."
        embed.set_footer(text=f"{competition_title(self)} • Page {self.page + 1}/{pages} • {EMBED_PAGE_SIZE} {noun} per page")
        for child in self.children:
            if isinstance(child, PageButton):
                child.disabled = (self.page == 0) if child.kind in ("first", "prev") else (self.page >= pages - 1)
        return embed

    def _generic_ranking(self, rows_by_user: dict[int, list[dict]]) -> list[tuple[int, Any]]:
        """Ranking for the metrics that come from imported match rows (everything except fielding/batter-catches)."""
        computed = []
        for uid, rows in rows_by_user.items():
            if not _eligible(self.metric_key, rows, self.competition == 'THE LAST GATE'):
                continue
            value = _value(self.metric_key, rows)
            if self.metric_key == "fantasy":
                # Total = batting + bowling + fielding, same as +stats.
                value += _fielding_fantasy_points(self.fielding_by_user.get(uid))
            computed.append((uid, value))
        computed.sort(key=lambda item: (_sort_key(self.metric_key, item[1]), item[0]))
        return computed

    def _match_times(self) -> dict[int, float]:
        """{match_id: import time}. One stats import = one match."""
        stamps: dict[int, float] = {}
        for rows in self.rows_by_user.values():
            for row in rows:
                stamps[int(row["match"])] = float(row.get("imported_at", 0) or 0)
        return stamps

    def _checkpoints(self, db, guild_id: int) -> tuple[str, set[int], set[int]]:
        """Return (token, all_matches, matches_before_the_latest_matchday).

        Imports less than MATCHDAY_GAP_MINUTES apart are one matchday; a longer
        gap starts a new one. Arrows compare the standings before the latest
        matchday with the standings now, so several imports in one session
        never clash. After +lbreset they stay neutral until a new matchday starts.
        """
        stamps = self._match_times()
        if not stamps:
            return "day:none", set(), set()
        ordered = sorted(stamps.items(), key=lambda item: (item[1], item[0]))
        gap = MATCHDAY_GAP_MINUTES * 60
        day_start = ordered[0][1]
        last = ordered[0][1]
        for _, ts in ordered[1:]:
            if ts - last > gap:
                day_start = ts
            last = ts
        everything = {m for m, _ in ordered}
        before = {m for m, ts in ordered if ts < day_start}

        row = db.execute("SELECT ts FROM lb_rank_reset WHERE guild_id = ?", (guild_id,)).fetchone()
        if row and day_start <= float(row[0]):
            before = set()  # reset after this matchday began: show neutral markers
        return f"day:{day_start}", everything, before

    def _rows_in(self, match_ids: set[int]) -> dict[int, list[dict]]:
        result: dict[int, list[dict]] = {}
        for uid, rows in self.rows_by_user.items():
            kept = [row for row in rows if int(row["match"]) in match_ids]
            if kept:
                result[int(uid)] = kept
        return result

    def _rank_deltas(self, computed: list[tuple[int, Any]]) -> dict[int, int | None]:
        """Movement markers (previous rank - current rank) for one statistic.

        Arrows describe the latest matchday (see _checkpoints) and opening +lb
        never changes them:

        * Match-based statistics are rebuilt from the match history: rank before
          the latest matchday vs rank now.
        * Batter-catch statistics have no match history, so their ranks are
          saved and the arrows refreshed the first time +lb is opened after a
          new matchday starts.
        """
        cache_key = (self.competition, self.category, self.metric_key)
        if cache_key in self._rank_delta_cache:
            return self._rank_delta_cache[cache_key]

        db = getattr(self.cog.bot, "db", None)
        neutral = {int(uid): 0 for uid, _ in computed}
        if db is None:
            result: dict[int, int | None] = {uid: None for uid in neutral}
            self._rank_delta_cache[cache_key] = result
            return result

        guild_id = int(self.ctx.guild.id)
        try:
            _ensure_rank_tables(db)
            token, latest_ids, previous_ids = self._checkpoints(db, guild_id)
            current = {int(uid): rank for rank, (uid, _) in enumerate(computed, start=1)}

            if self.metric_key not in BATTER_IMPACT_KEYS:
                result = dict(neutral)
                if previous_ids:
                    latest_rank = {int(uid): r for r, (uid, _) in
                                   enumerate(self._generic_ranking(self._rows_in(latest_ids)), start=1)}
                    previous_rank = {int(uid): r for r, (uid, _) in
                                     enumerate(self._generic_ranking(self._rows_in(previous_ids)), start=1)}
                    result = {
                        uid: (previous_rank[uid] - latest_rank[uid]
                              if uid in previous_rank and uid in latest_rank else 0)
                        for uid in neutral
                    }
            else:
                scope = (guild_id, f"{rank_scope(self.competition)}:{self.category}", self.metric_key)
                state_row = db.execute(
                    "SELECT fingerprint FROM lb_rank_state "
                    "WHERE guild_id = ? AND category = ? AND metric_key = ?", scope
                ).fetchone()
                if state_row and state_row[0] == token:
                    saved_rows = db.execute(
                        "SELECT user_id, delta FROM lb_rank_display_delta "
                        "WHERE guild_id = ? AND category = ? AND metric_key = ?", scope
                    ).fetchall()
                    saved = {int(row[0]): int(row[1]) for row in saved_rows}
                    result = {uid: saved.get(uid, 0) for uid in current}
                else:
                    previous: dict[int, int] = {}
                    if state_row:  # a new matchday started since the last snapshot
                        previous = {int(row[0]): int(row[1]) for row in db.execute(
                            "SELECT user_id, rank FROM lb_rank_history "
                            "WHERE guild_id = ? AND category = ? AND metric_key = ?", scope
                        ).fetchall()}
                    result = {uid: (previous[uid] - rank if uid in previous else 0)
                              for uid, rank in current.items()}
                    _save_rank_state(db, scope, token, current, result)
                    db.commit()
        except Exception as exc:
            print(f"[lb] Could not update rank history: {type(exc).__name__}: {exc}")
            result = {int(uid): None for uid, _ in computed}

        self._rank_delta_cache[cache_key] = result
        return result

    async def make_payload(self) -> tuple[discord.Embed | None, discord.File | None]:
        """(embed, None) for Fielding / Team Fielding, otherwise (None, card image file)."""
        guild = self.ctx.guild
        rows_by_user = self.rows_by_user
        computed = []
        if self.category == "Fielding":
            # Fielding data is loaded from the active competition's own records.
            active_competition = self.competition
            self.fielding_by_user = self.cog._fielding_rows(guild.id, active_competition)
            for uid, rec in self.fielding_by_user.items():
                if not _fielding_eligible(self.metric_key, rec):
                    continue
                computed.append((uid, _fielding_value(self.metric_key, rec)))
        elif self.category == "Team Fielding":
            # Re-read both databases on every render so new catches and roster changes show up.
            self.fielding_by_user = self.cog._fielding_rows(guild.id, self.competition)
            teams = _team_fielding(guild.id, self.fielding_by_user)
            self.team_names = {team_id: t["name"] for team_id, t in teams.items()}
            for team_id, t in teams.items():
                value = _team_value(self.metric_key, t, guild)
                if value is not None:
                    computed.append((team_id, value))
        elif self.metric_key in BATTER_IMPACT_KEYS:
            # Re-read the database on every render so owner edits/resets appear
            # when the leaderboard is refreshed, not only after a bot restart.
            active_competition = self.competition
            self.batter_impact_by_user = self.cog._batter_impact_rows(guild.id, active_competition)
            index = BATTER_IMPACT_KEYS[self.metric_key]
            for uid, rec in self.batter_impact_by_user.items():
                value = int(rec[index])
                if value > 0:
                    computed.append((uid, value))
        else:
            if self.metric_key == "fantasy":
                # Re-read the fielding totals for the active competition.
                active_competition = self.competition
                self.fielding_by_user = self.cog._fielding_rows(guild.id, active_competition)
            computed = self._generic_ranking(rows_by_user)
        computed.sort(key=lambda item: (_sort_key(self.metric_key, item[1]), item[0]))
        if self.category in EMBED_CATEGORIES:
            return self._classic_embed(computed), None

        # All image leaderboard metrics use saved rank snapshots. Match-based
        # metrics bootstrap their first snapshot from the standings before the
        # latest import session; batter-catch metrics start with a neutral baseline.
        rank_deltas = self._rank_deltas(computed)
        total = len(computed)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = max(0, min(self.page, pages - 1))
        first = self.page * PAGE_SIZE              # index of the first player on this page (shown in the gold box)
        current = computed[first + 1:first + PAGE_SIZE]
        is_team = self.category == "Team Fielding"
        key = self.metric_key

        async def entry(rank: int, uid: int, value: Any) -> dict:
            if is_team:
                return {"rank": rank, "name": self.team_names.get(uid, f"Team {uid}"),
                        "value": _display_plain(key, value), "avatar": None,
                        "delta": rank_deltas.get(uid)}
            member = guild.get_member(uid) if guild else None
            name = member.name if member else f"Unknown player ({str(uid)[-4:]})"
            return {"rank": rank, "name": name, "value": _display_plain(key, value),
                    "avatar": await self.cog.avatar_bytes(member), "delta": rank_deltas.get(uid)}

        author = self.ctx.author
        top, *rows, you_avatar = await asyncio.gather(
            entry(first + 1, *computed[first]) if computed else asyncio.sleep(0),
            *[entry(first + i + 2, uid, value) for i, (uid, value) in enumerate(current)],
            self.cog.avatar_bytes(author),
        )
        rows = list(rows)

        # The bottom YOU row: the person who ran +lb, wherever they rank in this statistic.
        you_uid = author.id
        if is_team:
            you_uid = next((tid for tid, info in _team_rosters(guild.id).items()
                            if author.id in info["members"]), None)
        you = {"rank": "-", "name": author.name, "value": "-",
               "avatar": you_avatar, "delta": None}
        for index, (uid, value) in enumerate(computed, start=1):
            if uid == you_uid:
                you.update(rank=index, value=_display_plain(key, value),
                           delta=rank_deltas.get(uid))
                if is_team:
                    you["name"] = self.team_names.get(uid, you["name"])
                break

        # Recent form: last five imported match performances, weighted toward wickets.
        watch_uid = None
        watch_score = None
        for uid, player_rows in self.rows_by_user.items():
            recent = player_rows[-5:]
            if not recent:
                continue
            score = sum(int(r["runs"]) + 20 * int(r["wickets"]) for r in recent)
            runs = sum(int(r["runs"]) for r in recent)
            wickets = sum(int(r["wickets"]) for r in recent)
            candidate = (score, runs, wickets, -int(uid))
            if score > 0 and (watch_score is None or candidate > watch_score):
                watch_score, watch_uid = candidate, uid
        watch_member = guild.get_member(watch_uid) if guild and watch_uid is not None else None
        watch_name = watch_member.name if watch_member else (
            f"Player {str(watch_uid)[-4:]}" if watch_uid is not None else "—"
        )
        guild_icon = await self.cog.guild_icon_bytes(guild)
        page_text = f"PAGE {self.page + 1}/{pages}"
        from .h2h import render_png
        from .brand import display_brand
        png = await render_png(render_card, f"{competition_title(self)} • {self.category}", self.metric_label,
                               top, rows, you, page_text, guild_icon, watch_name, self.modern_background, display_brand(guild))
        for child in self.children:
            if isinstance(child, PageButton):
                child.disabled = (self.page == 0) if child.kind in ("first", "prev") else (self.page >= pages - 1)
        return None, discord.File(io.BytesIO(png), filename="leaderboard.jpg")

    async def refresh(self, interaction: discord.Interaction):
        if self.competition not in comps.catalog(self.cog.bot.db,self.ctx.guild.id):
            return await interaction.followup.send("Competition archived. Open a new leaderboard.",ephemeral=True)
        self._rebuild_items()
        embed, card = await self.make_payload()
        await interaction.message.edit(embed=embed, attachments=[card] if card else [], view=self)


def new_fantasy_ranking(rows_by_user, fielding_by_user):
    from .stats import fantasy_per_match_points
    ranked = [(uid, fantasy_per_match_points(rows)[2] +
               _fielding_fantasy_points(fielding_by_user.get(uid)))
              for uid, rows in rows_by_user.items() if rows]
    return sorted(ranked, key=lambda item: (-item[1], item[0]))


class FantasyCompetitionSelect(CompetitionSelect):
    async def callback(self, interaction):
        view = self.parent_view
        await interaction.response.defer()
        async with view.page_lock:
            if self.values[0] not in comps.catalog(view.cog.bot.db,view.ctx.guild.id):
                return await interaction.followup.send("Competition archived or unavailable.",ephemeral=True)
            view.load_competition(self.values[0])
            view.page = 0
            await view.update_card(interaction)


class FantasyPageButton(PageButton):
    async def callback(self, interaction):
        view = self.view
        await interaction.response.defer()
        async with view.page_lock:
            if self.kind == "first":
                view.page = 0
            elif self.kind == "prev":
                view.page -= 1
            elif self.kind == "next":
                view.page += 1
            else:
                view.page = 10 ** 9
            await view.update_card(interaction)


class NewFantasyView(LeaderboardView):
    def __init__(self, cog, ctx, competition, page):
        self.page_lock = asyncio.Lock()
        super().__init__(cog, ctx)
        self.load_competition(competition)
        self.page = page
        self._rebuild_items()

    def load_competition(self, competition):
        self.competition = competition
        self.category = "Fantasy Points"
        self.metric_key = "fantasy"
        self.metric_label = "Fantasy Points (New Formula)"
        db_competition = competition
        self.rows_by_user = self.cog._rows(self.ctx.guild.id, db_competition)
        self.fielding_by_user = self.cog._fielding_rows(self.ctx.guild.id, db_competition)

    def _rebuild_items(self):
        self.clear_items()
        self.add_item(FantasyCompetitionSelect(self))
        for kind in ("first", "prev", "next", "last"):
            self.add_item(FantasyPageButton(kind))

    def _generic_ranking(self, rows_by_user):
        return new_fantasy_ranking(rows_by_user, self.fielding_by_user)

    def _rank_deltas(self, computed):
        # Historical fielding snapshots are unavailable; don't show misleading arrows.
        return {uid: None for uid, _ in computed}

    async def update_card(self, interaction):
        self._rebuild_items()
        embed, card = await self.make_payload()
        await interaction.message.edit(embed=embed, attachments=[card] if card else [], view=self)


class LeaderboardCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.rows_by_user: dict[int, list[dict]] = {}
        self.fielding_by_user: dict[int, tuple[int, int]] = {}
        self.batter_impact_by_user: dict[int, tuple[int, int]] = {}
        self._avatar_cache: dict[str, bytes | None] = {}
        self.latest_match_id: int | None = None

    async def _asset_bytes(self, asset) -> bytes | None:
        if asset is None:
            return None
        if asset.key in self._avatar_cache:
            return self._avatar_cache[asset.key]
        try:
            data = await asset.replace(size=128, format="png", static_format="png").read()
        except Exception:
            data = None
        if len(self._avatar_cache) > 300:
            self._avatar_cache.clear()
        self._avatar_cache[asset.key] = data
        return data

    async def avatar_bytes(self, member) -> bytes | None:
        """Small PNG of a member's avatar, cached so flipping pages stays fast."""
        return await self._asset_bytes(member.display_avatar if member is not None else None)

    async def guild_icon_bytes(self, guild) -> bytes | None:
        """Fetch the server icon for the card's top-left corner."""
        return await self._asset_bytes(guild.icon if guild is not None else None)

    def _batter_impact_rows(self, guild_id: int, competition: str = "MAIN TOURNAMENT") -> dict[int, tuple[int, int]]:
        """{user_id: (catches_dropped, catches_taken)} as a batter, from batter_catch_events."""
        db = getattr(self.bot, "db", None)
        if db is None:
            return {}
        try:
            rows = db.execute(
                "SELECT user_id, SUM(result='dropped'), SUM(result='taken') "
                "FROM batter_catch_events WHERE guild_id = ? AND competition = ? GROUP BY user_id",
                (guild_id, competition),
            ).fetchall()
        except Exception:
            # batcatches may not have been loaded yet; keep the rest of +lb usable.
            return {}
        return {int(r[0]): (int(r[1] or 0), int(r[2] or 0)) for r in rows}

    def _fielding_rows(self, guild_id: int, competition: str = "MAIN TOURNAMENT") -> dict[int, tuple[int, int]]:
        """Fielding totals scoped to one competition."""
        db = getattr(self.bot, "db", None)
        if db is None:
            return {}
        try:
            if competition != comps.MAIN:
                rows = db.execute(
                    """SELECT f.user_id, SUM(f.catches_taken), SUM(f.catches_dropped)
                       FROM player_match_fielding f
                       JOIN stats_imports i ON i.source_message_id=f.source_message_id
                       WHERE i.guild_id=? AND i.competition=?
                       GROUP BY f.user_id""",
                    (guild_id, competition),
                ).fetchall()
                return {int(r[0]): (int(r[1] or 0), int(r[2] or 0)) for r in rows}
            rows = db.execute(
                "SELECT user_id, catches_caught, catches_dropped "
                "FROM fielding_stats WHERE guild_id = ?",
                (guild_id,),
            ).fetchall()
        except Exception:
            return {}
        return {int(r["user_id"]): (int(r["catches_caught"]), int(r["catches_dropped"])) for r in rows}

    @commands.command(name="lbreset", aliases=["resetlb", "lb-reset"])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def reset_leaderboard_ranks(self, ctx: commands.Context):
        """Set every image leaderboard's current standings as the new neutral baseline."""
        try:
            guild_id = int(ctx.guild.id)
            self.rows_by_user = self._rows(guild_id)
            self.fielding_by_user = self._fielding_rows(guild_id)
            self.batter_impact_by_user = self._batter_impact_rows(guild_id)
            db = getattr(self.bot, "db", None)
            if db is None:
                raise RuntimeError("Database connection is unavailable.")

            _ensure_rank_tables(db)
            db.execute(
                "INSERT INTO lb_rank_reset (guild_id, ts) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET ts = excluded.ts",
                (guild_id, time.time()),
            )

            # Batter-catch stats keep saved ranks: seed them with the current
            # positions and zero movement for both competitions independently.
            seeded = 0
            reset_scopes = [(key,LAST_GATE_METRICS if key==comps.GATE else METRICS) for key in comps.catalog(db,guild_id)]
            for competition_name, metric_groups in reset_scopes:
                competition_label = rank_scope(competition_name)
                self.rows_by_user = self._rows(guild_id, competition_name)
                self.fielding_by_user = self._fielding_rows(guild_id, competition_name)
                self.batter_impact_by_user = self._batter_impact_rows(guild_id, competition_name)
                reset_view = LeaderboardView(self,ctx)
                reset_view.competition = competition_name
                reset_view.rows_by_user = self.rows_by_user
                day_token = reset_view._checkpoints(db, guild_id)[0]
                competition_rows = self.batter_impact_by_user
                for category, metrics in metric_groups.items():
                    if category in EMBED_CATEGORIES:
                        continue
                    for metric_key, _label in metrics:
                        seeded += 1
                        if metric_key not in BATTER_IMPACT_KEYS:
                            continue
                        index = BATTER_IMPACT_KEYS[metric_key]
                        computed = [
                            (uid, int(rec[index]))
                            for uid, rec in competition_rows.items()
                            if int(rec[index]) > 0
                        ]
                        computed.sort(key=lambda item: (_sort_key(metric_key, item[1]), item[0]))
                        ranks = {int(uid): rank for rank, (uid, _) in enumerate(computed, start=1)}
                        _save_rank_state(
                            db,
                            (guild_id, f"{competition_label}:{category}", metric_key),
                            day_token,
                            ranks,
                            {uid: 0 for uid in ranks},
                        )

            db.commit()
            await ctx.reply(
                f"✅ Reset rank movement for **{seeded} leaderboard statistics**. "
                "All players show neutral markers now; the arrows will start moving again when a "
                f"new matchday begins (an import more than {MATCHDAY_GAP_MINUTES} minutes after the last one).",
                mention_author=False,
            )
        except Exception as exc:
            print(f"[lbreset] Failed: {type(exc).__name__}: {exc}")
            await ctx.reply(
                "❌ Couldn't reset leaderboard rankings. Check the bot console for the error.",
                mention_author=False,
            )

    def player_ranks(self, guild_id: int, competition: str, user_id: int) -> dict[str, int | None]:
        """Leaderboard position of one player for every statistic, exactly as +lb ranks them.

        {metric_key: rank}; the value is None when the player does not qualify
        (for example under the minimum-wickets rule). Used by the +stats card.
        """
        last_gate = competition == "THE LAST GATE"
        rows_by_user = self._rows(guild_id, competition)
        fielding = self._fielding_rows(guild_id, competition)

        def position(key, computed):
            computed.sort(key=lambda item: (_sort_key(key, item[1]), item[0]))
            for place, (uid, _value_) in enumerate(computed, start=1):
                if int(uid) == int(user_id):
                    return place
            return None

        ranks: dict[str, int | None] = {}
        for key in ("runs", "bat_avg", "strike_rate", "highest", "fifties", "hundreds",
                    "wickets", "bowl_avg", "bowl_sr", "economy", "best_figures", "overs", "fantasy"):
            computed = []
            for uid, rows in rows_by_user.items():
                if not _eligible(key, rows, last_gate):
                    continue
                value = _value(key, rows)
                if key == "fantasy":
                    value += _fielding_fantasy_points(fielding.get(uid))
                computed.append((uid, value))
            ranks[key] = position(key, computed)
        for key in ("fld_caught", "fld_dropped", "fld_eff"):
            computed = [(uid, _fielding_value(key, rec)) for uid, rec in fielding.items()
                        if _fielding_eligible(key, rec)]
            ranks[key] = position(key, computed)
        return ranks

    def _rows(self, guild_id: int, competition: str = "MAIN TOURNAMENT") -> dict[int, list[dict]]:
        db = getattr(self.bot, "db", None)
        if db is None:
            raise RuntimeError("The bot database connection is not available.")
        result: dict[int, list[dict]] = defaultdict(list)
        query = """SELECT p.source_message_id, p.user_id, p.runs, p.balls_faced, p.runs_conceded,
                          p.balls_bowled, p.wickets, p.not_out, i.imported_at
                   FROM player_match_stats p
                   JOIN stats_imports i ON i.source_message_id = p.source_message_id
                   WHERE i.guild_id = ? AND i.competition = ?
                   ORDER BY i.imported_at ASC, p.source_message_id ASC"""
        latest_match = None
        for row in db.execute(query, (guild_id, competition)).fetchall():
            latest_match = int(row["source_message_id"])   # rows are in import order, so the last one wins
            result[int(row["user_id"])].append({
                "match": int(row["source_message_id"]),
                "imported_at": float(row["imported_at"]),
                "runs": int(row["runs"]),
                "balls_faced": int(row["balls_faced"]),
                "runs_conceded": int(row["runs_conceded"]),
                "balls_bowled": int(row["balls_bowled"]),
                "wickets": int(row["wickets"]),
                "not_out": int(row["not_out"]),
            })
        self.latest_match_id = latest_match
        return result

    @commands.command(name="fantasylb")
    @commands.guild_only()
    async def fantasy_leaderboard(self, ctx, *, arguments: str = ""):
        """New per-match fantasy leaderboard: +fantasylb [competition] [page]."""
        competition = comps.resolve(self.bot.db,ctx.guild.id,arguments.strip())
        page = 1
        if competition is None:
            parts = arguments.rsplit(maxsplit=1)
            if parts and parts[-1].isdigit() and len(parts[-1])<=9:
                page=int(parts[-1])
                competition=comps.resolve(self.bot.db,ctx.guild.id,parts[0].strip(" |") if len(parts)==2 else "")
        if competition is None or page<1:
            return await ctx.reply("Use +fantasylb [competition] [page]. See +competition list.",mention_author=False)
        view = NewFantasyView(self, ctx, competition, page - 1)
        async with ctx.typing():
            embed, card = await view.make_payload()
        view.message = await ctx.send(embed=embed, file=card, view=view)

    @commands.command(name="lb", aliases=["leaderboard", "leaderboards"])
    @commands.guild_only()
    async def leaderboard(self, ctx: commands.Context, *, competition: str = ""):
        try:
            self.rows_by_user = self._rows(ctx.guild.id, "MAIN TOURNAMENT")
            self.fielding_by_user = self._fielding_rows(ctx.guild.id, "MAIN TOURNAMENT")
            self.batter_impact_by_user = self._batter_impact_rows(ctx.guild.id, "MAIN TOURNAMENT")
            view = LeaderboardView(self, ctx)
            key = comps.resolve(self.bot.db,ctx.guild.id,competition)
            if key is None:
                return await ctx.reply("Unknown or archived competition. See +competition list.",mention_author=False)
            view.competition=key
            view.metrics=LAST_GATE_METRICS if key==comps.GATE else METRICS
            view.rows_by_user=self._rows(ctx.guild.id,key)
            view.fielding_by_user=self._fielding_rows(ctx.guild.id,key)
            view.batter_impact_by_user=self._batter_impact_rows(ctx.guild.id,key)
            view._rebuild_items()
            async with ctx.typing():
                embed, card = await view.make_payload()
            message = await ctx.send(embed=embed, file=card, view=view)
            view.message = message
        except Exception as exc:
            print(f"[lb] Failed to generate leaderboard: {type(exc).__name__}: {exc}")
            await ctx.send("I couldn't generate the leaderboard. Check the bot console for the error.")

    @commands.command(name="testlb")
    @commands.guild_only()
    async def test_leaderboard(self, ctx: commands.Context, *, competition: str = ""):
        """Preview the experimental glass background without changing +lb."""
        try:
            self.rows_by_user = self._rows(ctx.guild.id, "MAIN TOURNAMENT")
            self.fielding_by_user = self._fielding_rows(ctx.guild.id, "MAIN TOURNAMENT")
            self.batter_impact_by_user = self._batter_impact_rows(ctx.guild.id, "MAIN TOURNAMENT")
            view = LeaderboardView(self, ctx, modern_background=True)
            key = comps.resolve(self.bot.db,ctx.guild.id,competition)
            if key is None:
                return await ctx.reply("Unknown or archived competition. See +competition list.",mention_author=False)
            view.competition=key
            view.metrics=LAST_GATE_METRICS if key==comps.GATE else METRICS
            view.rows_by_user=self._rows(ctx.guild.id,key)
            view.fielding_by_user=self._fielding_rows(ctx.guild.id,key)
            view.batter_impact_by_user=self._batter_impact_rows(ctx.guild.id,key)
            view._rebuild_items()
            async with ctx.typing():
                embed, card = await view.make_payload()
            message = await ctx.send(embed=embed, file=card, view=view)
            view.message = message
        except Exception as exc:
            print(f"[testlb] Failed to generate leaderboard preview: {type(exc).__name__}: {exc}")
            await ctx.send("I couldn't generate the test leaderboard. Check the bot console for the error.")


async def setup(bot: commands.Bot):
    await bot.add_cog(LeaderboardCog(bot))
