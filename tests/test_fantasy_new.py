import unittest
from cogs.stats import fantasy_raw_points, fantasy_per_match_points

class FantasyNewTests(unittest.TestCase):
    def test_independent_penalty(self):
        rows = [dict(balls_bowled=6,wickets=0,runs_conceded=20),dict(balls_bowled=6,wickets=1,runs_conceded=10)]
        self.assertAlmostEqual(fantasy_per_match_points(rows)[2],-8.2)
        self.assertAlmostEqual(fantasy_raw_points(rows)[2],1.8)
    def test_single_match_and_empty(self):
        row = dict(runs=50,balls_faced=20,balls_bowled=6,wickets=3,runs_conceded=10)
        self.assertEqual(fantasy_per_match_points([row]),fantasy_raw_points([row]))
        self.assertEqual(fantasy_per_match_points([]),(0,0,0))
    def test_no_mutation(self):
        rows=[dict(runs=5,balls_faced=3)]
        before=[dict(r) for r in rows]
        fantasy_per_match_points(rows)
        self.assertEqual(rows,before)
