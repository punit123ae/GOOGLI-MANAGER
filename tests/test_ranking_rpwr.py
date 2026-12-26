"""RPWR calculation, ranking, automation integration and the new points-table design."""
import asyncio
import importlib
import importlib.util
import io
import sqlite3
import tempfile
import unittest
from contextlib import chdir, closing
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from cogs.standings import ranking
from cogs.tournaments import tournament_flow as flow, tournament_planner as p
from cogs.rendering import points_table_rpwr as design
from cogs.rendering.points_table_designs import on_shared_background
from tests.imagecheck import changed, empty, measure_grid

HAS_DISCORD = importlib.util.find_spec("discord") is not None
TEAMS = ["T1", "T2", "T3", "T4"]


def league_plan(method="rpwr", teams=TEAMS, top=2, groups=1):
    plan = p.validate_plan("Cup", list(teams), [dict(competition="Main", name="Groups", source="all", kind="league",
                                                      groups=groups, legs=1, top=top, ranking=method)])
    p.refresh(plan)
    return plan

# T1 beats T2,T4; T3 beats T1,T4; T2 beats T3; T4 beats T2 -> T1 and T3 tie on 4 points.
WINNERS = {frozenset(("T1", "T2")): "T1", frozenset(("T1", "T3")): "T3", frozenset(("T1", "T4")): "T1",
           frozenset(("T2", "T3")): "T2", frozenset(("T2", "T4")): "T4", frozenset(("T3", "T4")): "T3"}

def play_all(plan):
    for f in plan["stages"][0]["fixtures"]:
        f["winner"] = WINNERS[frozenset((f["a"], f["b"]))]
    p.refresh(plan)

def stats_for(plan, tuples, skip=()):
    """Attach the same per-match totals for every team to each fixture (one source per fixture)."""
    for i, f in enumerate(plan["stages"][0]["fixtures"], 1):
        if f["id"] in skip:
            continue
        totals = {t: dict(zip(("rs", "wl", "rc", "wt"), tuples[t])) for t in (f["a"], f["b"])}
        assert p.record_stats(plan, f["id"], 1000 + i, totals)

EQ = {"T1": (100, 5, 80, 5), "T2": (90, 5, 90, 5), "T3": (120, 5, 80, 5), "T4": (80, 5, 90, 5)}


class FormulaTest(unittest.TestCase):
    def test_example_from_specification(self):
        v = ranking.ratio(500, 20, 450, 25)
        self.assertEqual(v, Fraction(25, 18))
        self.assertEqual(ranking.display(v), "1.389")

    def test_cumulative_not_average_of_matches(self):
        m1, m2 = (100, 2, 50, 5), (50, 10, 100, 1)
        avg = (float(ranking.ratio(*m1)) + float(ranking.ratio(*m2))) / 2
        cumulative = ranking.ratio(*(a + b for a, b in zip(m1, m2)))
        self.assertEqual(cumulative, Fraction(150, 12) / Fraction(150, 6))
        self.assertNotAlmostEqual(float(cumulative), avg)

    def test_zero_wicket_conventions(self):
        self.assertEqual(ranking.ratio(100, 0, 50, 5), Fraction(100, 1) / Fraction(50, 5))     # lost 0 -> 1
        self.assertEqual(ranking.ratio(100, 5, 50, 0), Fraction(100, 5) / Fraction(50, 1))     # taken 0 -> 1
        self.assertEqual(ranking.ratio(100, 5, 0, 5), ranking.INF)                            # nothing conceded
        self.assertIsNone(ranking.ratio(0, 5, 0, 5))                                           # 0 / 0
        self.assertEqual(ranking.display(ranking.INF), "MAX")

    def test_missing_or_invalid_statistics_are_unavailable(self):
        for bad in ((None, 1, 1, 1), (1, None, 1, 1), (-1, 1, 1, 1), (1.5, 1, 1, 1)):
            self.assertIsNone(ranking.ratio(*bad))
        self.assertEqual(ranking.display(None), "N/A")

    def test_exact_equality_and_half_up_display(self):
        self.assertEqual(ranking.ratio(100, 5, 80, 5), ranking.ratio(200, 10, 160, 10))
        self.assertEqual(ranking.display(Fraction(2001, 2000)), "1.001")      # 1.0005 rounds half up
        self.assertEqual(ranking.display(Fraction(1, 3)), "0.333")

    def test_ordering_key(self):
        keys = sorted([ranking.sort_key(v) for v in (Fraction(1, 2), None, ranking.INF, Fraction(3, 2))])
        self.assertEqual(keys[0], (0, 0))
        self.assertEqual(keys[-1][1], ranking.INF)

    def test_team_value_requires_every_played_match(self):
        acc = {"rs": 100, "wl": 5, "rc": 80, "wt": 5, "matches": 2}
        self.assertIsNotNone(ranking.team_value(acc, 2))
        self.assertIsNone(ranking.team_value(acc, 3))      # a played match lacks statistics
        self.assertIsNone(ranking.team_value(acc, 1))      # statistics of a match not in this table
        self.assertIsNone(ranking.team_value(None, 1))
        self.assertIsNone(ranking.team_value(acc, 0))


