"""NRR calculation/ranking and the three points-table backgrounds (Normal, RPWR, NRR)."""
import io
import importlib
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from cogs.rendering import points_table_designs as designs
from cogs.standings import ranking
from cogs.tournaments import tournament_flow as flow, tournament_planner as p
from tests.imagecheck import changed, empty, measure_grid
from tests.test_ranking_rpwr import TEAMS, WINNERS, league_plan, play_all


def nrr_stats(plan, tuples, skip=(), with_balls=True):
    """tuples: team -> (rs, wl, rc, wt, bf, bb); same per-match totals for each of the team's fixtures."""
    for i, f in enumerate(plan["stages"][0]["fixtures"], 1):
        if f["id"] in skip:
            continue
        totals = {}
        for t in (f["a"], f["b"]):
            rs, wl, rc, wt, bf, bb = tuples[t]
            totals[t] = dict(rs=rs, wl=wl, rc=rc, wt=wt, **({"bf": bf, "bb": bb} if with_balls else {}))
        assert p.record_stats(plan, f["id"], 2000 + i, totals)

# NRR != RPWR order for T1/T3: T1 NRR 1.0 (RPWR 1.25), T3 NRR 0.5 (RPWR 2.81)
TUP = {"T1": (100, 5, 80, 5, 120, 120), "T2": (90, 5, 90, 5, 120, 120),
       "T3": (90, 2, 80, 5, 120, 120), "T4": (80, 5, 90, 5, 120, 120)}


class NrrFormulaTest(unittest.TestCase):
    def test_specification_example(self):
        value = ranking.nrr(500, 50 * 6, 450, 50 * 6)
        self.assertEqual(value, Fraction(1))
        self.assertEqual(ranking.display_nrr(value), "+1.000")

    def test_overs_are_balls_not_decimals(self):
        self.assertEqual(ranking.overs_to_balls("5.3"), 33)
        self.assertEqual(ranking.overs_to_balls("5"), 30)
        self.assertEqual(ranking.overs_to_balls("0.5"), 5)
        self.assertEqual(ranking.balls_to_overs(33), "5.3")
        for bad in ("5.6", "5.30", "x", "-1.2", "5.", ".3", "5.3.1"):
            with self.assertRaises(ranking.RankingError, msg=bad):
                ranking.overs_to_balls(bad)
        # 100 runs from 33 balls is 100/5.5 overs; reading 5.3 as decimal overs would be wrong.
        right = ranking.nrr(100, 33, 0, 6)
        wrong = Fraction(100) / Fraction("5.3")
        self.assertEqual(right, Fraction(100 * 6, 33))
        self.assertNotEqual(right, wrong)

    def test_negative_zero_and_rounding_display(self):
        self.assertEqual(ranking.display_nrr(Fraction(-1, 4)), "-0.250")
        self.assertEqual(ranking.display_nrr(Fraction(0)), "0.000")
        self.assertEqual(ranking.display_nrr(Fraction(-1, 10000)), "0.000")       # never "-0.000"
        self.assertEqual(ranking.display_nrr(Fraction(-1, 2000)), "-0.001")       # half away from zero
        self.assertEqual(ranking.display_nrr(Fraction(1, 2000)), "+0.001")
        self.assertEqual(ranking.display_nrr(None), "N/A")

    def test_cumulative_not_average_of_matches(self):
        m1, m2 = (120, 60, 100, 120), (30, 120, 60, 24)           # runs, balls faced, conceded, balls bowled
        cumulative = ranking.nrr(*(a + b for a, b in zip(m1, m2)))
        average = (ranking.nrr(*m1) + ranking.nrr(*m2)) / 2
        self.assertNotEqual(cumulative, average)
        self.assertEqual(cumulative, Fraction(150 * 6, 180) - Fraction(160 * 6, 144))

    def test_unavailable_cases(self):
        for bad in ((None, 6, 1, 6), (1, 0, 1, 6), (1, 6, 1, 0), (-1, 6, 1, 6), (1, 6.5, 1, 6)):
            self.assertIsNone(ranking.nrr(*bad), bad)
        acc = {"rs": 100, "wl": 5, "rc": 80, "wt": 5, "bf": 120, "bb": 120, "balls_known": True, "matches": 2}
        self.assertEqual(ranking.team_nrr(acc, 2), Fraction(1))
        self.assertIsNone(ranking.team_nrr(acc, 3))                                  # a played match lacks statistics
        self.assertIsNone(ranking.team_nrr(acc, 1))
        self.assertIsNone(ranking.team_nrr(dict(acc, balls_known=False), 2))         # recorded before ball counts existed
        self.assertIsNone(ranking.team_nrr(None, 2))

    def test_accumulate_marks_missing_ball_counts(self):
        acc = ranking.accumulate([{"A": dict(rs=1, wl=0, rc=1, wt=0, bf=6, bb=6)}, {"A": dict(rs=1, wl=0, rc=1, wt=0)}])
        self.assertFalse(acc["A"]["balls_known"])
        self.assertIsNotNone(ranking.team_value(acc["A"], 2))                         # RPWR does not need balls

    def test_full_precision_ordering(self):
        a, b = Fraction(12301, 100000), Fraction(12304, 100000)
        self.assertEqual(ranking.display_nrr(a), ranking.display_nrr(b))
        self.assertLess(ranking.sort_key(a), ranking.sort_key(b))

    def test_match_totals_carry_ball_counts(self):
        rows = [(1, 30, 20, 10, 12, 1, 0), (3, 25, 18, 30, 24, 2, 0)]
        t = ranking.match_totals(rows, {1: "X", 3: "Y"}.get)
        self.assertEqual((t["X"]["bf"], t["X"]["bb"], t["Y"]["bf"], t["Y"]["bb"]), (20, 12, 18, 24))


