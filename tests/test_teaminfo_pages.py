"""Phase 2: +teaminfo pages (overview, stats, squad cards, history) and competition scoping."""
import asyncio
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

from cogs.rendering import premium_image as art, teaminfo_image as ti
from tests.teaminfo_fixture import png, team_data


def page(renderer, number):
    image = Image.open(io.BytesIO(renderer.render(number)))
    return image


class RendererTest(unittest.TestCase):
    def test_roster_preview_fits_the_configured_maximum(self):
        data = team_data(players=100, long_names=True)
        with patch.object(ImageDraw.ImageDraw, "text") as draw:
            ti._page_roster(data, ti._theme(data), {}, 26)
        ranks = [call.args[0] for call in draw.call_args_list
                 if len(call.args) > 1 and str(call.args[1]).isdigit()]
        self.assertEqual(len(ranks), 100)
        self.assertTrue(all(50 <= x <= 1550 and 324 <= y <= 852 for x, y in ranks))

    def test_all_pages_render_at_standard_size_for_each_ranking_method(self):
        for method in ("tiebreak", "rpwr", "nrr"):
            r = ti.TeamPageRenderer(team_data(method=method))
            for n in range(1, r.page_count + 1):
                self.assertEqual(page(r, n).size, (ti.W, ti.H), (method, n))

    def test_pagination_counts(self):
        r = ti.TeamPageRenderer(team_data(players=14))        # 4 + 4 + 4 + 2 cards, 4 stages -> 2 history pages
        self.assertEqual((r.squad_pages, r.history_pages), (4, 2))
        self.assertEqual(r.page_count, 2 + 4 + 2)
        self.assertEqual(r.first_history, 7)
        r = ti.TeamPageRenderer(team_data(players=4, history=False))
        self.assertEqual((r.squad_pages, r.history_pages), (1, 1))
        r = ti.TeamPageRenderer(team_data(players=5))
        self.assertEqual(r.squad_pages, 2)
        r = ti.TeamPageRenderer(team_data(players=0))
        self.assertEqual(r.squad_pages, 1)                     # an empty squad still gets a page
        for n in range(1, r.page_count + 1):
            page(r, n)

    def test_squad_cards_keep_continuous_fantasy_ranks_with_four_per_page(self):
        r = ti.TeamPageRenderer(team_data(players=14))
        self.assertEqual([len(c) for c in r.chunks], [4, 4, 4, 2])
        order = [p["fantasy"] for chunk in r.chunks for p in chunk]
        self.assertEqual(order, sorted(order, reverse=True))
        with patch.object(ti, "_squad_card", wraps=ti._squad_card) as draw_card:
            page(r, r.first_squad + 1)
        self.assertEqual([call.args[3] for call in draw_card.call_args_list], [5, 6, 7, 8])

    def test_fielding_disabled_removes_every_fielding_element(self):
        on = ti._player_stat_rows(team_data()["players"][0], True)
        off = ti._player_stat_rows(team_data()["players"][0], False)
        labels = lambda rows: {c[0] for row in rows for c in row}
        self.assertIn("CATCHES", labels(on))
        self.assertNotIn("CATCHES", labels(off))
        self.assertNotIn("DROPPED", labels(off))
        self.assertEqual(len(team_data(fielding=False)["sections"]), 3)
        self.assertEqual(len(team_data(fielding=True)["sections"]), 4)
        # The remaining ranking panels expand into the fielding column's space.
        r_on, r_off = ti.TeamPageRenderer(team_data()), ti.TeamPageRenderer(team_data(fielding=False))
        self.assertNotEqual(r_on.render(2), r_off.render(2))
        right = page(r_off, 2).crop((1400, 300, 1540, 840)).getcolors(10 ** 6)
        self.assertGreater(len(right), 5)                      # content reaches the right edge

    def test_missing_stats_are_dashes_not_zeros(self):
        who = team_data()["players"][0]
        who.update(matches=0, runs=0, batted=False, wickets=0, bowled=False, catches=0, dropped=0,
                   bat_avg=0.0, strike_rate=0.0, economy=0.0, bowl_avg=None, best="—", fantasy=0.0, hs=0)
        cells = [c for row in ti._player_stat_rows(who, True) for c in row]
        self.assertTrue(all(value == "—" for _, value, _ in cells), cells)
        data = team_data(players=3)
        data["players"][1] = who
        r = ti.TeamPageRenderer(data)
        for n in range(1, r.page_count + 1):
            page(r, n)

    def test_bowling_average_needs_wickets(self):
        who = team_data()["players"][0]
        who.update(wickets=0, bowled=True)
        row = ti._player_stat_rows(who, False)[1]
        self.assertEqual(dict((c[0], c[1]) for c in row)["AVG"], "—")

    def test_logo_shapes_render_without_distortion_or_failure(self):
        for size in ((900, 300), (300, 900), (512, 512), (2400, 800), (64, 64)):
            data = team_data(logo_size=size)
            r = ti.TeamPageRenderer(data)
            for n in (1, 3, r.first_history):
                page(r, n)
        # contain keeps the whole wide logo: the badge centre column holds logo pixels, the rim stays background
        buf = io.BytesIO()
        Image.new("RGBA", (800, 100), (255, 0, 0, 255)).save(buf, "PNG")
        wide = ti._round_image(ti._open(buf.getvalue()), 200, contain=True)
        self.assertEqual(wide.getpixel((100, 100))[:3], (255, 0, 0))     # centre of the logo
        self.assertNotEqual(wide.getpixel((100, 30))[:3], (255, 0, 0))   # above the wide strip: not stretched/cropped to fill

    def test_transparent_and_missing_logo(self):
        data = team_data()
        data["logo"] = None
        ti.TeamPageRenderer(data).render(1)
        data["logo"] = b"not an image"
        ti.TeamPageRenderer(data).render(1)

    def test_long_names_do_not_overflow_the_cards(self):
        r = ti.TeamPageRenderer(team_data(long_names=True))
        for n in range(1, r.page_count + 1):
            page(r, n)

    def test_no_standing_and_no_history_render_empty_states(self):
        r = ti.TeamPageRenderer(team_data(standing=False, history=False))
        page(r, 1)
        page(r, r.first_history)
        self.assertEqual(r.history_chunks, [[]])

    def test_overview_shows_the_selected_metric_only(self):
        base = ti.TeamPageRenderer(team_data(method="tiebreak")).render(1)
        self.assertNotEqual(base, ti.TeamPageRenderer(team_data(method="rpwr")).render(1))
        self.assertNotEqual(ti.TeamPageRenderer(team_data(method="rpwr")).render(1),
                            ti.TeamPageRenderer(team_data(method="nrr")).render(1))
        data = team_data(method="nrr")
        data["standing"]["metric"] = "N/A"       # incomplete data shows N/A, never an invented number
        ti.TeamPageRenderer(data).render(1)

    def test_render_team_pages_returns_every_page(self):
        data = team_data(players=8)
        pages = ti.render_team_pages(data)
        self.assertEqual(len(pages), 3 + 2 + 2)

    def test_overview_renders_competition_ranks_and_only_enabled_leaders(self):
        for fielding in (False, True):
            data = team_data(fielding=fielding)
            with patch.object(ti, "_text", wraps=ti._text) as draw_text, \
                 patch.object(art, "watermark", wraps=art.watermark) as draw_rank:
                page(ti.TeamPageRenderer(data), 1)
            labels = {call.args[2] for call in draw_text.call_args_list}
            self.assertTrue({"TOP RUN SCORER", "TOP WICKET TAKER", "FANTASY LEADER", "COMP. #8",
                             "TEAM LEADERS", "CAPTAIN", "VICE-CAPTAIN"} <= labels)
            ranks = {call.args[1] for call in draw_rank.call_args_list}
            self.assertEqual(ranks, {"08", "02", "05", "03"} if fielding else {"08", "02", "05"})
            for label in ("TOP FIELDER", "CATCHES", "COMP. #3"):
                self.assertEqual(label in labels, fielding)
            self.assertTrue({"HOME", "HOME AREA", "TOURNAMENT SETUP"}.isdisjoint(labels))