class MatchTotalsTest(unittest.TestCase):
    ROWS = [(1, 30, 20, 10, 12, 1, 0), (2, 20, 15, 15, 12, 0, 1),     # team X
            (3, 25, 18, 30, 24, 2, 0), (4, 0, 0, 0, 0, 0, 0)]          # team Y; user 4 did not bat
    TEAM = {1: "X", 2: "X", 3: "Y", 4: "Y"}

    def test_totals_per_team(self):
        t = ranking.match_totals(self.ROWS, self.TEAM.get)
        self.assertEqual(t["X"], {"rs": 50, "wl": 1, "rc": 25, "wt": 1, "bf": 35, "bb": 24})     # user 2 not out
        self.assertEqual(t["Y"], {"rs": 25, "wl": 1, "rc": 30, "wt": 2, "bf": 18, "bb": 24})     # user 4 DNB is not a wicket

    def test_unknown_player_one_team_or_no_data_invalidates_match(self):
        self.assertIsNone(ranking.match_totals(self.ROWS, {1: "X", 2: "X", 3: "Y"}.get))
        self.assertIsNone(ranking.match_totals(self.ROWS[:2], self.TEAM.get))
        no_bowling = [(1, 30, 20, 0, 0, 0, 0), (3, 25, 18, 0, 0, 0, 0)]
        self.assertIsNone(ranking.match_totals(no_bowling, {1: "X", 3: "Y"}.get))


class LegacyTotalsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript("""
          CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,imported_by INTEGER,imported_at REAL,competition TEXT);
          CREATE TABLE player_match_stats(source_message_id INTEGER,user_id INTEGER,runs INTEGER,balls_faced INTEGER,runs_conceded INTEGER,balls_bowled INTEGER,wickets INTEGER,not_out INTEGER);
          CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);""")

    def add(self, source, guild, competition, rows, teams):
        self.db.execute("INSERT INTO stats_imports VALUES(?,?,?,?,?)", (source, guild, 0, 0, competition))
        self.db.executemany("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", [(source, *r) for r in rows])
        self.db.executemany("INSERT INTO match_teams VALUES(?,?,?)", [(source, u, t) for u, t in teams.items()])

    ROWS = [(1, 30, 20, 10, 12, 1, 0), (3, 25, 18, 30, 24, 2, 0)]
    TEAMS = {1: "Alpha", 3: "Beta"}

    def test_isolated_by_guild_and_competition_and_duplicates_ignored(self):
        self.add(1, 10, "MAIN TOURNAMENT", self.ROWS, self.TEAMS)
        self.add(2, 10, "MAIN TOURNAMENT", self.ROWS, self.TEAMS)            # identical re-post
        self.add(3, 99, "MAIN TOURNAMENT", [(1, 999, 20, 10, 12, 1, 0), (3, 1, 18, 30, 24, 2, 0)], self.TEAMS)  # other server
        self.add(4, 10, "THE LAST GATE", [(1, 888, 20, 10, 12, 1, 0), (3, 1, 18, 30, 24, 2, 0)], self.TEAMS)    # other competition
        t = ranking.legacy_team_totals(self.db, 10, "MAIN TOURNAMENT")
        self.assertEqual(t["alpha"], {"rs": 30, "wl": 1, "rc": 10, "wt": 1, "bf": 20, "bb": 12,
                                      "balls_known": True, "matches": 1})
        self.assertEqual(t["beta"]["matches"], 1)

    def test_import_without_team_snapshot_is_ignored(self):
        self.add(1, 10, "MAIN TOURNAMENT", self.ROWS, {1: "Alpha"})
        self.assertEqual(ranking.legacy_team_totals(self.db, 10, "MAIN TOURNAMENT"), {})

    def test_missing_tables_do_not_crash(self):
        self.assertEqual(ranking.legacy_team_totals(sqlite3.connect(":memory:"), 1, "X"), {})


class SettingsTest(unittest.TestCase):
    def test_per_guild_per_competition_and_all_methods(self):
        db = sqlite3.connect(":memory:")
        self.assertEqual(ranking.get_method(db, 1, "MAIN TOURNAMENT"), ranking.TIEBREAK)
        ranking.set_method(db, 1, "MAIN TOURNAMENT", ranking.RPWR, 5)
        ranking.set_method(db, 1, "THE LAST GATE", ranking.NRR, 5)
        self.assertEqual(ranking.get_method(db, 1, "MAIN TOURNAMENT"), ranking.RPWR)
        self.assertEqual(ranking.get_method(db, 1, "THE LAST GATE"), ranking.NRR)
        self.assertEqual(ranking.get_method(db, 2, "MAIN TOURNAMENT"), ranking.TIEBREAK)
        with self.assertRaises(ranking.RankingError):
            ranking.set_method(db, 1, "THE LAST GATE", "bogus")
        self.assertEqual(ranking.get_method(db, 1, "THE LAST GATE"), ranking.NRR)
        db.execute("UPDATE ranking_settings SET method='bogus'")
        self.assertEqual(ranking.get_method(db, 1, "MAIN TOURNAMENT"), ranking.TIEBREAK)   # unknown stored values fall back