class NrrPlannerTest(unittest.TestCase):
    def test_points_then_nrr_and_automatic_qualification(self):
        plan = league_plan("nrr")
        play_all(plan)
        stage = plan["stages"][0]
        self.assertIsNone(stage["qualified"])                                       # tied on points, no statistics yet
        nrr_stats(plan, TUP)
        rows = p.standings(stage, 1)
        self.assertEqual([r["team"] for r in rows], ["T1", "T3", "T2", "T4"])       # T1 +1.0 > T3 +0.5; T2 0.0 > T4 -1.0 (points first)
        self.assertEqual(rows[0]["nrr"], Fraction(1))
        self.assertNotIn("rpwr", rows[0])
        self.assertEqual(stage["qualified"], ["T1", "T3"])

    def test_same_statistics_rank_differently_under_each_method(self):
        order = {}
        for method in ("tiebreak", "rpwr", "nrr"):
            plan = league_plan(method)
            play_all(plan)
            nrr_stats(plan, TUP)
            order[method] = [r["team"] for r in p.standings(plan["stages"][0], 1)][:2]
        self.assertEqual(order, {"tiebreak": ["T1", "T3"], "rpwr": ["T3", "T1"], "nrr": ["T1", "T3"]})

    def test_points_beat_nrr(self):
        plan = league_plan("nrr")
        play_all(plan)
        big = dict(TUP, T2=(900, 5, 10, 5, 120, 120), T4=(900, 5, 10, 5, 120, 120))
        nrr_stats(plan, big)
        self.assertEqual([r["team"] for r in p.standings(plan["stages"][0], 1)][:2], ["T1", "T3"])

    def test_missing_statistics_never_qualify_automatically(self):
        plan = league_plan("nrr")
        play_all(plan)
        stage = plan["stages"][0]
        nrr_stats(plan, TUP, skip={stage["fixtures"][0]["id"]})
        self.assertIsNone(stage["qualified"])
        self.assertTrue(any("NRR statistics missing" in r and "T1" in r for r in p.waiting_reason(stage)))

    def test_statistics_without_ball_counts_make_nrr_unavailable_but_not_rpwr(self):
        plan = league_plan("nrr")
        play_all(plan)
        nrr_stats(plan, TUP, with_balls=False)                                      # as recorded before NRR existed
        self.assertIsNone(plan["stages"][0]["qualified"])
        self.assertTrue(all(v is None for v in p.metric_values(plan["stages"][0], 1, "nrr").values()))
        self.assertTrue(all(v is not None for v in p.metric_values(plan["stages"][0], 1, "rpwr").values()))

    def test_equal_nrr_needs_confirmed_order_and_staff_can_override_missing(self):
        plan = league_plan("nrr")
        play_all(plan)
        nrr_stats(plan, dict(TUP, T3=TUP["T1"], T4=TUP["T2"]))
        stage = plan["stages"][0]
        self.assertIsNone(stage["qualified"])
        with self.assertRaises(p.PlanError):
            p.resolve_tie(plan, 1, 1, ["T2", "T1", "T3", "T4"])
        p.resolve_tie(plan, 1, 1, ["T3", "T1", "T2", "T4"])
        self.assertEqual(stage["qualified"], ["T3", "T1"])
        plan = league_plan("nrr")
        play_all(plan)
        p.resolve_tie(plan, 1, 1, ["T3", "T1", "T2", "T4"])                          # no statistics at all
        self.assertEqual(plan["stages"][0]["qualified"], ["T3", "T1"])

    def test_cannot_reorder_teams_with_different_nrr(self):
        plan = league_plan("nrr", top=4)
        play_all(plan)
        nrr_stats(plan, dict(TUP, T4=TUP["T2"]))
        with self.assertRaises(p.PlanError) as caught:
            p.resolve_tie(plan, 1, 1, ["T3", "T1", "T2", "T4"])                      # T1 has the higher NRR
        self.assertIn("NRR", str(caught.exception))

    def test_unplayed_matches_do_not_count_and_duplicates_are_ignored(self):
        plan = league_plan("nrr")
        nrr_stats(plan, TUP)                                                         # statistics before any result
        self.assertTrue(all(v is None for v in p.metric_values(plan["stages"][0], 1).values()))
        f = plan["stages"][0]["fixtures"][0]
        other = {t: dict(rs=999, wl=0, rc=0, wt=0, bf=6, bb=6) for t in (f["a"], f["b"])}
        self.assertFalse(p.record_stats(plan, f["id"], 1, other))                    # different source: first import wins
        self.assertEqual(f["stats"]["teams"][f["a"]]["rs"], TUP[f["a"]][0])
        with self.assertRaises(p.PlanError):                                         # bf without bb is malformed
            p.record_stats(plan, f["id"], 2001, {t: dict(rs=1, wl=0, rc=1, wt=0, bf=6) for t in (f["a"], f["b"])})

    def test_switching_method_preserves_finished_stages(self):
        plan = league_plan("rpwr")
        play_all(plan)
        nrr_stats(plan, TUP)
        stage = plan["stages"][0]
        self.assertEqual(stage["qualified"], ["T3", "T1"])                           # RPWR order, now final
        before = [dict(f) for f in stage["fixtures"]]
        self.assertEqual(p.set_ranking(plan, "Main", "nrr"), [])
        self.assertEqual(stage["ranking"], "rpwr")
        self.assertEqual(stage["qualified"], ["T3", "T1"])
        self.assertEqual(stage["fixtures"], before)

    def test_switching_unfinished_stage_to_nrr(self):
        plan = league_plan("tiebreak")
        self.assertEqual(p.set_ranking(plan, "Main", "nrr"), [1])
        play_all(plan)
        nrr_stats(plan, TUP)
        self.assertEqual(plan["stages"][0]["qualified"], ["T1", "T3"])

    def test_result_correction_with_nrr(self):
        plan = league_plan("nrr", top=1)
        for f in plan["stages"][0]["fixtures"]:
            f["winner"] = "T1" if "T1" in (f["a"], f["b"]) else f["a"]
        p.refresh(plan)
        nrr_stats(plan, TUP)
        stage = plan["stages"][0]
        fixture = next(f for f in stage["fixtures"] if "T1" in (f["a"], f["b"]))
        p.correct_result(plan, fixture["id"], "a" if fixture["winner"] == fixture["b"] else "b")
        rows = p.standings(stage, 1)
        self.assertIn("stats", fixture)
        self.assertEqual(stage["qualified"], [rows[0]["team"]])
        self.assertIn("nrr", rows[0])

    def test_knockout_progression_after_nrr_league(self):
        plan = p.validate_plan("Cup", TEAMS, [
            dict(competition="Main", name="Groups", source="all", kind="league", groups=1, legs=1, top=2, ranking="nrr"),
            dict(competition="Main", name="Final", source=[1, "qualified"], kind="knockout")])
        p.refresh(plan)
        play_all(plan)
        self.assertIsNone(plan["stages"][1]["entrants"])                             # waits: NRR needed for the tie
        nrr_stats(plan, TUP)
        self.assertEqual(plan["stages"][1]["entrants"], ["T1", "T3"])
        final = plan["stages"][1]["fixtures"][0]
        self.assertEqual((final["a"], final["b"]), ("T1", "T3"))

    def test_table_pages_expose_nrr(self):
        teams = [f"Team {i:02d}" for i in range(12)]
        plan = p.validate_plan("Big", teams, [dict(competition="Main", name="L", source="all", kind="league",
                                                   groups=1, legs=1, top=2, ranking="nrr")])
        p.refresh(plan)
        pages = flow.table_pages(plan["stages"][0], designs.ROWS_PER_PAGE)
        self.assertEqual([len(rows) for *_, rows in pages], [10, 2])
        self.assertTrue(all("nrr" in r and "rpwr" not in r for *_, rows in pages for r in rows))


