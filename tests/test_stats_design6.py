"""Phase 3: premium +stats Design 6 card, fielding switch, and the preserved legacy renderer."""
import io
import unittest

from PIL import Image

from cogs.statistics import stats as S
from cogs.rendering import stats_design6 as d6
from tests.stats6_fixture import AVATAR, member, recent, rows
from tests.teaminfo_fixture import png


def draw(**kw):
    r = kw.pop("rows", None)
    r = rows(12) if r is None else r
    kw.setdefault("recent_matches", recent(10, r))
    kw.setdefault("avatar", AVATAR)
    kw.setdefault("team_name", "Punjab Kings")
    return Image.open(d6.render(kw.pop("member", member()), r, **kw))


class Design6Test(unittest.TestCase):
    def test_renders_1600x900_with_and_without_fielding(self):
        for enabled in (True, False):
            image = draw(fielding_enabled=enabled, fielding_points=45, catches_caught=9, catches_dropped=5)
            self.assertEqual(image.size, (1600, 900))

    def test_disabled_fielding_removes_the_section_and_its_points(self):
        r = rows(12)
        on = d6.collect(member(), r, fielding_points=45, catches_caught=9, catches_dropped=5, fielding_enabled=True)
        off = d6.collect(member(), r, fielding_points=45, catches_caught=9, catches_dropped=5, fielding_enabled=False)
        self.assertEqual([c[0] for c in d6.category_rows(on)], ["BATTING", "BOWLING", "FIELDING"])
        self.assertEqual([c[0] for c in d6.category_rows(off)], ["BATTING", "BOWLING"])
        self.assertEqual(off["field_pts"], 0.0)
        self.assertAlmostEqual(on["fantasy"] - off["fantasy"], 45)
        a, b = draw(fielding_enabled=True, fielding_points=45, catches_caught=9, catches_dropped=5), draw(fielding_enabled=False)
        self.assertNotEqual(a.tobytes(), b.tobytes())
        # redistributed: the right-hand card now reaches the right edge instead of leaving a gap
        self.assertGreater(len(b.crop((1380, 420, 1540, 640)).getcolors(10 ** 6)), 3)

    def test_original_fantasy_formula_is_unchanged(self):
        r = rows(12)
        c = d6.collect(member(), r, fielding_points=10, fielding_enabled=True)
        bat, bowl, _ = S.fantasy_raw_points(r, S.totals(r))
        self.assertAlmostEqual(c["fantasy"], bat + bowl + 10)
        self.assertEqual((c["bat_pts"], c["bowl_pts"]), (bat, bowl))

    def test_zero_catches_are_dashes_not_misleading_zeros(self):
        c = d6.collect(member(), rows(5), fielding_enabled=True)       # enabled but no chances recorded
        fielding = [x for x in d6.category_rows(c) if x[0] == "FIELDING"][0]
        self.assertEqual(fielding[2], "—")
        self.assertTrue(all(v == "—" for k, v in fielding[4] if k in ("DROPPED", "SUCCESS RATE", "CHANCES")))

    def test_missing_batting_or_bowling_shows_dashes(self):
        c = d6.collect(member(), rows(6, bat=False), fielding_enabled=False)
        bat = d6.category_rows(c)[0]
        self.assertEqual(bat[2], "—")
        self.assertTrue(all(v == "—" for _, v in bat[4]), bat[4])
        c = d6.collect(member(), rows(6, bowl=False), fielding_enabled=False)
        bowl = d6.category_rows(c)[1]
        self.assertEqual(bowl[2], "—")
        self.assertTrue(all(v == "—" for _, v in bowl[4]), bowl[4])
        draw(rows=rows(6, bat=False), fielding_enabled=False)
        draw(rows=rows(6, bowl=False))

    def test_edge_inputs_render(self):
        draw(rows=rows(1))                                       # a single innings
        draw(rows=rows(40))                                      # long history: only the last 10 are charted
        draw(recent_matches=[])                                  # no recent data
        draw(avatar=None, team_logo=None, ranks={})              # no avatar, no logo, no ranks
        draw(member=member("a_very_long_username_that_keeps_going_and_going_and_going"), team_name="An Unreasonably Long Registered Team Name For Testing")
        draw(ranks={"runs": 1, "wickets": "NQ", "fantasy": "#12", "fld_caught": 3})
        draw(competition_label="THE LAST GATE — SEASON 4 SPECIAL EDITION WITH A LONG NAME")

    def test_team_logo_shapes_and_colours(self):
        for size in ((900, 300), (300, 900), (512, 512), (2400, 800)):
            draw(team_logo=png(size, (30, 120, 220, 255)))
        draw(team_logo=b"broken", team_color=(255, 255, 255))      # unreadable logo, white team colour
        draw(team_logo=png((64, 64), (0, 0, 0, 255)), team_color=(0, 0, 0))

    def test_ranks_never_invented(self):
        self.assertIsNone(d6._rank_label({}, "runs"))
        self.assertEqual(d6._rank_label({"runs": 4}, "runs"), "#4")
        self.assertEqual(d6._rank_label({"runs": "#4"}, "runs"), "#4")
        self.assertEqual(d6._rank_label({"runs": "NQ"}, "runs"), "NQ")
        self.assertIsNone(d6._rank_label({"runs": 1}, None))
        self.assertIsNone(d6._rank_label({"runs": 0}, "runs"))
        self.assertIsNone(d6._rank_label({"runs": "unknown"}, "runs"))

    def test_category_stats_use_recorded_cricket_activity(self):
        r = rows(4)
        r[0].update(runs=0)
        r[1].update(runs=0, balls_faced=0, not_out=0)
        r[2].update(runs=0, not_out=0)
        c = d6.collect(member(), r, catches_caught=6, catches_dropped=2)
        batting, bowling, fielding = [dict(section[4]) for section in d6.category_rows(c)]
        self.assertEqual((batting["BALLS FACED"], batting["DUCKS"], batting["30+ SCORES"]), (40, 1, 1))
        self.assertEqual(bowling["RUNS CONCEDED"], sum(row["runs_conceded"] for row in r))
        self.assertEqual(fielding["CATCHES / MATCH"], "1.50")
        self.assertNotIn("CHANCES", fielding)
        self.assertNotIn("INNINGS", batting)


class LegacyBackupTest(unittest.TestCase):
    def test_previous_design6_renderer_is_still_available_and_unchanged_in_output_type(self):
        r = rows(8)
        out = S.make_stats_image_design6_legacy(member(), r, avatar=AVATAR, fielding_points=5, catches_caught=2,
                                                catches_dropped=1, recent_matches=recent(8, r), ranks={"runs": 1})
        self.assertEqual(Image.open(out).size, (1600, 900))
        direct = S.make_stats_image_experience(member(), r, 6, avatar=AVATAR, fielding_points=5, catches_caught=2,
                                               catches_dropped=1, recent_matches=recent(8, r), ranks={"runs": 1})
        self.assertEqual(out.getvalue(), direct.getvalue())      # the backup IS the original code path


if __name__ == "__main__":
    unittest.main()