class PlannerRankingTest(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(league_plan("nrr")["stages"][0]["ranking"], "nrr")
        with self.assertRaises(p.PlanError):
            league_plan("bogus")
        plan = p.validate_plan("K", TEAMS, [dict(competition="Main", name="KO", source="all", kind="knockout", ranking="rpwr")])
        self.assertEqual(plan["stages"][0]["ranking"], "tiebreak")           # knockouts never use it

    def test_old_plan_without_field_uses_existing_system(self):
        plan = league_plan("tiebreak")
        del plan["stages"][0]["ranking"]
        play_all(plan)
        self.assertEqual([r["team"] for r in p.standings(plan["stages"][0], 1)][:2], ["T1", "T3"])
        self.assertNotIn("rpwr", p.standings(plan["stages"][0], 1)[0])

    def test_points_first_then_rpwr_orders_standings_and_qualification(self):
        plan = league_plan()
        play_all(plan)
        stage = plan["stages"][0]
        self.assertIsNone(stage["qualified"])                                # tied on points, no statistics yet
        stats_for(plan, EQ)
        rows = p.standings(stage, 1)
        self.assertEqual([r["team"] for r in rows], ["T3", "T1", "T2", "T4"])  # T3 1.5 > T1 1.25; T2 1.0 > T4 0.889
        self.assertEqual(rows[0]["rpwr"], Fraction(3, 2))
        self.assertEqual(stage["qualified"], ["T3", "T1"])                   # qualified automatically, in RPWR order
        self.assertEqual(stage["eliminated"], ["T2", "T4"])

    def test_points_beat_rpwr(self):
        plan = league_plan()
        play_all(plan)
        stats_for(plan, {"T1": (100, 5, 80, 5), "T2": (500, 5, 10, 5), "T3": (100, 5, 80, 5), "T4": (500, 5, 10, 5)})
        self.assertEqual([r["team"] for r in p.standings(plan["stages"][0], 1)][:2], ["T1", "T3"])   # T2 has huge RPWR but fewer points

    def test_missing_statistics_block_automatic_qualification(self):
        plan = league_plan()
        play_all(plan)
        stage = plan["stages"][0]
        stats_for(plan, EQ, skip={stage["fixtures"][0]["id"]})              # one match of T1,T2 lacks statistics
        self.assertIsNone(stage["qualified"])
        rows = {r["team"]: r for r in p.standings(stage, 1)}
        self.assertIsNone(rows["T1"]["rpwr"])
        self.assertEqual(p.stage_state(stage), "Waiting for tie-break confirmation")
        self.assertTrue(any("T1" in r for r in p.waiting_reason(stage)))

    def test_no_statistics_needed_when_points_decide(self):
        plan = league_plan(top=1)
        for f in plan["stages"][0]["fixtures"]:
            f["winner"] = "T1" if "T1" in (f["a"], f["b"]) else f["a"]
        p.refresh(plan)
        self.assertEqual(plan["stages"][0]["qualified"], ["T1"])

    def test_equal_rpwr_falls_back_to_confirmed_tie_break(self):
        plan = league_plan()
        play_all(plan)
        stage = plan["stages"][0]
        same = dict(EQ, T3=EQ["T1"], T4=EQ["T2"])
        stats_for(plan, same)
        self.assertIsNone(stage["qualified"])
        with self.assertRaises(p.PlanError):                                  # cannot reorder teams that differ on points
            p.resolve_tie(plan, 1, 1, ["T2", "T1", "T3", "T4"])
        p.resolve_tie(plan, 1, 1, ["T3", "T1", "T2", "T4"])
        self.assertEqual(stage["qualified"], ["T3", "T1"])

    def test_cannot_reorder_teams_with_different_rpwr(self):
        plan = league_plan(top=4)
        play_all(plan)
        stage = plan["stages"][0]
        stats_for(plan, dict(EQ, T4=EQ["T2"]))                                # T1/T3 differ; T2/T4 tie exactly
        self.assertIsNone(stage["qualified"])                                  # the T2/T4 tie still needs staff
        with self.assertRaises(p.PlanError) as caught:
            p.resolve_tie(plan, 1, 1, ["T1", "T3", "T2", "T4"])                # T3 has the higher RPWR
        self.assertIn("RPWR", str(caught.exception))
        p.resolve_tie(plan, 1, 1, ["T3", "T1", "T4", "T2"])
        self.assertEqual(stage["qualified"], ["T3", "T1", "T4", "T2"])

    def test_staff_can_confirm_order_when_statistics_cannot_be_obtained(self):
        plan = league_plan()
        play_all(plan)
        stage = plan["stages"][0]
        self.assertIsNone(stage["qualified"])
        p.resolve_tie(plan, 1, 1, ["T3", "T1", "T2", "T4"])
        self.assertEqual(stage["qualified"], ["T3", "T1"])

    def test_record_stats_idempotent_single_source_and_validation(self):
        plan = league_plan()
        f = plan["stages"][0]["fixtures"][0]
        totals = {f["a"]: dict(rs=10, wl=1, rc=5, wt=1), f["b"]: dict(rs=5, wl=1, rc=10, wt=1)}
        self.assertTrue(p.record_stats(plan, f["id"], 7, totals))
        self.assertTrue(p.record_stats(plan, f["id"], 7, totals))             # same source: no duplicate
        self.assertFalse(p.record_stats(plan, f["id"], 8, {k: dict(v, rs=999) for k, v in totals.items()}))
        self.assertEqual(f["stats"]["teams"][f["a"]]["rs"], 10)
        with self.assertRaises(p.PlanError):
            p.record_stats(plan, f["id"], 7, {"X": totals[f["a"]], "Y": totals[f["b"]]})
        with self.assertRaises(p.PlanError):
            p.record_stats(plan, f["id"], 7, {f["a"]: dict(rs=-1, wl=0, rc=0, wt=0), f["b"]: totals[f["b"]]})

    def test_statistics_of_unplayed_matches_do_not_count(self):
        plan = league_plan()
        stats_for(plan, EQ)                                                    # imported, results not yet recorded
        self.assertTrue(all(v is None for v in p.rpwr_values(plan["stages"][0], 1).values()))

    def test_set_ranking_preserves_history(self):
        plan = p.validate_plan("C", TEAMS + ["T5", "T6", "T7", "T8"], [
            dict(competition="Main", name="Groups", source="all", kind="league", groups=2, legs=1, top=1, ranking="tiebreak"),
            dict(competition="Main", name="Super", source=[1, "qualified"], kind="league", groups=1, legs=1, top=1),
            dict(competition="Other", name="Other", source="all", kind="league", groups=1, legs=1, top=1)])
        p.refresh(plan)
        for f in plan["stages"][0]["fixtures"]:
            f["winner"] = f["a"]
        p.refresh(plan)
        before = [dict(f) for f in plan["stages"][0]["fixtures"]]
        qualified = list(plan["stages"][0]["qualified"])
        changed = p.set_ranking(plan, "main", "rpwr")
        self.assertEqual(changed, [2])                                          # finished stage 1 untouched; other competition untouched
        self.assertEqual(plan["stages"][0]["ranking"], "tiebreak")
        self.assertEqual(plan["stages"][2]["ranking"], "tiebreak")
        self.assertEqual(plan["stages"][0]["qualified"], qualified)
        self.assertEqual(plan["stages"][0]["fixtures"], before)
        with self.assertRaises(ranking.RankingError):
            p.set_ranking(plan, "main", "bogus")

    def test_result_correction_recomputes_with_rpwr(self):
        plan = league_plan(top=1)
        for f in plan["stages"][0]["fixtures"]:
            f["winner"] = "T1" if "T1" in (f["a"], f["b"]) else f["a"]
        p.refresh(plan)
        stage = plan["stages"][0]
        self.assertEqual(stage["qualified"], ["T1"])
        stats_for(plan, EQ)
        fixture = next(f for f in stage["fixtures"] if "T1" in (f["a"], f["b"]))
        p.correct_result(plan, fixture["id"], "a" if fixture["winner"] == fixture["b"] else "b")
        self.assertIn("stats", fixture)                                         # recorded statistics survive a correction
        rows = p.standings(stage, 1)
        self.assertEqual(sum(r["wins"] for r in rows), 6)
        self.assertEqual(stage["tie_orders"], {})
        self.assertEqual(stage["qualified"], [rows[0]["team"]])                # recomputed from the corrected table
        self.assertNotEqual(rows[0]["points"], 6)                               # T1 lost a win

    def test_table_pages_use_ten_per_page_with_rpwr_column(self):
        teams = [f"Team {i:02d}" for i in range(12)]
        plan = p.validate_plan("Big", teams, [dict(competition="Main", name="L", source="all", kind="league", groups=1, legs=1, top=2, ranking="rpwr")])
        p.refresh(plan)
        pages = flow.table_pages(plan["stages"][0], design.ROWS_PER_PAGE)
        self.assertEqual([len(rows) for *_, rows in pages], [10, 2])
        self.assertTrue(all("rpwr" in row for *_, rows in pages for row in rows))


class DesignTest(unittest.TestCase):
    def rows(self, n, logo=None):
        return [dict(team_name=f"Team {i + 1}", matches_won=3, matches_lost=1, points=6, history=list("WWLWL"),
                     rpwr=Fraction(25, 18), logo=logo) for i in range(n)]

    def logo(self):
        out = io.BytesIO()
        Image.new("RGB", (64, 64), (200, 50, 50)).save(out, "PNG")
        return out.getvalue()

    def test_size_and_row_limit(self):
        img = Image.open(design.make_rpwr_table_image("A", self.rows(10)))
        self.assertEqual(img.size, (1672, 941))
        with self.assertRaises(ValueError):
            design.make_rpwr_table_image("A", self.rows(11))
        self.assertEqual([len(r) for _, r in design.paginate(self.rows(23))], [10, 10, 3])

    def test_background_unchanged_outside_table_content(self):
        base = on_shared_background(Image.open(design.BACKGROUND).convert("RGB"))
        mask = changed(base, Image.open(design.make_rpwr_table_image("A", self.rows(10, self.logo()))))
        self.assertTrue(empty(mask, (0, 0, 1672, 262)), "title and logo area must stay untouched")
        self.assertTrue(empty(mask, (0, 0, 112, 941)) and empty(mask, (1560, 0, 1672, 941)))
        for y in design.ROW_LINES[:-1]:
            self.assertTrue(empty(mask, (245, int(y) - 1, 1555, int(y) + 2)), f"text touches rule at {y}")
        for x in (240, 668, 781, 894, 1004, 1150, 1321):
            self.assertTrue(empty(mask, (x - 1, 340, x + 2, 825)), f"text touches vertical rule at {x}")

    def test_every_column_is_populated_inside_its_cell(self):
        base = on_shared_background(Image.open(design.BACKGROUND).convert("RGB"))
        mask = changed(base, Image.open(design.make_rpwr_table_image("A", self.rows(10, self.logo()))))
        cols = {"team": (245, 665), "p": (672, 778), "w": (785, 891), "l": (898, 1001), "pts": (1008, 1147),
                "rpwr": (1154, 1318), "form": (1325, 1555)}
        for i in range(10):
            for name, (a, b) in cols.items():
                box = (a, int(design.ROW_LINES[i]) + 3, b, int(design.ROW_LINES[i + 1]) - 2)
                self.assertFalse(empty(mask, box), f"row {i + 1} column {name} is empty")

    def test_rank_offset_redraws_position_digits(self):
        first = Image.open(design.make_rpwr_table_image("A", self.rows(3)))
        second = Image.open(design.make_rpwr_table_image("A", self.rows(3), rank_offset=10))
        self.assertFalse(empty(changed(first, second), (120, 335, 235, 480)))

    def test_n_a_max_and_long_names_render(self):
        rows = self.rows(3)
        rows[0].update(rpwr=None, team_name="An Exceptionally Long Team Name That Cannot Possibly Fit In The Cell")
        rows[1].update(rpwr=ranking.INF)
        design.make_rpwr_table_image("Group A", rows)


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class IntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "t.db"
        self.store = p.TournamentStore(self.path)
        self.flow = flow.FlowStore(self.path)

    def activate(self, plan, guild=1):
        self.store.create(guild, plan)
        return self.store.current(guild)

    async def test_publisher_records_rpwr_once_and_qualifies_automatically(self):
        from cogs.tournaments import tournament_publish as publish
        plan = league_plan()
        play_all(plan)
        sid, rev, _ = self.activate(plan)
        rosters = {t.casefold(): {10 * (i + 1) + k for k in range(2)} for i, t in enumerate(TEAMS)}
        cog = SimpleNamespace(bot=SimpleNamespace(), store=self.store, wake=asyncio.Event())
        pub = publish.Publisher(cog, self.flow)
        self.flow.put(1, "mode:points", "automatic")
        for fixture_no, f in enumerate(self.store.current(1)[2]["stages"][0]["fixtures"], 1):
            def rows_for(team, tup):
                ids = sorted(rosters[team.casefold()])
                rs, wl, rc, wt = tup
                return [(ids[0], rs, rs // 2, rc, 12, wt, 0 if wl else 1), (ids[1], 0, 3, 0, 12, 0, 1)]
            rows = rows_for(f["a"], EQ[f["a"]]) + rows_for(f["b"], EQ[f["b"]])
            # Each side: one dismissed batter (1 wicket lost), bowler wickets = wt; RPWR T3 7.5 > T1 6.25 > T2 5.0 > T4 4.44.
            note = await pub.record_rpwr(SimpleNamespace(id=1), sid, f, 5000 + fixture_no, rows, rosters)
            self.assertEqual(note, "Recorded", note)
            again = await pub.record_rpwr(SimpleNamespace(id=1), sid, f, 5000 + fixture_no, rows, rosters)
            self.assertIn("not counted twice", again)
            other = await pub.record_rpwr(SimpleNamespace(id=1), sid, f, 9999, rows, rosters)
            self.assertIn("not counted twice", other)
        final = self.store.current(1)[2]["stages"][0]
        self.assertEqual(final["qualified"], ["T3", "T1"])                      # last statistics import unblocked qualification
        self.assertTrue(any(f.get("flow_event", {}).get("features") == ["points"] for f in final["fixtures"]))

    async def test_publisher_rejects_incomplete_statistics(self):
        from cogs.tournaments import tournament_publish as publish
        sid, _, _ = self.activate(league_plan())
        cog = SimpleNamespace(bot=SimpleNamespace(), store=self.store, wake=asyncio.Event())
        pub = publish.Publisher(cog, self.flow)
        f = self.store.current(1)[2]["stages"][0]["fixtures"][0]
        rosters = {f["a"].casefold(): {1}, f["b"].casefold(): {2}}
        note = await pub.record_rpwr(SimpleNamespace(id=1), sid, f, 1, [(1, 10, 10, 10, 6, 1, 0)], rosters)   # only one team present
        self.assertIn("unavailable", note)
        self.assertNotIn("stats", self.store.current(1)[2]["stages"][0]["fixtures"][0])

    async def test_publisher_records_ball_counts_so_nrr_qualifies(self):
        from cogs.tournaments import tournament_publish as publish
        plan = league_plan("nrr")
        play_all(plan)
        sid, rev, _ = self.activate(plan)
        rosters = {t.casefold(): {10 * (i + 1) + k for k in range(2)} for i, t in enumerate(TEAMS)}
        cog = SimpleNamespace(bot=SimpleNamespace(), store=self.store, wake=asyncio.Event())
        pub = publish.Publisher(cog, self.flow)
        # per team: (runs, balls faced, runs conceded, balls bowled): NRR T1 +1.0, T3 +0.5, T2 0.0, T4 -1.0
        data = {"T1": (100, 120, 80, 120), "T2": (90, 120, 90, 120), "T3": (90, 120, 80, 120), "T4": (80, 120, 90, 120)}
        for n, f in enumerate(self.store.current(1)[2]["stages"][0]["fixtures"], 1):
            rows = []
            for team in (f["a"], f["b"]):
                ids = sorted(rosters[team.casefold()])
                rs, bf, rc, bb = data[team]
                rows += [(ids[0], rs, bf, rc, bb, 3, 0), (ids[1], 0, 3, 0, 12, 1, 1)]
            self.assertEqual(await pub.record_rpwr(SimpleNamespace(id=1), sid, f, 7000 + n, rows, rosters), "Recorded")
        final = self.store.current(1)[2]["stages"][0]
        stored = next(iter(final["fixtures"][0]["stats"]["teams"].values()))
        self.assertTrue({"bf", "bb"} <= set(stored))
        self.assertEqual(final["qualified"], ["T1", "T3"])

    async def test_reimporting_the_same_source_adds_ball_counts_to_old_records(self):
        plan = league_plan("nrr")
        f = plan["stages"][0]["fixtures"][0]
        old = {f["a"]: dict(rs=10, wl=1, rc=5, wt=1), f["b"]: dict(rs=5, wl=1, rc=10, wt=1)}      # recorded before NRR existed
        self.assertTrue(p.record_stats(plan, f["id"], 55, old))
        new = {f["a"]: dict(rs=10, wl=1, rc=5, wt=1, bf=60, bb=60), f["b"]: dict(rs=5, wl=1, rc=10, wt=1, bf=60, bb=60)}
        self.assertTrue(p.record_stats(plan, f["id"], 55, new))                                   # same source: allowed, not duplicated
        self.assertEqual(f["stats"]["source"], 55)
        self.assertIn("bf", f["stats"]["teams"][f["a"]])

    async def test_point_pages_choose_design_per_stage_method(self):
        from cogs.tournaments import tournament_publish as publish
        from cogs.rendering import points_table_designs as designs
        pts = importlib.import_module("cogs.standings.points_table")
        cog = pts.PointsTable.__new__(pts.PointsTable)
        bot = SimpleNamespace(get_cog=lambda name: cog)
        guild = SimpleNamespace(id=1, name="Googli")
        headers = {}
        for method in ("tiebreak", "rpwr", "nrr"):
            plan = league_plan(method, teams=[f"Team {i:02d}" for i in range(12)], top=2)
            pages = await publish.point_pages(bot, guild, plan)
            self.assertEqual({Image.open(io.BytesIO(d)).size for *_, d in pages}, {(1672, 941)}, method)
            self.assertEqual(len(pages), 2, method)                              # 12 teams: 10 + 2
            headers[method] = Image.open(io.BytesIO(pages[0][-1])).crop((1130, 280, 1340, 325)).tobytes()
        self.assertEqual(len(set(headers.values())), 3)                          # a different background per method
        with patch.object(designs, "CLASSIC_NORMAL", True):
            pages = await publish.point_pages(bot, guild, league_plan("tiebreak", teams=[f"Team {i:02d}" for i in range(12)], top=2))
        self.assertEqual({Image.open(io.BytesIO(d)).size for *_, d in pages}, {(1376, 768)})

    async def test_wizard_asks_ranking_and_accepts_all_three(self):
        from cogs.tournaments import tournament_admin as a
        from tests.test_tournament_planner_ui import FakeSession
        bot = SimpleNamespace(get_cog=lambda n: None)
        cog = a.TournamentAdmin(bot, self.store)
        teams = [f"Team {i}" for i in range(1, 5)]
        def answers(rank):
            return ["Cup", "all", "Main", "Groups", 1, 1, 1, 1, 2, rank, "none", 2]
        with patch.object(a, "approved_teams", return_value=teams):
            for choice, expected in (("1", "tiebreak"), ("2", "rpwr"), ("3", "nrr")):
                await cog.setup_flow(FakeSession(answers(choice)))
                self.assertEqual(self.store.current(1)[2]["stages"][0]["ranking"], expected)
            for bad in ("0", "4", "nrr"):
                with self.assertRaises(ValueError):
                    await cog.setup_flow(FakeSession(answers(bad)))
        self.assertEqual(self.store.current(1)[2]["stages"][0]["ranking"], "nrr")     # failed attempts changed nothing

    async def test_apply_ranking_updates_only_mapped_unfinished_stages_and_queues_points(self):
        from cogs.tournaments import tournament_admin as a
        db = sqlite3.connect(":memory:")
        bot = SimpleNamespace(get_cog=lambda n: None, db=db)
        cog = a.TournamentAdmin(bot, self.store)
        self.activate(league_plan("tiebreak"))
        self.flow.put(1, "mode:points", "automatic")
        other = league_plan("tiebreak")
        self.store.create(2, other)
        self.assertEqual(cog.apply_ranking(1, "MAIN TOURNAMENT", "rpwr"), ["Main / Groups"])
        self.assertEqual(self.store.current(1)[2]["stages"][0]["ranking"], "rpwr")
        self.assertEqual(self.store.current(2)[2]["stages"][0]["ranking"], "tiebreak")      # other server untouched
        self.assertEqual(cog.apply_ranking(1, "THE LAST GATE", "tiebreak"), [])             # other competition untouched
        jobs = cog.flow.rows(1, self.store.current(1)[0])
        self.assertEqual([(j["feature"], j["state"]) for j in jobs], [("points", "pending")])

    async def test_setranking_view_per_competition_and_all_methods(self):
        from cogs.standings import setranking
        from cogs.tournaments import tournament_admin as a
        db = sqlite3.connect(":memory:")
        admin = a.TournamentAdmin(SimpleNamespace(get_cog=lambda n: None, db=db), self.store)
        bot = SimpleNamespace(db=db, get_cog=lambda n: admin if n == "TournamentAdmin" else None)
        view = setranking.RankingView(SimpleNamespace(bot=bot), 5, SimpleNamespace(id=1), "MAIN TOURNAMENT")
        self.assertEqual([o.label for o in view.method_menu.options], ["TBS", "RPWR", "NRR"])
        self.assertFalse(any("Coming Soon" in o.label for o in view.method_menu.options))
        inter = lambda: SimpleNamespace(guild=SimpleNamespace(id=1),
                                        user=SimpleNamespace(id=5, guild_permissions=SimpleNamespace(manage_guild=True)),
                                        response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
        await view.choose_fielding(inter(), True)
        for method in ("rpwr", "nrr", "tiebreak"):
            await view.choose_method(inter(), method)
            await view.save.callback(inter())
            self.assertEqual(ranking.get_method(db, 1, "MAIN TOURNAMENT"), method)
            self.assertEqual(ranking.get_method(db, 1, "THE LAST GATE"), "tiebreak")
            self.assertEqual(ranking.get_method(db, 2, "MAIN TOURNAMENT"), "tiebreak")
        i = inter()
        await view.choose_method(i, "bogus")
        self.assertEqual(ranking.get_method(db, 1, "MAIN TOURNAMENT"), "tiebreak")          # unchanged
        self.assertIn("Choose Tie Breakers", i.response.edit_message.call_args.kwargs["content"])


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class LegacyPointsTest(unittest.IsolatedAsyncioTestCase):
    """+points / +pointsstage path (legacy tables) honours the per-competition method."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pts = importlib.import_module("cogs.standings.points_table")
        self.groups = importlib.import_module("cogs.tournaments.groups")
        self.db = sqlite3.connect(":memory:")
        self.db.executescript("""
          CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,imported_by INTEGER,imported_at REAL,competition TEXT);
          CREATE TABLE player_match_stats(source_message_id INTEGER,user_id INTEGER,runs INTEGER,balls_faced INTEGER,runs_conceded INTEGER,balls_bowled INTEGER,wickets INTEGER,not_out INTEGER);
          CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);""")
        self.patches = [patch.object(self.groups, "GROUP_DB", str(self.root / "g.db")),
                        patch.object(self.pts, "GROUP_DB", str(self.root / "g.db")),
                        patch.object(self.pts, "POINTS_DB", self.root / "p.db")]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        chdir_ctx = chdir(self.root)
        chdir_ctx.__enter__()
        self.addCleanup(chdir_ctx.__exit__, None, None, None)
        with closing(self.groups.connect_group_db()) as g:
            self.groups.register_stage(g, 1, "Stage 1", competition="MAIN TOURNAMENT")
            g.execute("INSERT INTO group_styles VALUES(1,'stage 1::a','Group A',1)")
            for name, wins in (("Alpha", 2), ("Beta", 2), ("Gamma", 0)):
                g.execute("INSERT INTO team_groups VALUES(1,?,?,?,0,'now')", (f"stage 1::{name.lower()}", name, "stage 1::a"))
            g.commit()
        with closing(self.pts.connect_points_db()) as c:
            for name, w, l in (("alpha", 2, 0), ("beta", 2, 0), ("gamma", 0, 2)):
                c.execute("INSERT INTO team_points(guild_id,team_name_key,matches_won,matches_lost,updated_by) VALUES(1,?,?,?,0)", (f"stage 1::{name}", w, l))
            c.commit()
        self.cog = self.pts.PointsTable.__new__(self.pts.PointsTable)
        self.cog.bot = SimpleNamespace(db=self.db)

    def add_match(self, source, a, b, a_rs, b_rs, guild=1, competition="MAIN TOURNAMENT"):
        ids = {a: (source * 10 + 1, source * 10 + 2), b: (source * 10 + 3, source * 10 + 4)}
        self.db.execute("INSERT INTO stats_imports VALUES(?,?,?,?,?)", (source, guild, 0, 0, competition))
        for team, rs, rc in ((a, a_rs, b_rs), (b, b_rs, a_rs)):
            bat, bowl = ids[team]
            self.db.execute("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", (source, bat, rs, 20, 0, 0, 0, 0))
            self.db.execute("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", (source, bowl, 0, 0, rc, 24, 5, 1))
            self.db.executemany("INSERT INTO match_teams VALUES(?,?,?)", [(source, bat, team), (source, bowl, team)])

    def order(self):
        name, rows = self.cog._group_data(1, "stage 1::a")
        return [(r["team_name"], r.get("rpwr")) for r in rows]

    def test_default_keeps_original_ordering(self):
        names = [n for n, _ in self.order()]
        self.assertEqual(names, ["Alpha", "Beta", "Gamma"])
        self.assertTrue(all(v is None for _, v in self.order()))
        self.assertEqual(self.cog._group_method(1, "stage 1::a"), "tiebreak")

    def test_rpwr_orders_tied_teams_and_ignores_other_scopes(self):
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "rpwr")
        self.add_match(1, "Alpha", "Gamma", 100, 80)
        self.add_match(2, "Alpha", "Gamma", 100, 80)
        self.add_match(3, "Beta", "Gamma", 150, 80)
        self.add_match(4, "Beta", "Gamma", 150, 80)
        self.add_match(5, "Alpha", "Gamma", 1, 999, guild=2)                      # other server
        self.add_match(6, "Alpha", "Gamma", 1, 999, competition="THE LAST GATE")  # other competition
        result = self.order()
        self.assertEqual([n for n, _ in result], ["Beta", "Alpha", "Gamma"])
        self.assertIsNotNone(dict(result)["Beta"])

    def test_missing_statistics_make_rpwr_unavailable_and_fall_back(self):
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "rpwr")
        self.add_match(1, "Alpha", "Gamma", 100, 80)            # Alpha played two matches, only one has statistics
        self.add_match(3, "Beta", "Gamma", 150, 80)
        self.add_match(4, "Beta", "Gamma", 150, 80)
        result = self.order()
        self.assertIsNone(dict(result)["Alpha"])
        self.assertEqual([n for n, _ in result], ["Beta", "Alpha", "Gamma"])      # unavailable ranks below available, never invented

    async def test_points_command_renders_new_design_with_pagination(self):
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "rpwr")
        with closing(self.groups.connect_group_db()) as g:
            for i in range(11):
                g.execute("INSERT INTO team_groups VALUES(1,?,?,?,0,'now')", (f"stage 1::extra{i}", f"Extra {i}", "stage 1::a"))
            g.commit()
        pages = await self.cog._rpwr_pages(1, {"group_key": "stage 1::a", "group_name": "Group A"})
        self.assertEqual(len(pages), 2)
        self.assertEqual({Image.open(io.BytesIO(d)).size for _, d in pages}, {(1672, 941)})
        self.assertTrue(pages[0][0].endswith("(1/2)"))

    def test_nrr_orders_tied_teams_and_ignores_other_scopes(self):
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "nrr")
        self.add_match(1, "Alpha", "Gamma", 100, 80)           # each side: 20 balls faced, 24 bowled
        self.add_match(2, "Alpha", "Gamma", 100, 80)
        self.add_match(3, "Beta", "Gamma", 150, 80)
        self.add_match(4, "Beta", "Gamma", 150, 80)
        self.add_match(5, "Alpha", "Gamma", 1, 999, guild=2)
        self.add_match(6, "Alpha", "Gamma", 1, 999, competition="THE LAST GATE")
        result = self.order()
        self.assertEqual([n for n, _ in result], ["Beta", "Alpha", "Gamma"])
        rows = dict((r["team_name"], r) for r in self.cog._group_data(1, "stage 1::a")[1])
        self.assertEqual(rows["Beta"]["nrr"], Fraction(150 * 6, 20) - Fraction(80 * 6, 24))      # +25.0
        self.assertNotIn("rpwr", rows["Beta"])

    def test_nrr_missing_statistics_are_unavailable(self):
        ranking.set_method(self.db, 1, "MAIN TOURNAMENT", "nrr")
        self.add_match(1, "Alpha", "Gamma", 100, 80)           # Alpha played two matches, one has statistics
        self.add_match(3, "Beta", "Gamma", 150, 80)
        self.add_match(4, "Beta", "Gamma", 150, 80)
        rows = dict((r["team_name"], r) for r in self.cog._group_data(1, "stage 1::a")[1])
        self.assertIsNone(rows["Alpha"]["nrr"])
        self.assertEqual([n for n, _ in self.order()], ["Beta", "Alpha", "Gamma"])

    async def test_each_method_renders_its_own_design(self):
        group = {"group_key": "stage 1::a", "group_name": "Group A"}
        headers = {}
        for method in ("tiebreak", "rpwr", "nrr"):
            ranking.set_method(self.db, 1, "MAIN TOURNAMENT", method)
            pages = await self.cog._design_pages(1, group)
            image = Image.open(io.BytesIO(pages[0][1]))
            self.assertEqual(image.size, (1672, 941))
            headers[method] = image.crop((1130, 280, 1340, 325)).tobytes()
        self.assertEqual(len(set(headers.values())), 3)


if __name__ == "__main__":
    unittest.main()
