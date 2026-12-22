"""Phase 2: +teaminfo pages (overview, stats, squad cards, history) and competition scoping."""
import asyncio
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from cogs.rendering import teaminfo_image as ti
from tests.teaminfo_fixture import png, team_data


def page(renderer, number):
    image = Image.open(io.BytesIO(renderer.render(number)))
    return image


class RendererTest(unittest.TestCase):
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
            with patch.object(ti, "_text", wraps=ti._text) as draw_text:
                page(ti.TeamPageRenderer(data), 1)
            labels = {call.args[2] for call in draw_text.call_args_list}
            self.assertTrue({"TOP RUN SCORER", "TOP WICKET TAKER", "FANTASY LEADER", "COMP. #8",
                             "08", "TEAM LEADERS", "CAPTAIN", "VICE-CAPTAIN"} <= labels)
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
        db.executescript("""
          CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,imported_by INTEGER,imported_at REAL,competition TEXT);
          CREATE TABLE player_match_stats(source_message_id INTEGER,user_id INTEGER,runs INTEGER,balls_faced INTEGER,runs_conceded INTEGER,balls_bowled INTEGER,wickets INTEGER,not_out INTEGER);
          CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);
          CREATE TABLE player_match_fielding(source_message_id INTEGER,user_id INTEGER,catches_taken INTEGER,catches_dropped INTEGER);
          CREATE TABLE fielding_stats(guild_id INTEGER,user_id INTEGER,catches_caught INTEGER,catches_dropped INTEGER);
          CREATE TABLE team_players(team_id INTEGER,user_id INTEGER);""")
        for source, comp, runs in ((1, "MAIN TOURNAMENT", 50), (2, "Season 4", 70), (3, None, 5)):
            db.execute("INSERT INTO stats_imports VALUES(?,?,?,?,?)", (source, 1, 0, 0, comp))
            db.execute("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", (source, 10, runs, 30, 0, 0, 0, 0))
            db.execute("INSERT INTO match_teams VALUES(?,?,?)", (source, 10, "Alpha"))
            db.execute("INSERT INTO player_match_fielding VALUES(?,?,?,?)", (source, 10, 2, 1))
        db.execute("INSERT INTO stats_imports VALUES(9,2,0,0,'MAIN TOURNAMENT')")           # another server
        db.execute("INSERT INTO player_match_stats VALUES(9,10,999,30,0,0,0,0)")
        db.execute("INSERT INTO match_teams VALUES(9,10,'Alpha')")
        db.execute("INSERT INTO fielding_stats VALUES(1,10,77,7)")
        self.cog = TeamCommandsB()
        self.cog.db = db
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
        from cogs.tournaments import comp_settings
        from cogs.statistics.lb import LeaderboardCog

        db = self.cog.db
        db.execute("CREATE TABLE team_role_settings(team_id INTEGER, role_id INTEGER, enabled INTEGER)")
        db.execute("UPDATE player_match_stats SET runs_conceded=18, balls_bowled=12, wickets=2 WHERE source_message_id=2")
        for uid, conceded, wickets, catches in ((5, 100, 3, 0), (20, 18, 2, 8)):
            db.execute("INSERT INTO player_match_stats VALUES(2,?,70,30,?,12,?,0)", (uid, conceded, wickets))
            db.execute("INSERT INTO match_teams VALUES(2,?,'Beta')", (uid,))
            db.execute("INSERT INTO player_match_fielding VALUES(2,?,?,0)", (uid, catches))
        lb = LeaderboardCog(self.cog.bot)
        team = dict(self.team, logo_url=None)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1, name="League",
                                                    get_member=lambda _: SimpleNamespace(name="Captain")))
        self.cog._team_logo_bytes = AsyncMock(return_value=None)
        self.cog._max_players = lambda _: 20

        for fielding in (False, True):
            settings = comp_settings.confirm(db, 1, "Season 4", ranking="nrr", fielding_enabled=fielding)
            standing = {"competition": "Season 4", "settings": settings}
            cogs = {"LeaderboardCog": lb, "PointsTable": SimpleNamespace(team_standing=lambda *_: standing)}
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
