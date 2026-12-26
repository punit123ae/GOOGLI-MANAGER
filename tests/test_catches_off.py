"""With catches off, no graphic or win chance may still carry a fielding category."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import ImageDraw

from cogs.rendering import match_preview_image, premium_image as art, stats_design6, versus_image
from cogs.statistics import h2h, stats
from cogs.teams.compareteams import predict
from tests.stats6_fixture import member, recent, rows


def side(catches):
    totals = dict(runs=600, bat_avg=30.0, strike_rate=150.0, balls_faced=400, wickets=30,
                  economy=8.0, bowl_avg=20.0, bowl_sr=12.0, balls_bowled=360)
    return dict(name="Alpha", totals=totals, catches=catches, drops=2, matches=5, batted=True,
                bowled=True, gini=0.3, standing=None, record=None, roster=11)


class CatchesOffTests(unittest.TestCase):
    def test_prediction_ignores_fielding(self):
        try:
            strong = predict(side(30), side(3), fielding_enabled=False)
            weak = predict(side(3), side(30), fielding_enabled=False)
            with_fielding = predict(side(30), side(3))
        except KeyError as exc:
            self.fail(f"test input is missing {exc}")
        self.assertNotIn("FIELDING", [f["label"] for f in strong["factors"]])
        self.assertEqual(strong["a"], weak["a"])
        self.assertIn("FIELDING", [f["label"] for f in with_fielding["factors"]])
        self.assertGreater(with_fielding["a"], strong["a"])

    def test_backdrop_is_the_same_on_every_build(self):
        first = art.backdrop((320, 180), (200, 40, 40)).tobytes()
        art.backdrop.cache_clear()
        self.assertEqual(first, art.backdrop((320, 180), (200, 40, 40)).tobytes())

    def test_preview_excludes_fielding_labels_and_keeps_batting_and_bowling(self):
        a = {**side(30), "name": "Alpha", "roster": "11 players"}
        b = {**side(3), "name": "Beta", "roster": "11 players"}
        for enabled in (True, False):
            with self.subTest(enabled=enabled), patch.object(ImageDraw.ImageDraw, "text") as draw:
                chance = predict(a, b, fielding_enabled=enabled)
                match_preview_image.render_match_preview({"a": a, "b": b, "prediction": chance})
                labels = [str(call.args[1]).upper() for call in draw.call_args_list]
                self.assertIn("BATTING", labels)
                self.assertIn("BOWLING", labels)
                self.assertEqual(any("FIELDING" in label for label in labels), enabled)

    def test_design6_and_legacy_fallback_ignore_recorded_fielding_when_disabled(self):
        history = rows(5)
        for renderer in (stats_design6.render, stats.make_stats_image_design6_legacy):
            for enabled in (True, False):
                with self.subTest(renderer=renderer.__name__, enabled=enabled), patch.object(ImageDraw.ImageDraw, "text") as draw:
                    renderer(member(), history, fielding_enabled=enabled, fielding_points=50,
                             catches_caught=10, recent_matches=recent(5, history))
                    labels = [str(call.args[1]).upper() for call in draw.call_args_list]
                    self.assertEqual("FIELDING" in labels, enabled)
                    self.assertEqual(any("CATCH" in label for label in labels), enabled)
        result = stats_design6.collect(member(), history, fielding_enabled=False, fielding_points=50)
        self.assertEqual(result["fantasy"], result["bat_pts"] + result["bowl_pts"])

    def test_graph_hides_fielding_in_both_the_legend_and_match_totals(self):
        recorded = [{"opponent": "Coastal XI", "bat": 6, "bowl": 3, "field": 11, "total": 20}]
        for enabled, total in ((True, 20), (False, 9)):
            with self.subTest(enabled=enabled), patch.object(ImageDraw.ImageDraw, "text") as draw:
                stats.make_form_graph_image(member(), recorded, fielding_enabled=enabled)
                labels = [str(call.args[1]) for call in draw.call_args_list]
                self.assertIn(f"FP {total:.1f}", labels)
                self.assertEqual("FIELDING" in labels, enabled)

    def test_comparison_keeps_both_role_colours(self):
        background = versus_image._split_background((36, 95, 208), (193, 55, 73))
        left, right = background.getpixel((220, 250)), background.getpixel((1380, 250))
        self.assertGreater(left[2], left[0])
        self.assertGreater(right[0], right[2])

    def test_head_to_head_reflows_the_fantasy_card(self):
        a = {"name": "Alpha", "color": (35, 96, 210)}
        b = {"name": "Beta", "color": (201, 58, 77)}
        for enabled in (True, False):
            groups, _ = h2h._image_groups(rows(5), rows(4), (8, 1), (5, 3), fielding_enabled=enabled)
            with self.subTest(enabled=enabled), patch.object(ImageDraw.ImageDraw, "text") as draw:
                versus_image.render_h2h_page({"a": a, "b": b, "groups": groups}, 0)
            labels = [str(call.args[1]).upper() for call in draw.call_args_list]
            self.assertEqual("FIELDING & FANTASY" in labels, enabled)
            self.assertEqual("TOTAL FANTASY POINTS" in labels, not enabled)

    def test_team_comparison_fits_a_five_metric_column(self):
        entry = {"name": "Alpha"}
        groups = [{"title": "Record", "color": art.FANTASY,
                   "rows": [versus_image.stat_row(label, 12, 9) for label in
                            ("Played", "Wins", "Win rate", "Points", "Fantasy points")]}] * 4
        with patch.object(versus_image, "_tug", wraps=versus_image._tug) as bars:
            versus_image.render_compare_page({"a": entry, "b": entry, "groups": groups}, 0)
        self.assertEqual(len(bars.call_args_list), 20)
        self.assertTrue(all(call.args[3] + call.args[4] <= 852 for call in bars.call_args_list))


class StatsPageTests(unittest.IsolatedAsyncioTestCase):
    async def test_stat_embeds_discard_previous_image_attachment(self):
        view = stats.StatsView(7, 7, b"image", "overview", "deep")
        self.addCleanup(view.stop)
        interaction = SimpleNamespace(user=SimpleNamespace(id=7), response=SimpleNamespace(edit_message=AsyncMock()))
        for page in ("overview", "deep"):
            await view.show(interaction, page)
            self.assertEqual(interaction.response.edit_message.call_args.kwargs["attachments"], [])
            self.assertEqual(interaction.response.edit_message.call_args.kwargs["embed"], page)


if __name__ == "__main__":
    unittest.main()
