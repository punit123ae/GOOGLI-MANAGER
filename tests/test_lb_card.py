"""Render checks for the +lb picture card."""
import io
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from cogs.statistics.lb import LAST_GATE_METRICS, METRICS, PAGE_SIZE
from cogs.rendering.lb_card import _form, _personal_accent, _podium, _split_value, _trend, render_card
from cogs.rendering.premium_image import FANTASY
from cogs.rendering.lb_compact import render_card as render_compact


def picture(mode="RGB", size=(64, 64)):
    out = io.BytesIO()
    Image.new(mode, size, "red").save(out, "PNG")
    return out.getvalue()


def entry(rank, **extra):
    data = {"rank": rank, "name": f"player_{rank}", "value": "12", "team": "Blazers", "delta": 1,
            "avatar": picture(), "logo": picture("RGBA"), "support": [("RUNS", 4), ("WICKETS", 2), ("MATCHES", 1)],
            "recent": "LAST 5 R/W  1/0 · 2/1 · 3/2 · 4/3 · 5/4"}
    data.update(extra)
    return data


def size(category="Batting", label="Runs", entries=(), page=1, **kwargs):
    png = render_card("Cup", category, label, list(entries), page, 2, 20, **kwargs)
    return Image.open(io.BytesIO(png)).size


class LeaderboardCardTests(unittest.TestCase):
    def test_every_metric_of_both_competition_sets_renders(self):
        entries = [entry(i) for i in range(1, 11)]
        for metrics in (METRICS, LAST_GATE_METRICS):
            for category, items in metrics.items():
                for _, label in items:
                    with self.subTest(category=category, label=label):
                        self.assertEqual(size(category, label, entries[:3]), (1920, 1080))

    def test_landscape_dimensions_and_ten_players_per_page(self):
        first = [entry(i) for i in range(1, PAGE_SIZE + 1)]
        later = [entry(i) for i in range(11, 21)]
        for page, entries in ((1, first), (2, later), (1, first + [entry(11)])):
            self.assertEqual(size(entries=entries, page=page), (1920, 1080))
        for count in (1, 2, 3, 4):
            with self.subTest(count=count):
                size(entries=first[:count])
        self.assertEqual(size(), (1920, 1080))

    def test_compact_keeps_historical_size_and_file_type(self):
        first, *rows = [entry(i) for i in range(11, 21)]
        data = render_compact("Cup • Fielding", "Most Catches Caught", first, rows, None,
                              "PAGE 2/2", modern_background=True, server_name="Googli League")
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual((image.size, image.format), ((1024, 1535), "JPEG"))

    def test_missing_images_long_text_and_team_boards(self):
        long = "An extremely long name that cannot possibly fit in one plaque " * 3
        entries = [entry(i, name=long, team=long, avatar=None, logo=None, delta=None, support=[], recent=None,
                         value=f"{long} (14 catches)") for i in range(1, 11)]
        size("Team Fielding", "Team's Best Fielder", entries, you={})
        size("Team Fielding", "Best Team Catch Efficiency",
             [entry(i, is_team=True, value="83.33% (5/6)", team=None) for i in range(1, 6)],
             you={"rank": 2, "value": "83.33% (5/6)"}, server_name=long)

    def test_value_and_form_parsing(self):
        self.assertEqual(_split_value("83.33% (5/6)"), ("83.33%", "5/6"))
        self.assertEqual(_split_value("ace_11 (4 catches)"), ("4", "ace_11"))
        self.assertEqual(_split_value("7/54"), ("7/54", ""))
        self.assertEqual(_form("LAST 2 WKTS  3 · 0"), ("Last 2 wickets", ["3", "0"]))
        self.assertEqual(_form(None), (None, []))

    def test_fantasy_form_fits_three_digit_runs_and_double_digit_wickets(self):
        draw = ImageDraw.Draw(Image.new("RGB", (300, 50)))
        with patch.object(draw, "text", wraps=draw.text) as text:
            _trend(draw, 0, 6, ["100/4", "123/10"], (255, 196, 64), wide=True)
        self.assertEqual([call.args[1] for call in text.call_args_list], ["100/4", "123/10"])

    def test_fantasy_podium_separates_form_name_and_large_decimal_total(self):
        draw_text = ImageDraw.ImageDraw.text
        observed = {}

        def capture(draw, xy, value, *args, **kwargs):
            if value in ("beast_highonlife", "Coastal Bay Academy Cricket Club", "123", "10",
                         "98765.43", "478", "POINTS"):
                observed[value] = draw.textbbox(xy, value, font=kwargs["font"], anchor=kwargs["anchor"])
            return draw_text(draw, xy, value, *args, **kwargs)

        for rank, box, value in ((1, (0, 0, 672, 313), "98765.43"),
                                 (2, (0, 0, 543, 285), "478")):
            with self.subTest(rank=rank, value=value):
                observed.clear()
                item = entry(rank, name="beast_highonlife", team="Coastal Bay Academy Cricket Club",
                             value=value, recent="LAST 5 R/W  123/10 · 95/4 · 48/3 · 72/1 · 0/0")
                with patch.object(ImageDraw.ImageDraw, "text", capture):
                    _podium(Image.new("RGB", box[2:]), box, item, FANTASY, "FANTASY POINTS", None, fantasy=True)
                score = observed[value]
                self.assertLess(observed["123"][2], score[0])
                self.assertLess(observed["123"][3], observed["10"][1])
                self.assertLess(observed["Coastal Bay Academy Cricket Club"][3], score[1])
                self.assertLessEqual(score[3], observed["POINTS"][1])
                for left, top, right, bottom in observed.values():
                    self.assertTrue(0 <= left < right <= box[2] and 0 <= top < bottom <= box[3])

    def test_requester_badges_and_off_page_footer(self):
        team = entry(12, is_team=True, team=None, support=[])
        viewer = {"rank": 12, "value": "12", "team_color": (38, 124, 229)}
        with patch("cogs.rendering.premium_image.caption") as caption, patch("cogs.rendering.premium_image.put") as put:
            render_card("Cup", "Team Fielding", "Most Catches as a Team", [team], 2, 2, 12, you=viewer)
            self.assertIn("YOUR TEAM", [c.args[2] for c in caption.call_args_list])
            self.assertFalse(any(str(c.args[2]).startswith("YOUR RANK") for c in put.call_args_list))
            put.reset_mock()
            render_card("Cup", "Team Fielding", "Most Catches as a Team", [], 1, 2, 12, you=viewer)
            self.assertTrue(any("YOUR RANK  #12" in str(c.args[2]) for c in put.call_args_list))
        self.assertNotEqual(_personal_accent(viewer, FANTASY), FANTASY)
        self.assertEqual(_personal_accent({"team_color": (98, 98, 98)}, FANTASY), FANTASY)


if __name__ == "__main__":
    unittest.main()
