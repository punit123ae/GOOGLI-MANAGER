"""With catches off, no graphic or win chance may still carry a fielding category."""
import unittest

from cogs.rendering import premium_image as art
from cogs.teams.compareteams import predict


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


if __name__ == "__main__":
    unittest.main()
