"""Catches ON/OFF in player ratings, strike-rate comparison and the shared team record."""
import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from cogs.rendering import insights_image, teaminfo_image as ti, versus_cards, xi_image
from cogs.standings.record import team_record
from cogs.statistics import awards, similar, strengths
from cogs.statistics.lb import _totals
from cogs.statistics.stats import fantasy_raw_points
from cogs.teams import xi_engine
from cogs.teams.compareteams import CompareTeams
from tests.rating_fixture import league


def fantasy(rows):
    return fantasy_raw_points(rows)[2]


def profiles(index):
    return [xi_engine.profile(uid, rows, *index["fielding_players"][uid], _totals, fantasy,
                              fielding=index["fielding_enabled"])
            for uid, rows in index["players"].items()]


class RatingsRespectCatchesTests(unittest.TestCase):
    def test_off_removes_catches_from_every_number_without_touching_records(self):
        index = league(fielding=False)
        before = dict(index["fielding_players"])
        people = profiles(index)
        pool = xi_engine.Pool(people)
        for p in (xi_engine.rate(dict(p), pool) for p in people):
            self.assertEqual((p["catches"], p["drops"], p["catch_eff"], p["field"]), (0, 0, None, None))
            self.assertEqual(p["fantasy"], float(fantasy(index["players"][p["uid"]])))
        self.assertEqual(index["fielding_players"], before)
        self.assertIsNone(xi_engine.strength([xi_engine.rate(dict(p), pool) for p in people[:11]])["fielding"])

    def test_off_rating_ignores_what_was_caught(self):
        def rated(caught):
            index = league(fielding=False)
            index["fielding_players"] = {uid: (caught, 0) for uid in index["players"]}
            people = profiles(index)
            pool = xi_engine.Pool(people)
            return [xi_engine.rate(dict(p), pool)["value"] for p in people]

        self.assertEqual(rated(0), rated(25))

    def test_on_keeps_the_ten_percent_fielding_weight(self):
        people = profiles(league())
        pool = xi_engine.Pool(people)
        p = xi_engine.rate(dict(people[0]), pool)
        self.assertIsNotNone(p["field"])
        self.assertGreater(p["fantasy"], 0)

    def test_awards_similarity_and_team_report_follow_the_setting(self):
        on, off = league(), league(fielding=False)
        self.assertIsNotNone(awards.compute_awards(on, _totals, fantasy).get("gloves"))
        self.assertIsNone(awards.compute_awards(off, _totals, fantasy).get("gloves"))
        model = similar.build_model(off, _totals, fantasy)
        self.assertNotIn("catch_pm", [f[0] for f in model["features"]])
        self.assertNotIn("SAFE HANDS", model["limits"])
        key = "mumbai"
        numbers = strengths.team_numbers(off["stats"][key], off["fielding"][key], None, _totals, fantasy,
                                         fielding=False)
        self.assertIsNone(numbers["metrics"]["catch_pm"])
        report = strengths.scout(key, {key: numbers, "other": numbers})
        self.assertNotIn("FIELDING", [g["label"] for g in report["grades"]])

    def test_the_index_is_rebuilt_when_the_setting_changes(self):
        db = sqlite3.connect(":memory:")
        cog = CompareTeams(SimpleNamespace(db=db, get_cog=lambda name: SimpleNamespace(db=db)))
        setting = [True]
        with mock.patch.object(cog, "_fielding_enabled", lambda guild: setting[0]):
            first = cog._guild_rows(1)
            self.assertIs(cog._guild_rows(1), first)
            setting[0] = False
            second = cog._guild_rows(1)
        self.assertIsNot(second, first)
        self.assertFalse(second["fielding_enabled"])
        db.close()


class StrikeRateTests(unittest.TestCase):
    def test_compareplayers_counts_batting_strike_rate_as_a_win(self):
        people = profiles(league())
        pool = xi_engine.Pool(people)
        a = xi_engine.rate(dict(people[0]), pool)
        seen = []
        real = insights_image._draw_row

        def record(d, x1, x2, y, row, *args, **kwargs):
            seen.append(row)
            return real(d, x1, x2, y, row, *args, **kwargs)

        with mock.patch.object(insights_image, "_draw_row", record):
            insights_image.render_compare_players({"a": {"name": "a", "p": a}, "b": {"name": "b", "p": a}})
        batting = next(r for r in seen if r["label"] == "Strike rate")
        self.assertEqual(batting["better"], "high")


class TeamRecordTests(unittest.TestCase):
    STANDING = {"won": 3, "lost": 1, "tied": 1, "no_results": 1, "points": 8, "group": "A", "rank": 1, "of": 4}

    def test_ties_are_decided_matches_and_no_results_are_not(self):
        record = team_record(self.STANDING)
        self.assertEqual((record.played, record.decided, record.win_rate), (6, 5, 60.0))
        self.assertIsNone(team_record({"no_results": 2}).win_rate)
        self.assertIsNone(team_record(None).win_rate)

    def test_every_team_report_shows_the_same_record(self):
        self.assertEqual(ti._record(self.STANDING), (6, 3, 1, 1, 1, 0.6))
        self.assertEqual(CompareTeams._shown_record({"standing": self.STANDING}), (6, 3, 60.0, 8))
        side = {"standing": self.STANDING, "name": "x", "roster_size": 12, "totals": {}}
        rows = versus_cards.team_inputs(side, dict(side, standing=None))[2]
        self.assertEqual(next(r for r in rows if r["label"] == "WIN RATE")["a"], 60.0)
        index = league()
        numbers = strengths.team_numbers(index["stats"]["mumbai"], {}, self.STANDING, _totals, fantasy)
        self.assertEqual(numbers["metrics"]["win_rate"], 60.0)

    def test_predictions_keep_their_own_won_lost_figure(self):
        self.assertEqual(CompareTeams._record({"standing": self.STANDING})[:3], (4, 3, 75.0))


class XiImageTests(unittest.TestCase):
    def test_batter_cards_swap_catches_for_strike_rate_when_off(self):
        people = profiles(league(fielding=False))
        pool = xi_engine.Pool(people)
        labels = [label for label, _v in xi_image._stat_values(xi_engine.rate(dict(people[0]), pool))]
        self.assertNotIn("CATCH", labels)
        self.assertIn("SR", labels)


if __name__ == "__main__":
    unittest.main()
