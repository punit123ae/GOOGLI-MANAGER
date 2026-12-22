import unittest
from unittest.mock import patch

from PIL import Image

from cogs.rendering import premium_image as art
from cogs.rendering.lb_card import render_card
from cogs.rendering.report_frame import ReportCanvas
from cogs.rendering.stats_design6 import render
from tests.stats6_fixture import member, rows
from tests.teaminfo_fixture import png


class SharedImageTests(unittest.TestCase):
    def test_brand_rule_tracks_both_comparison_sides(self):
        image = Image.new("RGB", (1600, 100), art.INK)
        art.header(image, "PLAYER HEAD TO HEAD", "League", (215, 58, 95), secondary=(65, 141, 231))
        left, right = image.getpixel((54, 55)), image.getpixel((1546, 55))
        self.assertGreater(left[0], left[2])
        self.assertGreater(right[2], right[0])
        self.assertEqual(image.getpixel((47, 55)), art.INK)

    def test_dark_bright_and_identical_colours_preserve_team_hues(self):
        maroon, gold = (46, 6, 17), (255, 210, 45)
        canvas = ReportCanvas(maroon, gold)
        west, east = canvas.image.getpixel((260, 300)), canvas.image.getpixel((1340, 450))
        self.assertGreater(west[0], west[1] + 24)
        self.assertGreater(east[1], west[1] + 20)
        identical = ReportCanvas(gold, gold)
        self.assertNotEqual(identical.a, identical.b)
        self.assertGreater(identical.b[0], identical.b[2])
        self.assertEqual(ReportCanvas().a, ReportCanvas(art.SLATE).a)

    def test_player_renders_ignore_unused_crest_bytes(self):
        crest = png((64, 64), (230, 70, 42, 255))
        entry = {"rank": 1, "value": "100", "name": "Long Player Name", "team": "Example Club"}
        with patch.object(art.ti, "_open", wraps=art.ti._open) as decode:
            player = render_card("League", "Batting", "Runs", [dict(entry, logo=crest)], 1, 1, 1)
        self.assertNotIn(crest, [call.args[0] for call in decode.call_args_list])
        self.assertEqual(player, render_card("League", "Batting", "Runs", [entry], 1, 1, 1))
        team = dict(entry, is_team=True)
        self.assertNotEqual(render_card("League", "Batting", "Runs", [team], 1, 1, 1),
                            render_card("League", "Batting", "Runs", [dict(team, logo=crest)], 1, 1, 1))
        profile = render(member(), rows(3), team_color=(46, 6, 17), team_logo=crest).getvalue()
        self.assertEqual(profile, render(member(), rows(3), team_color=(46, 6, 17)).getvalue())
