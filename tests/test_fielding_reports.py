"""Fielding reports keep comparisons, history and rankings grounded in recorded data."""

import io
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from PIL import Image

from cogs.statistics import lb
from cogs.statistics.fielding import CatchTracker, FieldingImageView, _FdDesignView
from cogs.tournaments import comp_settings, competitions


class FieldingReportTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY, guild_id, imported_at, competition);
            CREATE TABLE player_match_fielding(source_message_id, user_id, opportunities, catches_taken, catches_dropped);
            CREATE TABLE match_teams(source_message_id, user_id, team_name);
            CREATE TABLE team_role_settings(team_id, enabled, role_id);
            INSERT INTO team_role_settings VALUES (22, 1, 300);
        """)
        bot = NS(db=db)
        board = lb.LeaderboardCog(bot)
        board.avatar_bytes = AsyncMock(return_value=None)
        bot.get_cog = {"LeaderboardCog": board, "TeamRegistration": NS(db=db)}.get
        self.tracker = CatchTracker(bot)
        self.players = {uid: NS(id=uid, display_name=f"Player {uid}") for uid in range(1, 8)}
        self.players[1].display_name = "Extra Long Display Name " * 5
        self.color = (209, 77, 52)
        self.guild = NS(id=1, name="Test League", get_member=self.players.get,
                        get_role=lambda role: NS(color=NS(value=1, to_rgb=lambda: self.color)) if role == 300 else None)
        self.ctx = NS(bot=bot, guild=self.guild, author=self.players[1])
        self.key = competitions.create(db, 1, "Spring Cup")
        comp_settings.confirm(db, 1, self.key, ranking="nrr", fielding_enabled=True)
        mock = patch.object(lb, "_team_rosters", return_value={22: {"name": "Current XI", "members": [1, 2, 3]}})
        mock.start()
        self.addCleanup(mock.stop)

    def _match(self, match_id, rows, sides=(), guild_id=1, competition=None):
        self.db.execute("INSERT INTO stats_imports VALUES (?,?,?,?)",
                        (match_id, guild_id, match_id * 86400, competition or self.key))
        self.db.executemany("INSERT INTO player_match_fielding VALUES (?,?,?,?,?)",
                            [(match_id, *row) for row in rows])
        self.db.executemany("INSERT INTO match_teams VALUES (?,?,?)",
                            [(match_id, *row) for row in sides])

    async def _data(self, page, user=1):
        return await self.tracker._fielding_report_data(self.ctx, self.players[user], self.key, page)

    async def test_recent_reports_use_recorded_opportunities_and_match_sides(self):
        self._match(1, [(1, 4, 1, 1)], [(1, "Previous XI"), (2, "Coastal XI"), (3, "coastal xi")])
        self._match(2, [(1, 0, 2, 0)], [(1, "Previous XI"), (2, "Coastal XI"), (3, "Third XI")])
        self._match(3, [(1, 1, 2, 1)], [(2, "Previous XI"), (3, "Coastal XI")])
        self._match(4, [(1, 50, 50, 0)], guild_id=2)
        self._match(5, [(1, 50, 50, 0)], competition=competitions.MAIN)

        data = await self._data("player")
        self.assertEqual((data["team"], data["team_color"]), ("Current XI", self.color))
        self.assertEqual((data["caught"], data["dropped"]), (5, 2))
        self.assertEqual(data["recent_totals"][:2], (5, 2))
        self.assertEqual([row["opportunities"] for row in data["recent"]], [None, None, 4])
        opponents = [row["opponent"] and row["opponent"].casefold() for row in data["recent"]]
        self.assertEqual(opponents, [None, None, "coastal xi"])

    async def test_unranked_player_keeps_a_team_benchmark(self):
        self._match(1, [(1, 1, 1, 0), (2, 5, 3, 2), (3, 0, 0, 0)])
        data = await self._data("team")
        self.assertIsNone(data["placement"])
        self.assertEqual((data["team_caught"], data["team_dropped"], data["average"]), (4, 2, 2))
        self.assertEqual(data["share"], 25)
        self.assertAlmostEqual(data["team_efficiency"], 66.67, places=2)
        self.assertEqual([row["rank"] for row in data["leaders"]], [1])

    async def test_server_ranks_ties_and_counts_only_observed_outcomes(self):
        self._match(1, [(1, 4, 3, 1), (2, 4, 3, 1), (3, 3, 2, 1), (4, 2, 0, 2), (5, 8, 0, 0)])
        data = await self._data("overview")
        self.assertEqual((data["tracked"], data["caught"], data["dropped"]), (4, 8, 5))
        self.assertEqual([row["rank"] for row in data["leaders"]], [1, 1, 3])
        self.assertEqual([row["team_color"] for row in data["leaders"]], [self.color] * 3)

    async def test_all_views_render_full_png_with_long_names_and_missing_avatars(self):
        self._match(1, [(1, 4, 3, 1), (2, 3, 3, 0), (3, 0, 0, 0)])
        for member in (self.players[1], self.players[6]):
            view = FieldingImageView(self.tracker, self.ctx, member)
            self.addCleanup(view.stop)
            self.assertEqual(view.active, "player")
            view.competition = self.key
            for active in ("player", "team", "overview"):
                with self.subTest(member=member.id, active=active):
                    view.active = active
                    _, attachment = await view.payload()
                    self.assertIsNotNone(attachment)
                    with attachment.fp, Image.open(attachment.fp) as graphic:
                        self.assertEqual((graphic.format, graphic.size), ("PNG", (1600, 900)))
                        graphic.verify()

    async def test_empty_server_renders(self):
        view = FieldingImageView(self.tracker, self.ctx)
        self.addCleanup(view.stop)
        view.active = "overview"
        view.competition = self.key
        _, attachment = await view.payload()
        self.assertIsNotNone(attachment)
        attachment.close()
        self.assertEqual((await self._data("overview"))["leaders"], [])

    async def test_legacy_preview_switch_highlights_visible_design(self):
        view = _FdDesignView(self.ctx, [b"design 1", b"design 2"])
        self.addCleanup(view.stop)
        interaction = NS(response=NS(edit_message=AsyncMock()))
        self.assertEqual(view.first.style, discord.ButtonStyle.primary)
        for index, (selected, inactive) in enumerate(((view.second, view.first), (view.first, view.second))):
            await selected.callback(interaction)
            self.assertEqual(selected.style, discord.ButtonStyle.primary)
            self.assertEqual(inactive.style, discord.ButtonStyle.secondary)
            attachment = interaction.response.edit_message.call_args.kwargs["attachments"][0]
            self.assertEqual(attachment.fp.getvalue(), view.pngs[1 - index])
            attachment.close()
