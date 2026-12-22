"""Comparison graphics: catches ON/OFF, form results, long names and recent-form wording."""
import io
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from cogs.rendering import insights_image, stats_design6 as d6, teaminfo_image as ti, versus_image as vi
from cogs.statistics.h2h import PlayerH2H, _image_groups, _overall_groups
from cogs.statistics.lb import _totals
from cogs.teams.compareteams import CompareTeams
from cogs.tournaments import comp_settings
from tests import stats6_fixture as sf

BLUE, RED = (30, 100, 220), (214, 40, 57)


def captured_text(module, call):
    """Every string the module draws with teaminfo's _text while ``call`` runs."""
    seen, real = [], module._text

    def record(d, xy, value, *args, **kwargs):
        seen.append(str(value))
        return real(d, xy, value, *args, **kwargs)

    with mock.patch.object(module, "_text", record):
        call()
    return seen


def side(standing=None):
    rows = [dict(row, mid=row["source_message_id"]) for row in sf.rows(8)]
    return {"totals": _totals(rows), "has_rows": True, "highest": 150, "catches": 10, "drops": 2,
            "fantasy": 500.0, "standing": standing}


class CatchesSettingTests(unittest.TestCase):
    def test_h2h_reads_the_saved_setting(self):
        db = sqlite3.connect(":memory:")
        cog = PlayerH2H(SimpleNamespace(db=db))
        self.assertTrue(cog._fielding_enabled(1))
        db.execute("INSERT INTO competition_settings (guild_id, competition, fielding_enabled) VALUES (1, ?, 0)",
                   ("MAIN TOURNAMENT",))
        self.assertFalse(cog._fielding_enabled(1))
        self.assertTrue(cog._fielding_enabled(2))
        db.close()

    def test_h2h_cards_drop_fielding_and_its_fantasy_points(self):
        rows = sf.rows(6)
        on, on_totals = _image_groups(rows, rows, (10, 1), (0, 0))
        off, off_totals = _image_groups(rows, rows, (10, 1), (0, 0), False)
        self.assertEqual(on_totals[0] - on_totals[1], 40)
        self.assertEqual(off_totals[0], off_totals[1])
        self.assertEqual([r["label"] for r in off[2]["rows"]], ["Batting pts", "Bowling pts", "Total fantasy"])
        overall, totals = _overall_groups(rows, (10, 1), {2: rows}, {2: (0, 0)}, False)
        self.assertEqual(overall[2]["title"], "FANTASY")
        self.assertEqual(totals[0], totals[1])

    def test_team_cards_drop_fielding_and_keep_fantasy_without_it(self):
        cog = CompareTeams(None)
        groups = cog._groups(side(), side(), fielding_enabled=False)
        self.assertEqual([g["title"] for g in groups], ["BATTING", "BOWLING", "RECORD & FANTASY"])
        fantasy = groups[2]["rows"][-1]
        self.assertEqual((fantasy["label"], fantasy["a"]), ("Fantasy pts", 500.0 - (10 * 5 - 2 * 10)))
        self.assertEqual(len(cog._groups(side(), side())), 4)

    def test_played_counts_ties_and_no_results(self):
        standing = {"won": 4, "lost": 2, "tied": 1, "no_results": 1, "points": 9}
        record = CompareTeams(None)._groups(side(standing), side(standing))[3]["rows"]
        self.assertEqual(record[0]["a"], 8)
        self.assertEqual(record[1]["a"], 4)


class RendererTests(unittest.TestCase):
    def test_tie_and_no_result_are_not_drawn_as_losses(self):
        canvas = vi._ComparisonCanvas(BLUE, RED)
        standing = {"group": "A", "rank": 1, "of": 4, "history": ["W", "L", "T", "NR"]}
        vi._team_block(canvas, {"name": "Falcons", "standing": standing}, canvas.a, True)
        first = 70 + 208 + 26 + 62
        colours = [canvas.image.getpixel((first + 40 * i, 203)) for i in range(4)]
        self.assertEqual(colours, [vi.WIN, vi.LOSS, vi.GOLD, vi.MUTED])

    def test_long_names_wrap_instead_of_shrinking(self):
        d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        lines, size = vi._name_lines(d, "ROYAL CHALLENGERS BENGALURU", 336, 58)
        self.assertEqual(lines, ["ROYAL CHALLENGERS", "BENGALURU"])
        self.assertGreaterEqual(size, 24)
        self.assertEqual(len(vi._name_lines(d, "ujjxyz", 374, 51)[0]), 1)

    def test_h2h_summary_keeps_both_counts_for_long_names(self):
        data = {"a": {"name": "a_very_long_player_name_one"}, "b": {"name": "a_very_long_player_name_two"},
                "matches": [{"ts": 0, "a_runs": 1, "b_runs": 2, "a_team": "A", "b_team": "B", "a_bat": "1",
                             "a_bowl": "DNB", "b_bat": "2", "b_bowl": "DNB"}],
                "match_total": 9, "a_more": 4, "b_more": 3}
        seen = captured_text(vi, lambda: vi._h2h_matches_page(data, BLUE, RED))
        summary = next(s for s in seen if "SCORED MORE" in s)
        self.assertIn("IN 4,", summary)
        self.assertTrue(summary.endswith("IN 3"), summary)

    def test_recent_average_counts_only_innings_batted(self):
        def match(runs, faced):
            return {"opponent": "X", "runs": runs, "balls_faced": faced, "wickets": 1, "balls_bowled": 6}

        chart = [match(40, 20), match(0, 0), match(20, 10)]
        seen = captured_text(ti, lambda: d6.render(sf.member(), sf.rows(3), recent_matches=chart))
        self.assertIn("LAST 3: 30 RUNS PER INNINGS  •  3 WICKETS", seen)
        self.assertIn("LAST 3 MATCHES", seen)

    def test_player_comparison_gives_a_missing_colour_its_own_side(self):
        profile = {key: 1 for key in (
            "runs", "bat_avg", "strike_rate", "matches", "r_rpm", "wickets", "bowl_avg", "economy", "bowl_sr",
            "r_wpm", "catches", "catch_eff", "drops", "fantasy", "form", "value", "bat", "bowl", "field",
            "fantasy_rating")}
        profile.update(role="Batter", style="Anchor")
        made = []

        def build(a, b):
            made.append((a, b))
            return vi._ComparisonCanvas(a, b)

        data = {"a": {"name": "one", "color": BLUE, "p": profile}, "b": {"name": "two", "color": None, "p": profile},
                "fielding_enabled": False}
        with mock.patch.object(insights_image, "_ComparisonCanvas", build):
            png = insights_image.render_compare_players(data)
        self.assertNotEqual(made[0][0], made[0][1])
        self.assertEqual(Image.open(io.BytesIO(png)).width, 1600)


if __name__ == "__main__":
    unittest.main()
