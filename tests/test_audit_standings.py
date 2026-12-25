"""A result the points table rejects must never be reported (or posted) as applied."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock
from unittest.mock import AsyncMock

from cogs.matches import match_scores as ms
from cogs.standings import points_table as pt
from cogs.tournaments import groups
from cogs.tournaments.qualify import Qualify

GUILD = 1
POST = "Match 7\n**Alpha vs Beta**\n**Alpha won by 5 runs**"


class PointsImportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        for patch in (mock.patch.object(pt, "GROUP_DB", root / "groups.db"),
                      mock.patch.object(pt, "POINTS_DB", root / "points.db"),
                      mock.patch.object(groups, "GROUP_DB", str(root / "groups.db")),
                      mock.patch.object(pt.bridge, "active", return_value=None),
                      mock.patch.object(pt.bridge, "reject_legacy", AsyncMock(return_value=False))):
            patch.start()
            self.addCleanup(patch.stop)
        with closing(groups.connect_group_db()) as db, db:
            db.execute("INSERT INTO tournament_stages VALUES (?,?,?,?)", (GUILD, "stage 1", "Stage 1", "2026"))
            db.execute("INSERT INTO group_styles VALUES (?,?,?,?)", (GUILD, "stage 1::a", "A", 0))
            for name in ("Alpha", "Beta"):
                db.execute("INSERT INTO team_groups VALUES (?,?,?,?,?,?)",
                           (GUILD, "stage 1::" + name.lower(), name, "stage 1::a", 1, "2026"))
        self.cog = pt.PointsTable(NS(user=NS(id=99), db=None))
        self.cog._allowed = AsyncMock(return_value=True)
        self.cog._sync_points_images = AsyncMock()
        self.cog._active_settings = lambda gid: NS(win_points=2, loss_points=0, points=lambda won, lost: won * 2)

    def context(self, content):
        self.post = NS(guild=NS(id=GUILD), author=NS(id=99), content=content, embeds=[], edit=AsyncMock())
        self.cog._get_replied_message = AsyncMock(return_value=self.post)
        return NS(guild=NS(id=GUILD), author=NS(id=5), reply=AsyncMock())

    def legacy_result(self):
        with closing(pt.connect_points_db()) as db, db:
            db.execute("INSERT INTO imported_match_results (guild_id,stage_scope,match_no,winner_team_key,"
                       "loser_team_key,imported_by) VALUES (?,?,?,?,?,?)", (GUILD, "", "7", "alpha", "beta", 1))

    async def test_conflict_is_not_reported_as_imported(self):
        self.legacy_result()
        ctx = self.context(POST)
        await self.cog._import_result_message(ctx, self.post, resync=False)
        text = ctx.reply.await_args.args[0]
        self.assertNotIn("✅", text)
        self.assertIn("conflicts", text)

    async def test_conflict_leaves_the_result_post_unchanged(self):
        self.legacy_result()
        for command, argument in ((self.cog.edit_result, "Beta"), (self.cog.edit_teams, "Beta vs Alpha")):
            with self.subTest(command=command.name):
                ctx = self.context(POST)
                await command.callback(self.cog, ctx, arguments=argument)
                self.post.edit.assert_not_awaited()
                self.assertIn("Nothing changed", ctx.reply.await_args.args[0])

    async def test_correction_without_history_is_refused_not_crashed(self):
        ctx = self.context(POST)
        await self.cog._import_result_message(ctx, self.post, resync=False)
        await self.cog.set_points.callback(self.cog, self.context(POST), arguments="Alpha 3 0")
        ctx = self.context(POST.replace("Alpha won", "Beta won"))
        await self.cog._import_result_message(ctx, self.post, resync=True)
        self.assertNotIn("✅", ctx.reply.await_args.args[0])
        with closing(pt.connect_points_db()) as db:
            wins = dict(db.execute("SELECT team_name_key, matches_won FROM team_points").fetchall())
        self.assertEqual(wins["stage 1::alpha"], 3)
        self.assertEqual(wins.get("stage 1::beta", 0), 0)

    async def test_recorded_tie_is_not_simulated_as_unplayed(self):
        self.cog.bot.db = sqlite3.connect(":memory:")
        self.cog._stage_competition = lambda *a, **k: "CUP"
        tie = ms.parse_form("Alpha", "Beta", "90/3 10", "90/4 10", "10", "none", "tie")
        ms.record(self.cog.bot.db, GUILD, "CUP", ms.legacy_scope("stage 1"), "k", tie, 9)
        context = self.cog._group_context(GUILD, "stage 1::a")
        qualify = NS(bot=NS(get_cog=lambda name: self.cog))
        _, _, remaining = Qualify._group(qualify, GUILD, "Alpha", {"stage 1::a": context})
        self.assertEqual(remaining, [])
