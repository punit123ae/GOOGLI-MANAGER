import unittest
from cogs.lb import new_fantasy_ranking

class NewFantasyLeaderboardTests(unittest.TestCase):
    def test_new_formula_and_fielding(self):
        rows = {1:[dict(balls_bowled=6,wickets=0,runs_conceded=20),dict(balls_bowled=6,wickets=1,runs_conceded=10)],2:[dict(runs=1)]}
        ranking = new_fantasy_ranking(rows,{1:(2,0)})
        self.assertEqual([uid for uid,_ in ranking],[1,2])
        self.assertAlmostEqual(ranking[0][1],1.8)
        self.assertEqual(ranking[1][1],1)
    def test_ties_and_empty(self):
        self.assertEqual(new_fantasy_ranking({3:[{}],1:[{}],2:[]},{}),[(1,0),(3,0)])
