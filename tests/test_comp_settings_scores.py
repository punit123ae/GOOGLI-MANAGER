"""Phase 1: per-competition settings, staff-recorded scorecards, cumulative RPWR/NRR."""
import asyncio
import importlib.util
import sqlite3
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs.tournaments import comp_settings as cs, tournament_flow as flow, tournament_planner as p
from cogs.matches import match_scores as ms
from cogs.standings import ranking
from tests.test_ranking_rpwr import league_plan, play_all, WINNERS

HAS_DISCORD = importlib.util.find_spec("discord") is not None
MAIN = "MAIN TOURNAMENT"


def make_db():
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,imported_by INTEGER,imported_at REAL,competition TEXT);
      CREATE TABLE player_match_stats(source_message_id INTEGER,user_id INTEGER,runs INTEGER,balls_faced INTEGER,runs_conceded INTEGER,balls_bowled INTEGER,wickets INTEGER,not_out INTEGER);
      CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);""")
    return db


def add_import(db, source, a, b, a_rs, b_rs, guild=1, competition=MAIN, a_wl=5, b_wl=5):
    ids = {a: (source * 10 + 1, source * 10 + 2), b: (source * 10 + 3, source * 10 + 4)}
    db.execute("INSERT INTO stats_imports VALUES(?,?,?,?,?)", (source, guild, 0, 0, competition))
    for team, rs, rc, wl, wt in ((a, a_rs, b_rs, a_wl, b_wl), (b, b_rs, a_rs, b_wl, a_wl)):
        bat, bowl = ids[team]
        db.execute("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", (source, bat, rs, 120, 0, 0, wl, 0))
        db.execute("INSERT INTO player_match_stats VALUES(?,?,?,?,?,?,?,?)", (source, bowl, 0, 0, rc, 120, wt, 1))
        db.executemany("INSERT INTO match_teams VALUES(?,?,?)", [(source, bat, team), (source, bowl, team)])


def card(a="Alpha", b="Beta", a_text="150/6 20.0", b_text="120/10 18.2", overs=20, all_out="B", result="A"):
    return ms.parse_form(a, b, a_text, b_text, "" if overs is None else str(overs), all_out, result)


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")

    def test_defaults_preserve_existing_behaviour(self):
        s = cs.get(self.db, 1, MAIN)
        self.assertEqual((s.win_points, s.loss_points, s.fielding_enabled, s.scheduled_overs), (2, 0, True, None))
        self.assertEqual(s.ranking, ranking.TIEBREAK)
        self.assertEqual(s.points(5, 2), 10)
        self.assertIsNone(s.scheduled_balls)

    def test_each_competition_and_server_is_independent(self):
        cs.update(self.db, 1, "A", 9, fielding_enabled=False, ranking="nrr")
        cs.set_format(self.db, 1, "A", 6, 9)
        cs.set_points_preset(self.db, 1, "A", "3-0-1-1", 9)
        for guild, comp in ((1, "B"), (2, "A"), (2, "B")):
            s = cs.get(self.db, guild, comp)
            self.assertEqual((s.fielding_enabled, s.scheduled_overs, s.win_points, s.ranking),
                             (True, None, 2, ranking.TIEBREAK), (guild, comp))
        s = cs.get(self.db, 1, "A")
        self.assertEqual((s.fielding_enabled, s.scheduled_overs, s.match_format, s.win_points, s.tie_points, s.ranking),
                         (False, 6, "T6", 3, 1, "nrr"))
        self.assertFalse(cs.fielding_enabled(self.db, 1, "A"))
        self.assertTrue(cs.fielding_enabled(self.db, 1, "B"))

    def test_partial_update_keeps_other_fields_and_clearing_overs_works(self):
        cs.set_format(self.db, 1, MAIN, 20)
        cs.update(self.db, 1, MAIN, fielding_enabled=False)
        s = cs.get(self.db, 1, MAIN)
        self.assertEqual((s.scheduled_overs, s.fielding_enabled), (20, False))
        cs.set_format(self.db, 1, MAIN, None)
        self.assertIsNone(cs.get(self.db, 1, MAIN).scheduled_overs)

    def test_invalid_values_change_nothing(self):
        cs.update(self.db, 1, MAIN, win_points=4)
        for bad in ({"win_points": 0}, {"win_points": 1, "loss_points": 2}, {"win_points": 99},
                    {"scheduled_overs": 0}, {"scheduled_overs": 101}, {"ranking": "bogus"}, {"nonsense": 1}):
            with self.assertRaises((cs.SettingsError, ranking.RankingError), msg=str(bad)):
                cs.update(self.db, 1, MAIN, **bad)
        self.assertEqual(cs.get(self.db, 1, MAIN).win_points, 4)
        with self.assertRaises(cs.SettingsError):
            cs.set_points_preset(self.db, 1, MAIN, "nope")

    def test_all_presets_are_valid_and_score_correctly(self):
        for key, (_, win, loss, tie, nr) in cs.POINT_PRESETS.items():
            s = cs.set_points_preset(self.db, 1, key, key)
            self.assertEqual((s.win_points, s.loss_points, s.tie_points, s.nr_points), (win, loss, tie, nr))
            self.assertEqual(s.points(3, 2, 1, 1), 3 * win + 2 * loss + tie + nr)

    def test_all_three_ranking_methods_roundtrip_per_competition(self):
        for method in ("rpwr", "nrr", "tiebreak"):
            cs.update(self.db, 1, MAIN, ranking=method)
            self.assertEqual(cs.get(self.db, 1, MAIN).ranking, method)
            self.assertEqual(cs.get(self.db, 1, "OTHER").ranking, "tiebreak")


class ScoreMathTest(unittest.TestCase):
    def test_parse_innings_formats(self):
        for text in ("142/6 20.0", "142-6 (18.3)", "142/6 in 18.3 ov", " 142 / 6  18.3 overs "):
            inn = ms.parse_innings(text)
            self.assertEqual((inn.runs, inn.wickets), (142, 6))
        self.assertEqual(ms.parse_innings("142/6 18.3").balls, 111)
        self.assertEqual(ms.parse_innings("0/0 0.1").balls, 1)
        for bad in ("", "abc", "142 20.0", "142/6", "142/6 18.6", "-1/2 3.0"):
            with self.assertRaises(ms.ScoreError, msg=bad):
                ms.parse_innings(bad)

    def test_validation_rejects_impossible_cards(self):
        with self.assertRaises(ms.ScoreError):                      # winner scored fewer
            card(a_text="100/3 20.0", b_text="120/4 19.0", all_out="none", result="A")
        with self.assertRaises(ms.ScoreError):
            card(result="tie")                                      # unequal runs
        with self.assertRaises(ms.ScoreError):
            card(a_text="150/6 21.0")                               # beyond scheduled overs
        with self.assertRaises(ms.ScoreError):
            card(all_out="x")
        with self.assertRaises(ms.ScoreError):
            card(result="maybe")
        with self.assertRaises(ms.ScoreError):
            ms.parse_form("Alpha", "alpha ", "1/0 1.0", "0/0 1.0", "", "none", "A")   # same team
        with self.assertRaises(ms.ScoreError):
            card(overs=None, a_text="150/6 0.0")                    # no balls for a completed match
        card(a_text="0/0 0.0", b_text="0/0 0.0", result="nr", all_out="none")        # NR needs no balls

    def test_all_out_innings_is_charged_the_full_scheduled_overs(self):
        rec = card()                      # B all out in 18.2 of 20; A faced 20.0
        t = ms.match_totals(rec)
        self.assertEqual(t["Beta"], {"rs": 120, "wl": 10, "rc": 150, "wt": 6, "bf": 120, "bb": 120})
        self.assertEqual(t["Alpha"], {"rs": 150, "wl": 6, "rc": 120, "wt": 10, "bf": 120, "bb": 120})

    def test_successful_chase_uses_actual_balls_and_not_all_out_uses_actual(self):
        rec = card(a_text="150/6 20.0", b_text="151/4 17.3", all_out="none", result="B")
        t = ms.match_totals(rec)
        self.assertEqual((t["Beta"]["bf"], t["Alpha"]["bb"]), (105, 105))
        self.assertEqual((t["Alpha"]["bf"], t["Beta"]["bb"]), (120, 120))

    def test_all_out_chase_that_fell_short_still_gets_full_quota(self):
        rec = card(a_text="150/6 20.0", b_text="140/10 19.1", all_out="B", result="A")
        self.assertEqual(ms.match_totals(rec)["Beta"]["bf"], 120)

    def test_unknown_scheduled_overs_with_all_out_makes_nrr_na_but_keeps_rpwr(self):
        rec = card(overs=None)            # B all out, scheduled overs unknown
        t = ms.match_totals(rec)
        self.assertNotIn("bf", t["Beta"])
        acc = ranking.accumulate([t])
        self.assertIsNone(ranking.team_nrr(acc["Beta"], 1))
        self.assertEqual(ranking.display_metric("nrr", ranking.metric_value("nrr", acc["Beta"], 1)), "N/A")
        self.assertIsNotNone(ranking.metric_value("rpwr", acc["Beta"], 1))

    def test_not_all_out_with_unknown_scheduled_overs_still_has_nrr(self):
        rec = card(overs=None, all_out="none", b_text="121/9 20.0")
        acc = ranking.accumulate([ms.match_totals(rec)])
        self.assertIsNotNone(ranking.team_nrr(acc["Beta"], 1))

    def test_no_result_is_not_counted(self):
        rec = card(a_text="40/1 3.0", b_text="0/0 0.0", all_out="none", result="nr")
        self.assertIsNone(ms.match_totals(rec))
        self.assertIsNone(ms.winner_loser(rec))

    def test_tie_is_counted(self):
        rec = card(a_text="100/5 20.0", b_text="100/7 20.0", all_out="none", result="tie")
        self.assertEqual(set(ms.match_totals(rec)), {"Alpha", "Beta"})

    def test_nrr_and_rpwr_use_cumulative_totals_not_average_of_ratios(self):
        m1 = ms.match_totals(card(a_text="200/4 20.0", b_text="100/10 10.0", overs=20, all_out="B", result="A"))
        m2 = ms.match_totals(card(a_text="60/10 12.0", b_text="61/1 6.0", overs=20, all_out="A", result="B"))
        acc = ranking.accumulate([m1, m2])["Alpha"]
        # Match 1: Alpha scored 200 in 120 balls, conceded 100 in (all out) 120 balls.
        # Match 2: Alpha all out -> 120 balls faced; Beta chased in 36 balls.
        rs, bf, rc, bb = 260, 240, 161, 156
        self.assertEqual((acc["rs"], acc["bf"], acc["rc"], acc["bb"]), (rs, bf, rc, bb))
        exact = Fraction(rs * 6, bf) - Fraction(rc * 6, bb)
        self.assertEqual(ranking.team_nrr(acc, 2), exact)
        average = (Fraction(200 * 6, 120) - Fraction(100 * 6, 120)
                   + Fraction(60 * 6, 120) - Fraction(61 * 6, 36)) / 2
        self.assertNotEqual(exact, average)
        self.assertEqual(ranking.team_value(acc, 2), ranking.ratio(260, 14, 161, 11))

    def test_describe_is_readable(self):
        text = ms.describe(card())
        self.assertIn("Alpha 150/6 (20.0 ov)", text)
        self.assertIn("Beta 120/10 (18.2 ov, all out)", text)
        self.assertIn("Alpha won", text)


class ScoreStoreTest(unittest.TestCase):
    def setUp(self):
        self.db = make_db()

    def rec(self, *a, **k):
        return ms.record(self.db, 1, MAIN, "stage:s|", "m1", card(), 7, *a, **k)

    def test_duplicate_is_refused_unless_correcting(self):
        self.assertEqual(self.rec(), "new")
        with self.assertRaises(ms.DuplicateScore):
            self.rec()
        self.assertEqual(len(ms.records(self.db, 1, MAIN)), 1)

    def test_correction_updates_in_place_logs_and_bumps_revision(self):
        self.rec()
        fixed = card(a_text="151/6 20.0")
        self.assertEqual(ms.record(self.db, 1, MAIN, "stage:s|", "m1", fixed, 8, correct=True), "corrected")
        got, _, revision = ms.get(self.db, 1, MAIN, "stage:s|", "m1")
        self.assertEqual((got.a.runs, revision), (151, 2))
        self.assertEqual(len(ms.records(self.db, 1, MAIN)), 1)
        log = ms.history(self.db, 1, MAIN, "stage:s|", "m1")
        self.assertEqual([row[0] for row in log], ["record", "correct"])
        self.assertEqual(log[1][3], 8)
        self.assertIn("150", log[1][1])           # old values kept in the audit log
        self.assertIn("151", log[1][2])

    def test_identical_correction_is_a_no_op(self):
        self.rec()
        self.assertEqual(self.rec(correct=True), "unchanged")
        self.assertEqual(len(ms.history(self.db, 1, MAIN, "stage:s|", "m1")), 1)

    def test_isolated_by_competition_and_server(self):
        self.rec()
        ms.record(self.db, 1, "OTHER", "stage:s|", "m1", card(), 7)       # same match key elsewhere is fine
        ms.record(self.db, 2, MAIN, "stage:s|", "m1", card(), 7)
        self.assertEqual(len(ms.records(self.db, 1, MAIN)), 1)
        self.assertEqual(len(ms.records(self.db, 1, "OTHER")), 1)
        self.assertEqual(len(ms.records(self.db, 2, MAIN)), 1)
        self.assertEqual(ms.get(self.db, 2, "OTHER", "stage:s|", "m1"), None)

    def test_invalid_scorecard_stores_nothing(self):
        bad = ms.ScoreRecord("Alpha", "Beta", ms.Innings(1, 0, 6), ms.Innings(9, 0, 6), 20, ms.A)
        with self.assertRaises(ms.ScoreError):
            ms.record(self.db, 1, MAIN, "stage:s|", "m1", bad, 7)
        self.assertEqual(ms.records(self.db, 1, MAIN), [])


class DoubleCountingTest(unittest.TestCase):
    def setUp(self):
        self.db = make_db()
        add_import(self.db, 11, "Alpha", "Beta", 150, 120)

    def totals(self, competition=MAIN, guild=1):
        return ranking.legacy_team_totals(self.db, guild, competition)

    def test_unlinked_scorecard_would_add_a_match_so_candidates_are_offered(self):
        self.assertEqual(ms.candidate_imports(self.db, 1, MAIN, "Alpha", "Beta"), [11])
        self.assertEqual(ms.candidate_imports(self.db, 1, MAIN, "Alpha", "Gamma"), [])
        self.assertEqual(ms.candidate_imports(self.db, 2, MAIN, "Alpha", "Beta"), [])   # other server
        self.assertEqual(ms.candidate_imports(self.db, 1, "OTHER", "Alpha", "Beta"), [])  # other competition

    def test_linked_import_is_replaced_not_added(self):
        before = self.totals()["alpha"]
        self.assertEqual((before["matches"], before["rs"], before["balls_known"]), (1, 150, True))
        ms.record(self.db, 1, MAIN, "stage:s|", "m1", card(), 7, source=11)
        after = self.totals()["alpha"]
        self.assertEqual(after["matches"], 1)                      # still one match, not two
        self.assertEqual((after["rs"], after["bf"], after["bb"]), (150, 120, 120))
        self.assertEqual(ms.candidate_imports(self.db, 1, MAIN, "Alpha", "Beta"), [])

    def test_correction_keeps_the_link_and_the_count(self):
        ms.record(self.db, 1, MAIN, "stage:s|", "m1", card(), 7, source=11)
        ms.record(self.db, 1, MAIN, "stage:s|", "m1", card(a_text="160/6 20.0"), 7, correct=True)
        acc = self.totals()["alpha"]
        self.assertEqual((acc["matches"], acc["rs"]), (1, 160))

    def test_import_cannot_be_linked_twice_or_across_competitions(self):
        ms.record(self.db, 1, MAIN, "stage:s|", "m1", card(), 7, source=11)
        with self.assertRaises(ms.ScoreError):
            ms.record(self.db, 1, MAIN, "stage:s|", "m2", card(), 7, source=11)
        with self.assertRaises(ms.ScoreError):
            ms.record(self.db, 1, "OTHER", "stage:s|", "m3", card(), 7, source=11)
        with self.assertRaises(ms.ScoreError):
            ms.record(self.db, 2, MAIN, "stage:s|", "m4", card(), 7, source=11)
        with self.assertRaises(ms.ScoreError):
            ms.record(self.db, 1, MAIN, "stage:s|", "m5", card(), 7, source=999)         # unknown import

    def test_scorecard_only_match_adds_to_totals_and_other_competitions_are_untouched(self):
        ms.record(self.db, 1, MAIN, "stage:s|", "m9", card("Alpha", "Gamma", result="A"), 7)
        acc = self.totals()
        self.assertEqual(acc["alpha"]["matches"], 2)
        self.assertEqual(acc["gamma"]["matches"], 1)
        self.assertEqual(self.totals("OTHER"), {})
        self.assertEqual(self.totals(guild=2), {})

    def test_tie_and_no_result_counts_are_stage_scoped(self):
        tie = card(a_text="100/5 20.0", b_text="100/7 20.0", all_out="none", result="tie")
        nr = card(a_text="0/0 0.0", b_text="0/0 0.0", all_out="none", result="nr")
        ms.record(self.db, 1, MAIN, ms.legacy_scope("stage 1"), "k1", tie, 7)
        ms.record(self.db, 1, MAIN, ms.legacy_scope("stage 10"), "k2", nr, 7)
        one = ms.legacy_extra_results(self.db, 1, MAIN, "stage 1")
        ten = ms.legacy_extra_results(self.db, 1, MAIN, "stage 10")
        self.assertEqual(one["alpha"], {"ties": 1, "nr": 0})
        self.assertEqual(ten["alpha"], {"ties": 0, "nr": 1})       # 'stage 1' does not swallow 'stage 10'


class PlannerScoreTest(unittest.TestCase):
    def test_record_score_replaces_raw_stats_and_drives_nrr(self):
        plan = league_plan("nrr")
        play_all(plan)
        f = plan["stages"][0]["fixtures"][0]
        a, b = f["a"], f["b"]
        raw = {t: dict(rs=100, wl=5, rc=90, wt=5, bf=120, bb=120) for t in (a, b)}
        self.assertTrue(p.record_stats(plan, f["id"], 5001, raw))
        winner_side = "A" if f["winner"] == a else "B"
        rec = ms.parse_form(a, b, "180/4 20.0" if winner_side == "A" else "90/10 15.0",
                            "90/10 15.0" if winner_side == "A" else "180/4 20.0", "20",
                            "B" if winner_side == "A" else "A", winner_side)
        p.record_score(plan, f["id"], ms.payload(rec))
        self.assertIn("score", f)
        # The score, not the raw totals, is what the metric uses: one match counted once.
        values = p.metric_values(plan["stages"][0], 1)
        fixtures_with_stats = [x for x in plan["stages"][0]["fixtures"] if x.get("stats") or x.get("score")]
        self.assertEqual(len(fixtures_with_stats), 1)
        self.assertIsNotNone(values)

    def test_record_score_rejects_wrong_teams_and_bad_cards(self):
        plan = league_plan("nrr")
        f = plan["stages"][0]["fixtures"][0]
        wrong = ms.parse_form("X", "Y", "10/1 2.0", "5/1 2.0", "", "none", "A")
        with self.assertRaises(p.PlanError):
            p.record_score(plan, f["id"], ms.payload(wrong))
        with self.assertRaises(p.PlanError):
            p.record_score(plan, f["id"], {"junk": 1})
        with self.assertRaises(p.PlanError):
            p.record_score(plan, "NOPE", {})
        self.assertNotIn("score", f)

    def test_stage_points_change_the_table_and_default_is_unchanged(self):
        plan = league_plan("tiebreak")
        play_all(plan)
        stage = plan["stages"][0]
        before = {r["team"]: (r["wins"], r["points"]) for r in p.standings(stage, 1)}
        self.assertTrue(all(pts == 2 * w for w, pts in before.values()))
        self.assertEqual(p.stage_points(plan["stages"][0]), (2, 0))
        self.assertEqual(p.set_points(plan, "Main", 3, 1), [1])
        self.assertEqual(p.stage_points(plan["stages"][0]), (3, 1))
        after = {r["team"]: (r["wins"], r["losses"], r["points"]) for r in p.standings(stage, 1)}
        self.assertTrue(all(pts == 3 * w + l for w, l, pts in after.values()))
        self.assertEqual(p.set_points(plan, "Main", 3, 1), [])      # idempotent
        with self.assertRaises(p.PlanError):
            p.set_points(plan, "Main", 1, 1)

    def test_set_points_never_touches_qualified_stage_or_other_competition(self):
        plan = league_plan("tiebreak")
        plan["stages"][0]["qualified"] = ["T1", "T3"]
        self.assertEqual(p.set_points(plan, "Main", 3, 0), [])
        self.assertEqual(p.stage_points(plan["stages"][0]), (2, 0))
        plan["stages"][0]["qualified"] = None
        self.assertEqual(p.set_points(plan, "Other", 3, 0), [])
        self.assertEqual(p.stage_points(plan["stages"][0]), (2, 0))


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class ApplyPlannerTest(unittest.TestCase):
    def setUp(self):
        from cogs.standings import recordscore
        self.rs = recordscore
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "t.db"
        self.store = p.TournamentStore(path)
        self.admin = SimpleNamespace(store=self.store, flow=flow.FlowStore(path), wake=SimpleNamespace(set=lambda: None))
        self.admin.require_active = lambda gid: self.store.current(gid)
        plan = league_plan("nrr")
        self.store.create(1, plan)

    def fixture(self):
        sid, rev, plan = self.store.current(1)
        return sid, rev, plan, plan["stages"][0]["fixtures"][0]

    def rec_for(self, f, side="A", runs=("160/5 20.0", "120/10 17.0")):
        a, b = (runs if side == "A" else runs[::-1])
        return ms.parse_form(f["a"], f["b"], a, b, "20", "B" if side == "A" else "A", side)

    def test_first_score_records_winner_and_score_then_duplicate_is_a_correction_only(self):
        sid, rev, _, f = self.fixture()
        notes = self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "A"))
        self.assertTrue(any("Official result recorded" in n for n in notes))
        sid, rev, plan, f = self.fixture()
        self.assertEqual(f["winner"], f["a"])
        self.assertIn("score", f)
        # Same match again with different numbers: same winner, score corrected in place.
        notes = self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "A", ("170/5 20.0", "120/10 17.0")))
        self.assertEqual(notes, [])
        _, _, plan, f = self.fixture()
        self.assertEqual(f["score"]["a"][0], 170)
        self.assertEqual(sum(1 for x in plan["stages"][0]["fixtures"] if x.get("score")), 1)

    def test_stale_revision_is_refused(self):
        sid, rev, _, f = self.fixture()
        self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f))
        with self.assertRaises(p.PlanError):
            self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f))      # old revision

    def test_tie_and_no_result_are_refused_for_tournament_fixtures(self):
        sid, rev, _, f = self.fixture()
        tie = ms.parse_form(f["a"], f["b"], "100/5 20.0", "100/7 20.0", "20", "none", "tie")
        with self.assertRaises(p.PlanError):
            self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], tie)
        self.assertNotIn("score", self.fixture()[3])

    def test_winner_change_corrects_result_when_safe_and_refused_after_qualification(self):
        sid, rev, _, f = self.fixture()
        self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "A"))
        sid, rev, _, f = self.fixture()
        notes = self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "B"))
        self.assertTrue(any("corrected" in n for n in notes))
        sid, rev, plan, f = self.fixture()
        self.assertEqual(f["winner"], f["b"])
        plan["stages"][0]["qualified"] = [f["a"], f["b"]]
        self.store.save(1, sid, rev, plan)
        sid, rev, plan, f = self.fixture()
        with self.assertRaises(p.PlanError):
            self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "A"))
        self.assertEqual(self.fixture()[2]["stages"][0]["qualified"], [f["a"], f["b"]])   # untouched

    def test_score_only_correction_keeps_confirmed_qualification(self):
        sid, rev, _, f = self.fixture()
        self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "A"))
        sid, rev, plan, f = self.fixture()
        plan["stages"][0]["qualified"] = [f["a"], f["b"]]
        self.store.save(1, sid, rev, plan)
        sid, rev, plan, f = self.fixture()
        notes = self.rs.apply_planner(self.admin, 1, sid, rev, f["id"], self.rec_for(f, "A", ("190/5 20.0", "120/10 17.0")))
        self.assertTrue(any("not** changed" in n for n in notes))
        self.assertEqual(self.fixture()[2]["stages"][0]["qualified"], [f["a"], f["b"]])


@unittest.skipUnless(HAS_DISCORD, "discord.py is not installed")
class SettingsPanelTest(unittest.IsolatedAsyncioTestCase):
    async def test_panel_changes_only_the_selected_competition_and_server(self):
        from cogs.standings import setranking
        db = make_db()
        bot = SimpleNamespace(db=db, get_cog=lambda name: None)
        view = setranking.RankingView(SimpleNamespace(bot=bot), 5, SimpleNamespace(id=1), MAIN)
        self.assertEqual([c.placeholder for c in view.children if hasattr(c, "options")][1:],
                         ["Ranking method", "Fielding & catches", "Match format or result points"])
        inter = lambda: SimpleNamespace(guild=SimpleNamespace(id=1),
                                        user=SimpleNamespace(id=5, guild_permissions=SimpleNamespace(manage_guild=True)),
                                        response=SimpleNamespace(edit_message=AsyncMock(), send_message=AsyncMock()))
        self.assertTrue(view.save.disabled)
        self.assertEqual([o.value for o in view.method_menu.options if o.default], [])
        await view.choose_fielding(inter(), False)
        self.assertTrue(view.save.disabled)
        await view.choose_format(inter(), 10)
        await view.choose_points(inter(), "3-0-1-1")
        await view.choose_method(inter(), "nrr")
        self.assertFalse(cs.get(db, 1, MAIN).configured)
        self.assertFalse(view.save.disabled)
        await view.save.callback(inter())
        s = cs.get(db, 1, MAIN)
        self.assertTrue(s.configured)
        self.assertEqual((s.fielding_enabled, s.scheduled_overs, s.win_points, s.ranking), (False, 10, 3, "nrr"))
        for guild, comp in ((1, "OTHER"), (2, MAIN)):
            o = cs.get(db, guild, comp)
            self.assertEqual((o.fielding_enabled, o.scheduled_overs, o.win_points, o.ranking), (True, None, 2, "tiebreak"))
        i = inter()
        await view.choose_points(i, "bogus")
        self.assertIn("listed points schemes", i.response.edit_message.call_args.kwargs["content"])
        self.assertEqual(cs.get(db, 1, MAIN).win_points, 3)
        # The text always shows the current values.
        text = view.text()
        for fragment in ("NRR", "Disabled", "T10", "Win 3"):
            self.assertIn(fragment, text)
        # Current selections are marked in every dropdown.
        defaults = {c.placeholder: [o.value for o in c.options if o.default] for c in view.children if hasattr(c, "options")}
        self.assertEqual(defaults["Fielding & catches"], ["off"])
        self.assertEqual(defaults["Ranking method"], ["nrr"])


if __name__ == "__main__":
    unittest.main()
