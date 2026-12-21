"""Render checks for the +lb picture card."""
import io
import unittest

from PIL import Image

from cogs.lb import LAST_GATE_METRICS, METRICS, PAGE_SIZE
from cogs.lb_card import _form, _split_value, render_card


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
                        self.assertEqual(size(category, label, entries)[0], 1600)

    def test_height_follows_page_contents_and_caps_at_ten(self):
        first = [entry(i) for i in range(1, PAGE_SIZE + 1)]
        later = [entry(i) for i in range(11, 21)]
        self.assertEqual(size(entries=first), size(entries=first + [entry(11)]))
        self.assertLess(size(entries=later, page=2)[1], size(entries=first)[1])
        for count in (1, 2, 3, 4):
            with self.subTest(count=count):
                size(entries=first[:count])
        self.assertEqual(size(), (1600, 700))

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


if __name__ == "__main__":
    unittest.main()