class ScopingTest(unittest.TestCase):
    """Team statistics come from ONE competition and only from the players' team at match time."""

    def setUp(self):
        import cogs.teams.registration  # noqa: F401  (teams1 and teams3 import each other; teams1 is the entry point)
        from cogs.teams.membership import TeamCommandsB
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        team_db = sqlite3.connect(":memory:")
        team_db.row_factory = sqlite3.Row
        self.addCleanup(team_db.close)
        team_db.executescript("""
          CREATE TABLE team_players(team_id INTEGER,user_id INTEGER,added_at REAL);
          CREATE TABLE team_role_settings(team_id INTEGER, role_id INTEGER, enabled INTEGER);""")
        db.executescript("""
          CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,imported_by INTEGER,imported_at REAL,competition TEXT);
          CREATE TABLE player_match_stats(source_message_id INTEGER,user_id INTEGER,runs INTEGER,balls_faced INTEGER,runs_conceded INTEGER,balls_bowled INTEGER,wickets INTEGER,not_out INTEGER);
          CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);
          CREATE TABLE player_match_fielding(source_message_id INTEGER,user_id INTEGER,catches_taken INTEGER,catches_dropped INTEGER,opportunities INTEGER);
          CREATE TABLE fielding_stats(guild_id INTEGER,user_id INTEGER,catches_caught INTEGER,catches_dropped INTEGER);""")
        for source, comp, runs in ((1, "MAIN TOURNAMENT", 50), (2, "Season 4", 70), (3, None, 5)):
            db.execute("INSERT INTO stats_imports VALUES(?,?,?,?,?)", (source, 1, 0, 0, comp))
            db.execute("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", (source, 10, runs, 30, 0, 0, 0, 0))
            db.execute("INSERT INTO match_teams VALUES(?,?,?)", (source, 10, "Alpha"))
            db.execute("INSERT INTO player_match_fielding VALUES(?,?,?,?,?)", (source, 10, 2, 1, 3))
        db.execute("INSERT INTO stats_imports VALUES(9,2,0,0,'MAIN TOURNAMENT')")           # another server
        db.execute("INSERT INTO player_match_stats VALUES(9,10,999,30,0,0,0,0)")
        db.execute("INSERT INTO match_teams VALUES(9,10,'Alpha')")
        db.execute("INSERT INTO fielding_stats VALUES(1,10,77,7)")
        self.cog = TeamCommandsB()
        self.cog.db = team_db
        self.cog.bot = SimpleNamespace(db=db)
        self.team = {"name": "Alpha", "captain_id": 10, "vice_captain_id": None, "id": 1}
        self.addCleanup(db.close)

    def runs(self, competition=None):
        rows = (self.cog._team_stat_rows(1, self.team) if competition is None
                else self.cog._team_stat_rows(1, self.team, competition))
        return sum(r["runs"] for r in rows.get(10, []))

    def test_each_competition_has_its_own_statistics(self):
        self.assertEqual(self.runs(), 55)                  # default = main tournament (+ legacy NULL rows), as before
        self.assertEqual(self.runs("Season 4"), 70)
        self.assertEqual(self.runs("Nothing"), 0)

    def test_other_servers_are_never_mixed_in(self):
        self.assertNotIn(999, [r["runs"] for r in self.cog._team_stat_rows(1, self.team).get(10, [])])

    def test_fielding_is_scoped_and_the_global_aggregate_only_applies_to_main(self):
        main = self.cog._team_fielding_totals(1, self.team)
        season = self.cog._team_fielding_totals(1, self.team, "Season 4")
        self.assertEqual(main[10], (77, 7))                # aggregate table for the main tournament, as before
        self.assertEqual(season[10], (2, 1))               # only that season's match rows


    def test_overview_leaders_rank_against_the_competition_and_respect_catches_setting(self):
        from cogs.tournaments import comp_settings, competitions
        from cogs.statistics.lb import LeaderboardCog

        db = self.cog.bot.db
        competitions.rename(db, 1, "Season 4", "Summer Cup")
        db.execute("UPDATE player_match_stats SET runs_conceded=18, balls_bowled=12, wickets=2 WHERE source_message_id=2")
        for uid, conceded, wickets, catches in ((5, 100, 3, 0), (20, 18, 2, 8)):
            db.execute("INSERT INTO player_match_stats VALUES(2,?,70,30,?,12,?,0)", (uid, conceded, wickets))
            db.execute("INSERT INTO match_teams VALUES(2,?,'Beta')", (uid,))
            db.execute("INSERT INTO player_match_fielding VALUES(2,?,?,0,?)", (uid, catches, catches))
        lb = LeaderboardCog(self.cog.bot)
        team = dict(self.team, logo_url=None)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name="League",
                                                    get_member=lambda _: SimpleNamespace(name="Captain")))
        self.cog._team_logo_bytes = AsyncMock(return_value=None)
        self.cog._max_players = lambda _: 20

        for fielding in (False, True):
            settings = comp_settings.confirm(db, 1, "Season 4", ranking="nrr", fielding_enabled=fielding)
            standing = {"competition": "Season 4", "settings": settings}
            cogs = {"LeaderboardCog": lb, "PointsTable": SimpleNamespace(team_standing=lambda *_: standing,
                    team_history=lambda *_: [standing, {"competition": "MAIN TOURNAMENT"}])}
            self.cog.bot.get_cog = cogs.get
            data = asyncio.run(self.cog._team_profile_data(ctx, team, [10], fetch_avatars=False))
            ranks = {p["unit"]: p["rank"] for p in data["leaders"]}
            expected = {"RUNS": 2, "WICKETS": 2, "POINTS": 2 if fielding else 1}
            if fielding:
                expected["CATCHES"] = 2
            self.assertEqual(ranks, expected)
            self.assertEqual([p["value"] for p in data["leaders"][:2]], [70, 2])
            self.assertEqual(lb.player_ranks(1, "Season 4", 10, fielding_enabled=fielding)["fantasy"], ranks["POINTS"])
            sections = [section["title"] for section in data["sections"]]
            self.assertEqual(sections, ["BATTING", "BOWLING"] + (["FIELDING"] if fielding else []) + ["FANTASY"])
            self.assertEqual(data["sections"][-1]["top"][0]["player"]["uid"], 10)
            self.assertEqual(data["competition"], "Summer Cup")
            self.assertEqual([entry["competition_label"] for entry in data["history"]], ["Summer Cup"])
        self.assertFalse(self.cog.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name IN ('competition_settings', 'competition_catalog')").fetchone())

    def test_team_without_standing_uses_the_guild_default_on_the_bot_db(self):
        from cogs.tournaments import comp_settings, competitions
        db = self.cog.bot.db
        with db:
            competitions.ensure(db)
            db.execute("INSERT INTO competition_defaults VALUES(1, 'Season 4')")
        configured = comp_settings.confirm(db, 1, "Season 4", ranking="rpwr", fielding_enabled=False)
        self.cog.bot.get_cog = lambda _: None
        self.assertEqual(self.cog._team_profile_scope(SimpleNamespace(id=1), self.team), (None, configured))
        with self.assertRaises(comp_settings.NotConfigured):
            self.cog._team_profile_scope(SimpleNamespace(id=2), self.team)

    def test_settings_save_and_profile_cache_use_the_shared_database(self):
        from cogs.standings.setranking import RankingView, SetRanking
        from cogs.statistics.stats import Stats
        from cogs.teams import membership
        from cogs.tournaments import comp_settings

        async def exercise():
            db = self.cog.bot.db
            standing = {"competition": "Season 4", "points": 4}
            self.cog.bot.get_cog = {"PointsTable": SimpleNamespace(team_standing=lambda *_: standing)}.get
            guild = SimpleNamespace(id=1)
            author = SimpleNamespace(id=10, guild_permissions=SimpleNamespace(manage_guild=True))
            loading = SimpleNamespace(edit=AsyncMock())
            ctx = SimpleNamespace(bot=self.cog.bot, guild=guild, author=author, send=AsyncMock(return_value=loading))
            self.cog._resolve_team = lambda *_: (dict(self.team, logo_url=None), None)
            self.cog._username = lambda *_: "Captain"
            self.cog._max_players = lambda _: 15
            self.cog._team_profile_data = AsyncMock()
            membership.invalidate_profile_cache(1)
            self.addCleanup(membership.invalidate_profile_cache, 1)

            async def open_profile():
                await self.cog.team_info.callback(self.cog, ctx, team_name="Alpha")
                return loading.edit.call_args.kwargs

            before = await open_profile()
            self.assertEqual(before["content"], comp_settings.ADMIN_MESSAGE)
            self.cog._team_profile_data.assert_not_called()
            save = RankingView(SetRanking(self.cog.bot), author.id, guild, "Season 4")
            self.addCleanup(save.stop)
            save.draft.update(ranking="nrr", fielding_enabled=False)
            await save.save.callback(SimpleNamespace(guild=guild, user=author,
                                                     response=SimpleNamespace(edit_message=AsyncMock())))
            with patch.object(membership, "_controlled_team_render", new=AsyncMock(
                    return_value=SimpleNamespace(page_count=3))) as render:
                first = await open_profile()
                self.addCleanup(first["view"].stop)
                self.assertIsNone(first["content"])
                self.assertFalse(first["view"].settings.fielding_enabled)
                self.addCleanup((await open_profile())["view"].stop)
                self.assertEqual(render.await_count, 1)

                standing = dict(standing, points=6)
                self.addCleanup((await open_profile())["view"].stop)
                self.assertEqual(render.await_count, 2)

                Stats.store_import(SimpleNamespace(db=db), 6, 1, 10, "Season 4", [(10, 26, 12, 0, 0, 0, 0)])
                self.addCleanup((await open_profile())["view"].stop)
                self.assertEqual(render.await_count, 3)

                comp_settings.confirm(db, 1, "Season 4", fielding_enabled=True)
                interaction = SimpleNamespace(user=author, followup=SimpleNamespace(send=AsyncMock()))
                self.assertFalse(await membership._current_profile_settings(interaction, ctx, first["view"].settings))
                self.assertIn("settings changed", interaction.followup.send.call_args.args[0])

        asyncio.run(exercise())

    def test_active_scope_and_archived_planner_history_use_their_mapped_competitions(self):
        from cogs.tournaments import comp_settings, competitions, tournament_admin, tournament_planner as planner

        db = self.cog.bot.db
        past_key = competitions.create(db, 1, "Old Cup stats")
        comp_settings.confirm(db, 1, past_key, ranking="rpwr", fielding_enabled=True)
        competitions.archive(db, 1, past_key)
        current_settings = comp_settings.confirm(db, 1, "Season 4", ranking="nrr", fielding_enabled=False)
        guild = SimpleNamespace(id=1, name="League", get_member=lambda _: SimpleNamespace(name="Captain"))
        self.cog._team_logo_bytes = AsyncMock(return_value=None)
        self.cog._max_players = lambda _: 20

        def plan(name, method):
            return planner.validate_plan(name, ["Alpha", "Beta"], [
                dict(competition=name, name="Groups", source="all", kind="league",
                     groups=1, legs=1, top=1, ranking=method),
            ])

        with tempfile.TemporaryDirectory() as tmp:
            store = planner.TournamentStore(Path(tmp) / "planner.db")
            admin = tournament_admin.TournamentAdmin(self.cog.bot, store)
            self.cog.bot.get_cog = {"TournamentAdmin": admin}.get
            old = plan("Old Cup", "rpwr")
            old["stats_competitions"] = {"old cup": past_key}
            store.create(1, old)
            sid, rev, _ = store.current(1)
            store.create(1, plan("Current Cup", "nrr"), expected=(sid, rev))
            admin.flow.put(1, "competition:old cup", "Season 4")   # Later guild-wide remap must not retarget history.
            admin.flow.put(1, "competition:current cup", "Season 4")
            standing, settings = self.cog._team_profile_scope(guild, self.team)
            self.assertEqual(settings, current_settings)
            self.assertEqual(standing["method"], "nrr")
            data = asyncio.run(self.cog._team_profile_data(SimpleNamespace(guild=guild),
                               dict(self.team, logo_url=None), [10], fetch_avatars=False, scope=(standing, settings)))
            self.assertEqual([(entry["season"], entry["method"]) for entry in data["history"]],
                             [("Current Cup", "nrr"), ("Old Cup", "rpwr")])


if __name__ == "__main__":
    unittest.main()


class StandingHistoryTest(unittest.TestCase):
    """team_standing / team_history on the legacy +points tables (same scaffold as the ranking tests)."""

    def setUp(self):
        from tests import test_ranking_rpwr as base
        self.base = base
        base.LegacyPointsTest.setUp(self)
        self.add_match = lambda *a, **k: base.LegacyPointsTest.add_match(self, *a, **k)

    def test_standing_carries_the_selected_method_and_metric(self):
        from cogs.standings import ranking
        from cogs.tournaments import comp_settings
        from cogs.matches import match_scores as ms
        entry = self.cog.team_standing(1, "Alpha")
        self.assertEqual((entry["method"], entry["metric"], entry["rank"], entry["of"]), ("tiebreak", None, 1, 3))
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "rpwr")
        self.add_match(1, "Alpha", "Gamma", 100, 80)
        self.add_match(2, "Alpha", "Gamma", 100, 80)
        entry = self.cog.team_standing(1, "Alpha")
        self.assertEqual(entry["method"], "rpwr")
        self.assertNotIn(entry["metric"], (None, "N/A"))
        # Missing statistics for one of Beta's matches: N/A, never an invented number.
        self.assertEqual(self.cog.team_standing(1, "Beta")["metric"], "N/A")
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "nrr")
        self.assertEqual(self.cog.team_standing(1, "Alpha")["method"], "nrr")
        self.assertEqual(self.cog.team_standing(1, "Nobody"), None)

    def test_standing_uses_the_competitions_own_points_scheme(self):
        from cogs.tournaments import comp_settings
        self.assertEqual(self.cog.team_standing(1, "Alpha")["points"], 4)
        comp_settings.set_points_preset(self.db, 1, "MAIN TOURNAMENT", "3-0-1-1", 9)
        self.assertEqual(self.cog.team_standing(1, "Alpha")["points"], 6)
        self.assertEqual(self.cog.team_standing(1, "Alpha")["settings"].win_points, 3)

    def test_history_lists_stage_rank_and_recorded_scorecards_only_for_this_team(self):
        from cogs.matches import match_scores as ms
        rec = ms.parse_form("Alpha", "Gamma", "150/6 20.0", "120/10 18.2", "20", "B", "A")
        ms.record(self.db, 1, "MAIN TOURNAMENT", ms.legacy_scope("stage 1"), "k1", rec, 7)
        other = ms.parse_form("Beta", "Gamma", "90/3 10.0", "89/9 10.0", "10", "none", "A")
        ms.record(self.db, 1, "MAIN TOURNAMENT", ms.legacy_scope("stage 1"), "k2", other, 7)
        ms.record(self.db, 1, "OTHER COMP", ms.legacy_scope("stage 1"), "k3", rec, 7)    # other competition
        ms.record(self.db, 2, "MAIN TOURNAMENT", ms.legacy_scope("stage 1"), "k4", rec, 7)  # other server
        history = self.cog.team_history(1, "Alpha")
        self.assertEqual(len(history), 1)
        entry = history[0]
        self.assertEqual((entry["rank"], entry["won"], entry["lost"]), (1, 2, 0))
        self.assertEqual(entry["matches"], [{"opp": "Gamma", "result": "W", "own": "150/6", "theirs": "120/10"}])
        gamma = self.cog.team_history(1, "Gamma")[0]["matches"]
        self.assertEqual([(m["opp"], m["result"]) for m in gamma], [("Alpha", "L"), ("Beta", "L")])
        self.assertEqual(self.cog.team_history(1, "Nobody"), [])
        self.assertEqual(self.cog.team_history(2, "Alpha"), [])

    def test_history_keeps_the_archived_stage_competition(self):
        from contextlib import closing
        from cogs.matches import match_scores as ms
        from cogs.tournaments import comp_settings, competitions
        key = competitions.create(self.db, 1, "Stage 1")
        with closing(self.groups.connect_group_db()) as conn, conn:
            conn.execute("DELETE FROM legacy_stage_competitions WHERE guild_id=1")
        comp_settings.confirm(self.db, 1, key, ranking="rpwr", fielding_enabled=False, win_points=3)
        score = ms.parse_form("Alpha", "Gamma", "150/6 20.0", "120/10 18.2", "20", "B", "A")
        ms.record(self.db, 1, key, ms.legacy_scope("stage 1"), "fixture", score, 7)
        competitions.archive(self.db, 1, key)
        entry = self.cog.team_history(1, "Alpha")[0]
        self.assertEqual((entry["competition"], entry["method"], entry["points"]), (key, "rpwr", 6))
        self.assertEqual(self.cog._stage_link(1, "stage 1"), (key, "stage 1"))

    def test_default_change_and_ambiguous_legacy_scope(self):
        from contextlib import closing
        from cogs.matches import match_scores as ms
        from cogs.tournaments import competitions
        other = competitions.create(self.db, 1, "New default")
        with self.db:
            self.db.execute("INSERT INTO competition_defaults VALUES (1,?)", (other,))
        self.assertEqual(self.cog._stage_competition(1, "stage 1::a"), competitions.MAIN)
        with closing(self.groups.connect_group_db()) as conn, conn:
            conn.execute("DELETE FROM legacy_stage_competitions WHERE guild_id=1")
        self.assertIsNone(self.cog._stage_competition(1, "stage 1::a"))
        score = ms.parse_form("Alpha", "Gamma", "150/6 20.0", "120/10 18.2", "20", "B", "A")
        for index, key in enumerate((competitions.MAIN, other)):
            ms.record(self.db, 1, key, ms.legacy_scope("stage 1"), str(index), score, 7)
        self.assertIsNone(self.cog._stage_competition(1, "stage 1::a"))
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.cog.link_stage_competition(1, "stage 1", other)

    def test_renamed_stage_keeps_score_scope_even_if_old_name_is_reused(self):
        from contextlib import closing
        from cogs.tournaments.stage_rename import rename_stage

        with closing(self.groups.connect_group_db()) as conn:
            rename_stage(conn, 1, "stage 1", "Stage 1", "renamed", "Renamed", self.root / "p.db",
                         self.root / "absent-reserves.db")
            self.groups.register_stage(conn, 1, "Stage 1", competition="MAIN TOURNAMENT")
            conn.commit()
        self.assertEqual(self.cog._stage_link(1, "renamed"), ("MAIN TOURNAMENT", "stage 1"))
        self.assertNotEqual(self.cog._stage_link(1, "stage 1")[1], "stage 1")

    def test_score_picker_treats_the_legacy_stage_key_as_a_literal(self):
        from contextlib import closing
        from cogs.standings.recordscore import legacy_matches

        with closing(self.groups.connect_group_db()) as conn, conn:
            for stage, team in (("Round_A", "Beta"), ("RoundXA", "Gamma")):
                key = self.groups.register_stage(conn, 1, stage, competition="MAIN TOURNAMENT")
                conn.execute("INSERT INTO generated_fixtures "
                             "(guild_id,group_key,round_no,day_no,team_one,team_two,generated_at) "
                             "VALUES (1,?,1,1,'Alpha',?,'now')", (key + "::a", team))
        self.pts.set_active_stage(1, "round_a")
        bot = SimpleNamespace(db=self.db, get_cog=lambda _: self.cog)
        self.assertEqual([match["b"] for match in legacy_matches(bot, 1)], ["Beta"])


