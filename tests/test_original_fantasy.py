import unittest
from cogs.statistics.stats import fantasy_raw_points, Stats
from cogs.statistics.lb import LeaderboardCog

class OriginalFantasyTests(unittest.TestCase):
    def test_original_penalty(self):
        rows = [dict(balls_bowled=6,wickets=0,runs_conceded=20),dict(balls_bowled=6,wickets=1,runs_conceded=10)]
        self.assertAlmostEqual(fantasy_raw_points(rows)[2],1.8)
    def test_removed_commands(self):
        names = {cmd.name for cls in (Stats, LeaderboardCog) for cmd in cls.__cog_commands__}
        self.assertTrue({"as", "stats", "lb", "testlb"} <= names)
        self.assertFalse({"fantasynew", "fantasylb"} & names)
