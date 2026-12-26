"""Exercise confirmed setup at the import, permission and leaderboard boundaries."""
import io
import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from cogs.tournaments import comp_settings as settings, competitions as comps
from cogs.statistics import lb
from cogs.standings import setranking
from cogs.statistics.stats import Stats


class SetupGateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY, guild_id, imported_by, imported_at, competition);
          CREATE TABLE player_match_stats(source_message_id, user_id, runs, balls_faced, runs_conceded, balls_bowled, wickets, not_out);
          CREATE TABLE player_match_fielding(source_message_id, user_id, opportunities, catches_taken, catches_dropped);
        """)
        self.bot = NS(db=db, get_cog=lambda name: None)
        self.author = NS(id=73, guild_permissions=NS(manage_guild=True))
        self.member = NS(id=74, guild_permissions=NS(manage_guild=False))
        self.guild = NS(id=1, name="Test League", get_member=lambda _: None)
        self.ctx = NS(bot=self.bot, guild=self.guild, author=self.author)
        self.key = comps.create(db, 1, "Configured Cup")

    def test_legacy_settings_and_defaults_require_confirmation(self):
        self.db.executescript("""
          CREATE TABLE competition_settings(guild_id INTEGER, competition TEXT, fielding_enabled INTEGER,
              match_format TEXT, scheduled_overs INTEGER, win_points INTEGER, loss_points INTEGER,
              tie_points INTEGER, nr_points INTEGER, updated_by INTEGER, updated_at REAL,
              PRIMARY KEY (guild_id, competition));
          INSERT INTO competition_settings VALUES(1, 'MAIN TOURNAMENT', 0, 'T10', 10, 3, 0, 1, 1, 73, 1.0);
        """)
        settings.update(self.db, 1, comps.MAIN, ranking="rpwr")
        with self.assertRaises(settings.NotConfigured):
            settings.require(self.db, 1, comps.MAIN)
        with self.assertRaises(settings.SettingsError):
            settings.confirm(self.db, 1, comps.MAIN, ranking="nrr")
        saved = settings.confirm(self.db, 1, comps.MAIN, ranking="nrr", fielding_enabled=False)
        self.assertEqual((saved.ranking, saved.fielding_enabled, saved.scheduled_overs, saved.win_points), ("nrr", False, 10, 3))
        self.assertTrue(saved.configured)
        self.assertFalse(settings.get(self.db, 2, comps.MAIN).configured)
        self.assertFalse(settings.get(self.db, 1, self.key).configured)

    def test_database_errors_are_not_missing_configuration(self):
        for table, column in (("competition_settings", "fielding_enabled"), ("ranking_settings", "method")):
            with self.subTest(table=table), closing(sqlite3.connect(":memory:")) as db:
                settings.confirm(db, 1, comps.MAIN, ranking="nrr", fielding_enabled=True)
                db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
                with self.assertRaisesRegex(sqlite3.OperationalError, column):
                    settings.require(db, 1, comps.MAIN)

    async def test_settings_command_and_save_reject_non_admin(self):
        cmd = setranking.SetRanking(self.bot)
        self.ctx.author, self.ctx.reply = self.member, AsyncMock()
        await cmd.set_ranking.callback(cmd, self.ctx)
        self.assertIn("Manage Server", self.ctx.reply.call_args.args[0])
        view = setranking.RankingView(cmd, self.author.id, self.guild, self.key)
        self.addCleanup(view.stop)
        response = NS(send_message=AsyncMock(), edit_message=AsyncMock())
        interaction = NS(guild=self.guild, user=self.member, response=response)
        self.assertFalse(await view.interaction_check(interaction))
        view.draft.update(ranking="nrr", fielding_enabled=True)
        await view.save.callback(interaction)
        self.assertFalse(settings.get(self.db, 1, self.key).configured)
        self.assertEqual(settings.setup_message(self.bot, self.guild, self.member), settings.MEMBER_MESSAGE)
        self.assertEqual(settings.setup_message(self.bot, self.guild, self.author), settings.ADMIN_MESSAGE)

    async def test_settings_save_surfaces_sqlite_read_failure(self):
        view = setranking.RankingView(setranking.SetRanking(self.bot), self.author.id, self.guild, self.key)
        self.addCleanup(view.stop)
        view.draft["ranking"] = "rpwr"
        interaction = NS(guild=self.guild, user=self.author,
                         response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
        with patch.object(settings, "get", side_effect=sqlite3.OperationalError("database is locked")):
            await view.save.callback(interaction)
        self.assertIn("database", interaction.response.send_message.call_args.args[0])
        interaction.response.edit_message.assert_not_called()
        self.assertEqual(view.draft, {"ranking": "rpwr"})

    def test_shared_import_rejects_defaults_and_preserves_recorded_catches(self):
        cog = NS(db=self.db)
        row = [(1, 40, 20, 0, 0, 0, 0)]
        counts = {1: {"taken": 2, "dropped": 1}}
        with self.assertRaises(settings.NotConfigured):
            Stats.store_import(cog, 1, 1, 73, self.key, row, counts)
        self.assertEqual(self.db.execute("SELECT count(*) FROM stats_imports").fetchone()[0], 0)
        settings.confirm(self.db, 1, self.key, ranking="nrr", fielding_enabled=True)
        Stats.store_import(cog, 1, 1, 73, self.key, row, counts)
        settings.confirm(self.db, 1, self.key, fielding_enabled=False)
        Stats.store_import(cog, 2, 1, 73, self.key, row, counts)
        self.assertEqual([tuple(r) for r in self.db.execute(
            "SELECT source_message_id, catches_taken, catches_dropped FROM player_match_fielding")], [(1, 2, 1)])
        self.assertEqual(len(Stats.get_player_rows(cog, 1, 1, self.key)), 2)

    async def test_import_dropdown_checks_the_requested_scope(self):
        from cogs.statistics.stats import CompetitionImportView
        settings.confirm(self.db, 1, self.key, ranking="tiebreak", fielding_enabled=False)
        view = CompetitionImportView(self.author.id, self.db, 1)
        self.addCleanup(view.stop)
        menu = view.children[0]
        response = NS(send_message=AsyncMock(), edit_message=AsyncMock())
        interaction = NS(client=self.bot, guild=self.guild, user=self.author, response=response)
        menu._values = [comps.MAIN]
        await menu.callback(interaction)
        response.send_message.assert_awaited_once_with(settings.ADMIN_MESSAGE, ephemeral=True)
        self.assertIsNone(view.choice)
        menu._values = [self.key]
        await menu.callback(interaction)
        self.assertEqual(view.choice, self.key)

    async def test_manual_import_reports_success_in_both_catches_modes(self):
        cog = Stats(self.bot)
        channel = NS(id=42, send=AsyncMock())
        self.guild.get_channel = lambda _: channel
        cog.get_raw_stats_report_channel_id = lambda _: channel.id
        cog.command_allowed = AsyncMock(return_value=True)
        cog._match_team_snapshot = lambda *_: {}
        self.author.mention = "<@73>"
        self.ctx.reply, self.ctx.send = AsyncMock(), AsyncMock()
        self.ctx.channel = channel
        self.bot.wait_for = AsyncMock(return_value=NS(content="2"))
        counts = {5: {"taken": 2, "dropped": 1}}
        cog.scan_recent_catches = AsyncMock(return_value=({5: 0}, counts, {5: 3}))

        for source_id, enabled in ((101, False), (102, True)):
            with self.subTest(catches=enabled):
                settings.confirm(self.db, 1, self.key, ranking="nrr", fielding_enabled=enabled)
                source = NS(id=source_id, guild=self.guild, channel=channel,
                            content="Match #12\nRaw statistics of the match:\n```python\n5,44,20,0,0,0,0\n```")
                cog.replied_message = AsyncMock(return_value=source)
                self.ctx.send.reset_mock()
                channel.send.reset_mock()
                with patch("cogs.statistics.stats.CompetitionImportView",
                           return_value=NS(choice=self.key, wait=AsyncMock())), patch(
                               "cogs.statistics.stats.CatchSyncView",
                               return_value=NS(choice=True, wait=AsyncMock())) as prompt:
                    await Stats.add_stats.callback(cog, self.ctx)
                    self.assertEqual(prompt.call_count, int(enabled))
                    self.assertIn("Imported **Configured Cup**", self.ctx.send.call_args.args[0])
                    self.assertEqual("Catch sync (2h)" in self.ctx.send.call_args.args[0], enabled)
                    self.assertEqual(channel.send.await_count, 3 if enabled else 2)   # no catch section when off
                    header = channel.send.call_args_list[0].kwargs["embed"].description
                    for expected in ("<@73>", f"/42/{source_id}", "**Imported players:** 1"):
                        self.assertIn(expected, header)
                    # Catch lines only exist while catches are on.
                    self.assertEqual("**Catch scan:** 2 hour(s)" in header, enabled)
                    self.assertEqual("Catch" in header, enabled)
                    await Stats.add_stats.callback(cog, self.ctx)
                    self.assertIn("already been imported", self.ctx.reply.call_args.args[0])
                    self.assertEqual(channel.send.await_count, 3 if enabled else 2)   # no catch section when off

        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT source_message_id, competition FROM stats_imports ORDER BY source_message_id")],
            [(101, self.key), (102, self.key)])
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT source_message_id, opportunities, catches_taken, catches_dropped FROM player_match_fielding")],
            [(102, 3, 2, 1)])

    async def test_legacy_automatic_import_checks_scope_before_fetching(self):
        from cogs.automation.automation import BotServices, StepError
        from cogs.statistics.stats import Stats
        cog = NS(db=self.db, _match_team_snapshot=Mock(return_value={}), scan_recent_catches=AsyncMock())
        cog.store_import = lambda *args: Stats.store_import(cog, *args)
        self.bot.get_cog, self.bot.user = lambda name: cog if name == "Stats" else None, NS(id=99)
        services = NS(bot=self.bot, guild=lambda _gid: self.guild, _stats_message=AsyncMock(return_value=NS(content="stats")),
                      cog=NS(core=NS(config=lambda *args: "24")))
        match = {"guild_id": 1}
        with self.assertRaisesRegex(StepError, "Run `\\+compsettings`, select this competition"):
            await BotServices.import_stats(services, match, 7, self.key)
        services._stats_message.assert_not_awaited()
        settings.confirm(self.db, 1, self.key, ranking="rpwr", fielding_enabled=False)
        with patch("cogs.statistics.stats.parse_raw_stats", return_value=[(1, 44, 20, 0, 0, 0, 0)]):
            await BotServices.import_stats(services, match, 7, self.key)
        cog.scan_recent_catches.assert_not_awaited()
        self.assertEqual(self.db.execute("SELECT competition FROM stats_imports").fetchone()[0], self.key)

    def test_legacy_automation_resolves_the_bound_stage_before_import(self):
        from cogs.automation.automation import BotServices, StepError
        points = NS(_stage_competition=Mock(return_value=self.key))
        service = NS(bot=NS(get_cog=lambda name: points if name == "PointsTable" else None))
        match = {"guild_id": 1, "stage_key": "group stage", "competition": comps.MAIN}
        self.assertEqual(BotServices.stats_competition(service, match), self.key)
        points._stage_competition.assert_called_once_with(1, "group stage")
        points._stage_competition.return_value = None
        with self.assertRaisesRegex(StepError, "linkstage"):
            BotServices.stats_competition(service, match)

    async def test_leaderboard_can_leave_unconfigured_default_and_reflows_after_save(self):
        settings.confirm(self.db, 1, self.key, ranking="nrr", fielding_enabled=True)
        for uid in range(1, 13):
            Stats.store_import(NS(db=self.db), uid, 1, 73, self.key, [(uid, 70 - uid, 20, 20, 12, uid, False)])
        cog = lb.LeaderboardCog(self.bot)
        view = lb.LeaderboardView(cog, self.ctx, premium=True)
        self.addCleanup(view.stop)
        self.assertEqual(view.competition, comps.MAIN)
        self.assertEqual(await view.make_payload(), (None, None))
        menu = next(item for item in view.children if isinstance(item, lb.CompetitionSelect))
        menu._values = [self.key]
        inter = NS(user=self.author, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()),
                   message=NS(edit=AsyncMock()))
        capture = Mock(return_value=b"rendered")
        with patch("cogs.statistics.lb.render_card", capture), patch("cogs.statistics.lb._team_rosters", return_value={}):
            await menu.callback(inter)
            self.assertEqual(view.competition, self.key)
            first = capture.call_args.args[3]
            self.assertEqual([entry["rank"] for entry in first], list(range(1, 11)))
            self.assertEqual([int(entry["value"]) for entry in first], list(range(69, 59, -1)))
            self.assertIn("Fielding", view.metrics)
            view.category, view.metric_key = "Fielding", "fld_caught"
            settings.confirm(self.db, 1, self.key, fielding_enabled=False)
            await view.refresh(inter)
            self.assertNotIn("Fielding", view.metrics)
            self.assertNotIn("Team Fielding", view.metrics)
            self.assertTrue(all(key not in lb.BATTER_IMPACT_KEYS for key, _ in view.metrics["Batting"]))
            self.assertEqual(view.metric_key, "runs")
            view.page = 1
            await view.refresh(inter)
            self.assertEqual([entry["rank"] for entry in capture.call_args.args[3]], [11, 12])

    async def test_compact_and_hd_share_ranks_and_competition_controls(self):
        self.author.name = "Requester"
        settings.confirm(self.db, 1, self.key, ranking="nrr", fielding_enabled=False)
        for uid in range(1, 13):
            Stats.store_import(NS(db=self.db), uid, 1, 73, self.key, [(uid, 70 - uid, 20, 0, 0, 0, False)])
        cog = lb.LeaderboardCog(self.bot)
        with patch("cogs.statistics.lb.render_card", return_value=b"hd") as hd, \
                patch("cogs.statistics.lb.render_compact", return_value=b"compact") as compact, \
                patch("cogs.statistics.lb._team_rosters", return_value={}):
            for premium in (False, True):
                view = lb.LeaderboardView(cog, self.ctx, competition=self.key, premium=premium)
                self.addCleanup(view.stop)
                self.assertNotIn("Fielding", view.metrics)
                view.page = 1
                _, card = await view.make_payload()
                self.assertEqual(card.filename, "leaderboard-hd.png" if premium else "leaderboard.jpg")
                card.close()
            self.assertEqual([compact.call_args.args[2], *compact.call_args.args[3]], hd.call_args.args[3])
            self.assertEqual([item["rank"] for item in hd.call_args.args[3]], [11, 12])

    async def test_fielding_report_switches_scope_and_respects_changes(self):
        import discord
        from cogs.statistics.fielding import CatchTracker, FieldingCompetitionMenu, FieldingImageView
        tracker = CatchTracker(self.bot)
        self.author.display_name = "The requester"
        self.guild.get_member = lambda uid: self.author if uid == self.author.id else None
        tracker._set_stats(1, self.author.id, 99, 9)
        settings.confirm(self.db, 1, self.key, ranking="nrr", fielding_enabled=True)
        Stats.store_import(NS(db=self.db), 81, 1, 73, self.key,
                           [(self.author.id, 40, 20, 0, 0, 0, False)],
                           {self.author.id: {"taken": 4, "dropped": 1}})
        view = FieldingImageView(tracker, self.ctx)
        self.addCleanup(view.stop)
        other = FieldingImageView(tracker, self.ctx, self.member)
        self.addCleanup(other.stop)
        self.assertEqual(other.player_button.label, "Player Fielding")
        self.assertEqual(view.active, "player")
        self.assertEqual([view.player_button.label, view.team_button.label, view.overview_button.label],
                         ["My Fielding", "Team Comparison", "Server Overview"])
        self.assertEqual(await view.payload(), (settings.ADMIN_MESSAGE, None))
        menu = next(child for child in view.children if isinstance(child, FieldingCompetitionMenu))
        menu._values = [self.key]
        interaction = NS(user=self.author, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()),
                         message=NS(edit=AsyncMock()))
        outsider = NS(user=self.member, response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(outsider))
        with patch("cogs.rendering.fielding_report.render_report", return_value=b"fielding") as render, \
                patch("cogs.statistics.lb._team_rosters", return_value={}):
            await menu.callback(interaction)
            key, player = render.call_args.args
            self.assertEqual(key, "player")
            self.assertEqual(view.player_button.style, discord.ButtonStyle.primary)
            self.assertTrue(view.player_button.disabled)
            self.assertEqual([match["caught"] for match in player["recent"]], [4])
            self.assertEqual(player["recent_totals"], (4, 1, 80.0))
            await view.overview_button.callback(interaction)
            key, overview = render.call_args.args
            self.assertEqual(key, "overview")
            self.assertTrue(view.overview_button.disabled)
            self.assertFalse(view.player_button.disabled)
            self.assertEqual((overview["tracked"], overview["caught"], overview["dropped"]), (1, 4, 1))
            await view.team_button.callback(interaction)
            self.assertEqual(render.call_args.args[0], "team")
            settings.confirm(self.db, 1, self.key, fielding_enabled=False)
            await view.player_button.callback(interaction)
            self.assertEqual(interaction.message.edit.call_args.kwargs["attachments"], [])
            self.assertEqual(interaction.message.edit.call_args.kwargs["content"],
                             "Catches are disabled for this competition.")
            self.assertEqual(render.call_count, 3)

    async def test_every_metric_reaches_hd_from_real_competition_data(self):
        from cogs.statistics.fielding import CatchTracker
        tracker = CatchTracker(self.bot)
        self.author.name = "Requester_with_a_long_username"
        self.guild.get_member = lambda uid: self.author if uid == self.author.id else None
        self.guild.get_role = lambda role_id: NS(color=NS(value=1, to_rgb=lambda: (44, 143, 239)))
        self.db.executescript("""
            CREATE TABLE batter_catch_events(user_id, guild_id, competition, result);
            CREATE TABLE team_role_settings(team_id, enabled, role_id);
            INSERT INTO team_role_settings VALUES(25, 1, 927);
        """)
        self.bot.get_cog = lambda name: NS(db=self.db) if name == "TeamRegistration" else None
        rosters = {25: {"name": "East Bay Cricket Club and Community Academy", "members": [self.author.id]}}
        cog = lb.LeaderboardCog(self.bot)
        with patch("cogs.statistics.lb._team_rosters", return_value=rosters), \
                patch.object(cog, "team_logos", new=AsyncMock(return_value={})) as logos, \
                patch("cogs.statistics.lb.render_card", wraps=lb.render_card) as render:
            for scope in (comps.MAIN, comps.GATE):
                settings.confirm(self.db, 1, scope, ranking="nrr", fielding_enabled=True)
                for i, runs in enumerate((0, 71, 147)):
                    mid = (1 if scope == comps.MAIN else 5) + i
                    Stats.store_import(NS(db=self.db), mid, 1, self.author.id, scope,
                                       [(self.author.id, runs, 20, 40, 24, 4, False)],
                                       {self.author.id: {"taken": 3, "dropped": 1}})
                tracker._set_stats(1, self.author.id, 9, 3)
                for result in ("taken", "dropped"):
                    self.db.execute("INSERT INTO batter_catch_events VALUES (?, 1, ?, ?)",
                                    (self.author.id, scope, result))
                view = lb.LeaderboardView(cog, self.ctx, competition=scope, premium=True)
                self.addCleanup(view.stop)
                for category, metrics in view.metrics.items():
                    for metric, label in metrics:
                        with self.subTest(scope=scope, category=category, metric=metric):
                            view.category, view.metric_key, view.metric_label = category, metric, label
                            logos.reset_mock()
                            _, card = await view.make_payload()
                            if category == "Team Fielding":
                                logos.assert_awaited_once()
                            else:
                                logos.assert_not_awaited()
                            self.assertIsNotNone(card)
                            with Image.open(io.BytesIO(card.fp.read())) as image:
                                self.assertEqual(image.size, (1920, 1080))
                            card.close()
                            drawn = render.call_args.args[3]
                            self.assertEqual(len(drawn), 1)
                            self.assertEqual(drawn[0]["rank"], 1)
                            self.assertEqual(render.call_args.kwargs["you"]["team_color"], (44, 143, 239))
                            if category == "Team Fielding":
                                self.assertTrue(drawn[0]["is_team"])
                                self.assertEqual(drawn[0]["name"], rosters[25]["name"])