class PlannerHistoryTest(unittest.TestCase):
    def test_saved_stage_uses_official_ranking_and_recorded_results(self):
        from cogs.matches import match_scores
        from cogs.tournaments import tournament_bridge, tournament_planner as planner

        def make_season(method):
            plan = planner.validate_plan(f"{method} season", ["Alpha", "Beta"], [
                dict(competition="Cup", name="League", source="all", kind="league", groups=1, legs=1, top=1),
            ])
            stage = plan["stages"][0]
            stage["ranking"] = method
            planner.refresh(plan)
            match = stage["fixtures"][0]
            if method == "nrr":
                score = match_scores.parse_form("Alpha", "Beta", "150/6 20.0", "120/8 20.0", "20", "none", "A")
                planner.record_score(plan, match["id"], match_scores.payload(score))
            planner.record_result(plan, match["id"], "a" if match["a"] == "Alpha" else "b")
            return plan

        with tempfile.TemporaryDirectory() as tmp:
            store = planner.TournamentStore(Path(tmp) / "planner.db")
            old = make_season("nrr")
            old["stages"][0]["table_ranking"] = "rpwr"  # An alternate view never rewrites qualification history.
            store.create(1, old)
            store.create(2, make_season("nrr"))
            season, revision, _ = store.current(1)
            store.create(1, make_season("tiebreak"), expected=(season, revision))
            bot = SimpleNamespace(get_cog=lambda name: SimpleNamespace(store=store) if name == "TournamentAdmin" else None)
            current, past = tournament_bridge.team_history(bot, 1, " alpha ")
        self.assertEqual((past["method"], past["metric"], past["status"], past["rank"], past["points"]),
                         ("nrr", "+1.500", "Qualified", 1, 2))
        self.assertEqual(past["matches"], [{"opp": "Beta", "result": "W", "own": "150/6", "theirs": "120/8"}])
        self.assertEqual((current["method"], current["status"]), ("tiebreak", "Qualified"))
        self.assertEqual(current["matches"], [{"opp": "Beta", "result": "W", "own": None, "theirs": None}])
