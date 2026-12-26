import sqlite3
import unittest
from types import SimpleNamespace as NS

from cogs.rendering import stats_design6
from cogs.statistics import awards, lb, stats, strengths
from cogs.statistics.insights import Insights
from cogs.statistics.player_ratings import rate_player
from cogs.teams.compareteams import CompareTeams
from cogs.teams.xi import PlayingXI
from cogs.teams.xi_engine import Pool, profile, rate
from cogs.tournaments import comp_settings, competitions
from tests.stats6_fixture import member


def records(count, *, runs=0, faced=0, wickets=0, conceded=0, bowled=0):
    return [dict(mid=i, runs=runs, balls_faced=faced, not_out=0, wickets=wickets,
                 runs_conceded=conceded, balls_bowled=bowled) for i in range(count)]


class RatingTests(unittest.TestCase):
    def test_specialists_and_all_rounder(self):
        bat = rate_player(records(15, runs=52, faced=24))
        bowl = rate_player(records(15, wickets=2, conceded=23, bowled=12))
        both = rate_player(records(15, runs=52, faced=24, wickets=2, conceded=23, bowled=12))
        self.assertEqual((bat.role, bowl.role, both.role), ("BATTER", "BOWLER", "ALL-ROUNDER"))
        self.assertEqual(bat.batting, both.batting)
        self.assertEqual(bowl.bowling, both.bowling)
        self.assertIsNone(bat.bowling)
        self.assertIsNone(bowl.batting)
        self.assertGreater(both.overall, 65)

    def test_sample_size_and_consistency(self):
        single = rate_player(records(1, runs=140, faced=36))
        regular = rate_player(records(15, runs=52, faced=24))
        weak = rate_player(records(15, runs=4, faced=12))
        uneven = rate_player(records(7, runs=104, faced=24) + records(7, faced=24))
        steady = rate_player(records(14, runs=52, faced=24))
        self.assertLessEqual(single.overall, 54)
        self.assertLess(weak.overall, single.overall)
        self.assertGreater(regular.overall, single.overall)
        self.assertGreater(steady.batting, uneven.batting)

    def test_no_evidence_and_fielding_toggle(self):
        empty = rate_player([])
        no_opportunities = rate_player(records(2))
        field_only = rate_player([], 8, 2)
        self.assertIsNone(empty.overall)
        self.assertEqual(empty, no_opportunities)
        self.assertEqual(field_only.role, "FIELDER")
        self.assertEqual(field_only.overall, field_only.fielding)
        self.assertIsNone(rate_player(records(8), 8, 2, fielding_enabled=False).overall)
        data = records(20, runs=73, faced=32)
        yes = rate_player(data, 0, 12)
        no = rate_player(data, 0, 12, fielding_enabled=False)
        self.assertIsNone(no.fielding)
        self.assertEqual(no.overall, no.batting)
        self.assertLess(yes.overall, no.overall)

    def test_xi_rating_does_not_depend_on_comparison_pool(self):
        def raw(uid, rows):
            return profile(uid, rows, 9, 3, lb._totals, lambda rs: stats.fantasy_raw_points(rs)[2])
        p = raw(3, records(10, runs=48, faced=25))
        weak = raw(4, records(10, runs=2, faced=25))
        strong = raw(5, records(10, runs=90, faced=25))
        for population in ([weak], [strong]):
            official = rate(dict(p), Pool(population))
            self.assertEqual((official["bat"], official["bowl"], official["field"], official["value"]),
                             (p["rating"].batting, None, p["rating"].fielding, p["rating"].overall))

    def test_lineup_awards_and_strengths_use_official_skill_scores(self):
        from cogs.teams.xi_engine import build

        matches = {uid: records(3, runs=21 + uid * 4, faced=18, wickets=uid % 3, conceded=21, bowled=12)
                   for uid in range(1, 8)}
        fantasy = lambda rows: stats.fantasy_raw_points(rows)[2]
        evidence = {uid: (uid, 2) for uid in matches}
        for enabled in (True, False):
            ratings = {uid: rate_player(data, *evidence[uid], fielding_enabled=enabled) for uid, data in matches.items()}
            people = [profile(uid, data, *evidence[uid], lb._totals, fantasy, fielding=enabled)
                      for uid, data in matches.items()]
            pool = Pool(people)
            lineup = build(people, pool)
            self.assertEqual({p["uid"]: p["rating"] for p in lineup["xi"]}, ratings)
            award = awards.compute_awards({"players": matches, "fielding_players": evidence,
                                           "fielding_enabled": enabled}, lb._totals, fantasy)["rising"]
            self.assertEqual(award["value"], str(ratings[award["uid"]].overall))
            data = {p["uid"]: strengths.player_numbers(p) for p in people}
            report = strengths.player_scout(data, 1, enabled)
            self.assertEqual(report["role"], ratings[1].role)
            self.assertEqual([g["rating"] for g in report["grades"]],
                             [ratings[1].batting, ratings[1].bowling] + ([ratings[1].fielding] if enabled else []))

    def test_real_player_queries_match_stats_xi_and_insights_across_scopes(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE stats_imports(source_message_id PRIMARY KEY, guild_id, competition, imported_at);
            CREATE TABLE player_match_stats(source_message_id,user_id,runs,balls_faced,not_out,wickets,balls_bowled,runs_conceded);
            CREATE TABLE match_teams(source_message_id,user_id,team_name);
            CREATE TABLE player_match_fielding(source_message_id,user_id,catches_taken,catches_dropped);
            CREATE TABLE fielding_stats(guild_id,user_id,catches_caught,catches_dropped);
            INSERT INTO stats_imports VALUES(1,1,'MAIN TOURNAMENT',1),(2,2,'MAIN TOURNAMENT',2),(3,1,'CUP',3);
            INSERT INTO player_match_stats VALUES(1,7,34,17,0,2,12,22),(2,7,90,22,0,8,24,17),(3,7,3,20,0,0,0,0);
            INSERT INTO fielding_stats VALUES(1,7,7,2),(2,7,80,0);
        """)
        for guild, key in ((1, competitions.MAIN), (2, competitions.MAIN), (1, "CUP")):
            comp_settings.confirm(db, guild, key, ranking="nrr", fielding_enabled=key != "CUP")
        core = NS(db=db)
        bot = NS(db=db, get_cog=lambda name: cogs.get(name))
        compare = CompareTeams(bot)
        xi = PlayingXI(bot)
        cogs = {"TeamRegistration": core, "CompareTeams": compare, "PlayingXI": xi}
        scout = Insights(bot)
        cog = object.__new__(stats.Stats)
        cog.db = db
        rows = cog.get_player_rows(1, 7)
        c, d, pts = cog.get_fielding_stats(1, 7)
        from_stats = stats_design6.collect(member(), rows, fielding_points=pts, catches_caught=c, catches_dropped=d)["ratings"]
        index = compare._guild_rows(1)
        p = profile(7, index["players"][7], *index["fielding_players"][7], lb._totals, lambda rs: stats.fantasy_raw_points(rs)[2])
        lineup = rate(p, xi._pool(1, index))
        self.assertEqual(from_stats, lineup["rating"])
        self.assertEqual(from_stats, scout.rated_all(1)[7]["rating"])
        self.assertNotEqual(from_stats, scout.rated_all(2)[7]["rating"])
        cup = stats_design6.collect(member(), cog.get_player_rows(1, 7, "CUP"), fielding_enabled=False)["ratings"]
        self.assertIsNone(cup.fielding)
        self.assertNotEqual(cup, from_stats)
        db.execute("UPDATE fielding_stats SET catches_dropped=25 WHERE guild_id=1")
        self.assertNotEqual(scout.rated_all(1)[7]["rating"], from_stats)