class DesignsTest(unittest.TestCase):
    def rows(self, n, logo=None):
        return [dict(team_name=f"Team {i + 1}", matches_won=3, matches_lost=1, points=6, history=list("WWLWL"),
                     rpwr=Fraction(25, 18), nrr=Fraction(-7, 20) if i % 2 else Fraction(3, 2), logo=logo)
                for i in range(n)]

    def logo(self):
        out = io.BytesIO()
        Image.new("RGB", (64, 64), (200, 50, 50)).save(out, "PNG")
        return out.getvalue()

    def test_every_design_matches_its_own_measured_grid(self):
        for key, d in designs.DESIGNS.items():
            with self.subTest(key):
                self.assertEqual(Image.open(d.background).size, (1672, 941))
                horizontal, vertical = measure_grid(d.background)
                body = [y for y in horizontal if y > 300]
                self.assertEqual(len(body), 11)
                for measured, configured in zip(body[:10], d.row_lines):
                    self.assertAlmostEqual(measured, configured, delta=1.5)
                # The bottom edge is a thick border: the configured line is its inner edge.
                self.assertTrue(0 <= body[10] - d.row_lines[10] <= 4)
                # POS cell, P/W/L/PTS centres and the metric centre lie between the measured vertical rules.
                inner = [x for x in vertical if 200 < x < 1500]
                centres = [(a + b) / 2 for a, b in zip(inner, inner[1:])]
                expected = list(d.stat_x) + ([d.metric_x] if d.metric else [])
                for x in expected:
                    self.assertTrue(any(abs(x - c) <= 4 for c in centres), f"{key}: {x} is not a column centre {centres}")

    def test_columns_per_design(self):
        self.assertIsNone(designs.NORMAL.metric)
        self.assertEqual((designs.RPWR.metric, designs.NRR.metric), ("rpwr", "nrr"))
        self.assertEqual(designs.design_for("tiebreak"), designs.NORMAL)
        self.assertEqual(designs.design_for("rpwr"), designs.RPWR)
        self.assertEqual(designs.design_for("nrr"), designs.NRR)
        self.assertEqual(designs.design_for("bogus"), designs.NORMAL)

    def test_text_stays_inside_cells_and_off_the_rules(self):
        for key, d in designs.DESIGNS.items():
            with self.subTest(key):
                base = designs.on_shared_background(Image.open(d.background).convert("RGB"))
                mask = changed(base, Image.open(designs.render(d, "A", self.rows(10, self.logo()))))
                horizontal, vertical = measure_grid(d.background)
                body = [y for y in horizontal if y > 300]
                self.assertTrue(empty(mask, (0, 0, 1672, 262)))
                for y in body[:-1]:
                    self.assertTrue(empty(mask, (int(vertical[1]) + 4, int(y) - 1, int(vertical[-2]) - 4, int(y) + 2)), f"{key} rule {y}")
                for x in vertical[1:-1]:
                    self.assertTrue(empty(mask, (int(x) - 1, 340, int(x) + 2, 825)), f"{key} vertical {x}")
                inner = vertical[1:-1]
                for i in range(10):
                    for a, b in zip(inner, inner[1:]):
                        box = (int(a) + 3, int(body[i]) + 3, int(b) - 2, int(body[i + 1]) - 2)
                        self.assertFalse(empty(mask, box), f"{key} row {i + 1} cell {a}-{b} empty")

    def test_rank_numbers_on_later_pages_leave_no_visible_patch(self):
        for key, d in designs.DESIGNS.items():
            with self.subTest(key):
                blank = Image.open(designs.render(d, "A", [], rank_offset=10)).convert("RGB")
                original = designs.on_shared_background(Image.open(d.background).convert("RGB"))
                for top, bottom in zip(d.row_lines, d.row_lines[1:]):
                    cell = (126, int(top) + 5, 232, int(bottom) - 4)
                    self.assertLess(blank.crop(cell).getchannel("G").getextrema()[1], 110, "digits must be gone")
                    # Smooth: no hard edge where the rebuilt area meets the untouched pixels.
                    left_edge = blank.crop((d.pos_box[0] + 8, int(top) + 6, d.pos_box[0] + 22, int(bottom) - 5))
                    for y in range(left_edge.size[1]):
                        a = blank.getpixel((d.pos_box[0] + 13, int(top) + 6 + y))
                        b = blank.getpixel((d.pos_box[0] + 15, int(top) + 6 + y))
                        self.assertLessEqual(max(abs(u - v) for u, v in zip(a, b)), 6)
                    # And the rebuilt cell is close to the untouched rows' own pixels at its edges.
                    ref = original.getpixel((d.pos_box[0] + 4, int((top + bottom) / 2)))
                    got = blank.getpixel((d.pos_box[0] + 4, int((top + bottom) / 2)))
                    self.assertEqual(ref, got)
                drawn = Image.open(designs.render(d, "A", self.rows(3), rank_offset=10)).convert("RGB")
                self.assertFalse(empty(changed(blank, drawn), (140, 335, 215, 480)))

    def test_nrr_signs_and_not_available(self):
        d = designs.NRR
        rows = self.rows(3)
        rows[0]["nrr"], rows[1]["nrr"], rows[2]["nrr"] = Fraction(1), Fraction(-1, 4), None
        plain = Image.open(designs.render(d, "A", self.rows(3)))
        shown = Image.open(designs.render(d, "A", rows))
        self.assertFalse(empty(changed(plain, shown), (1154, 340, 1318, 480)))        # the NRR column reflects the values
        # +1.000 is drawn green, -0.250 red, N/A muted grey.
        def dominant(row):
            y = d.row_centres[row]
            colours = [shown.convert("RGB").getpixel((x, yy)) for x in range(1160, 1312) for yy in range(y - 12, y + 12)]
            return max(colours, key=lambda c: (c[0] - c[1]) if row == 1 else (c[1] - c[0]) if row == 0 else -abs(c[0] - c[1]) + c[2] * 0)
        self.assertGreater(dominant(0)[1], dominant(0)[0])
        self.assertGreater(dominant(1)[0], dominant(1)[1])

    def test_pagination_and_limits_every_design(self):
        for d in designs.DESIGNS.values():
            self.assertEqual(Image.open(designs.render(d, "A", self.rows(10))).size, (1672, 941))
            with self.assertRaises(ValueError):
                designs.render(d, "A", self.rows(11))
        self.assertEqual([len(r) for _, r in designs.paginate(self.rows(25))], [10, 10, 5])

    def test_long_names_na_and_logos_render_on_every_design(self):
        for d in designs.DESIGNS.values():
            rows = self.rows(3, self.logo())
            rows[0].update(team_name="An Exceptionally Long Team Name That Cannot Possibly Fit In The Cell",
                           rpwr=None, nrr=None)
            designs.render(d, "Group A", rows)

    def test_classic_files_are_kept_as_backups(self):
        from cogs.shared.paths import ASSETS_DIR
        for name in ("points_table_landscape_bg.png", "points_table_background.jpeg", "points_table_rpwr_bg.png"):
            self.assertTrue((ASSETS_DIR / name).is_file(), name)
        mod = importlib.import_module("cogs.standings.points_table")
        buffer = mod.make_table_image("A", [dict(team_name="X", matches_won=1, matches_lost=0, points=2, history=["W"])], "Kashmir Titans")
        self.assertEqual(Image.open(buffer).size, (1376, 768))


if __name__ == "__main__":
    unittest.main()
