import sqlite3
import unittest
from types import SimpleNamespace as NS

from cogs import auction_image as ai

PNG = b"\x89PNG\r\n\x1a\n"
BASE = {"auction": "Test League", "guild_id": 1, "theme": 1, "currency_display": "HCG", "name": "A very long player name_12345",
        "avatar": None, "guild": "Test"}
STATS = [{"label": "Matches", "value": "815"}, {"label": "Runs", "value": "12,390"}, {"label": "Wickets", "value": "540"}, {"label": "Best", "value": "98"}]
TEAMS = [{"name": f"Team {i}", "remaining": 1000 + i, "purse": 2000} for i in range(8)]


class CardTests(unittest.TestCase):
    def test_nomination_card_renders_in_every_theme_with_and_without_extras(self):
        for theme in (1, 2, 3):
            for extra in ({}, {"stats": STATS, "teams": TEAMS}, {"pos": "Bowler", "prev_team": "RCB", "teams": TEAMS[:2]}):
                data = dict(BASE, theme=theme, lot=3, total=40, base=100000, step=10000, clock="15s", methods="+b", upcoming=[], **extra)
                self.assertTrue(ai.render_lot(data).startswith(PNG), (theme, extra))

    def test_result_cards_render(self):
        sold = dict(BASE, status="sold", team="Melbourne Stars", team_color=(60, 210, 220), team_logo=None, price=420000, base=100000,
                    bids=14, left=1230000, purse=2000000, count=6, max=15, stats=STATS)
        self.assertTrue(ai.render_result(sold).startswith(PNG))
        self.assertTrue(ai.render_result(dict(sold, retained=True)).startswith(PNG))
        self.assertTrue(ai.render_result(dict(sold, purse=None, count=15, max=15, left=0, stats=[])).startswith(PNG))
        self.assertTrue(ai.render_result(dict(BASE, status="unsold", base=100000, bids=0)).startswith(PNG))


class CareerStatsTests(unittest.TestCase):
    def test_career_tiles_come_from_imported_stats_of_this_server_only(self):
        from cogs.auction import Auction
        db = sqlite3.connect(":memory:")
        db.executescript("""CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id,competition);
            CREATE TABLE player_match_stats(source_message_id,user_id,runs,balls_faced,runs_conceded,balls_bowled,wickets,not_out);
            INSERT INTO stats_imports VALUES(1,10,'MAIN TOURNAMENT'),(2,10,'MAIN TOURNAMENT'),(3,20,'MAIN TOURNAMENT');
            INSERT INTO player_match_stats VALUES(1,5,30,20,10,12,2,0),(2,5,70,40,0,0,0,1),(3,5,999,1,0,0,9,0);""")
        fake = NS(db=db)
        tiles = {t["label"]: t["value"] for t in Auction.career_stats(fake, 10, 5)}
        self.assertEqual(tiles, {"Matches": "2", "Runs": "100", "Wickets": "2", "Best": "70"})
        self.assertEqual(Auction.career_stats(fake, 10, 777), [])
        self.assertEqual(Auction.career_stats(fake, 10, None), [])
        self.assertEqual(Auction.career_stats(NS(db=sqlite3.connect(":memory:")), 10, 5), [])   # no stats tables yet


if __name__ == "__main__":
    unittest.main()
