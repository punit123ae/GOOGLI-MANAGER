import unittest

from cogs.rendering import auction_image as ai

PNG = b"\x89PNG\r\n\x1a\n"
BASE = {"auction": "Test League", "guild_id": 1, "theme": 1, "currency_display": "HCG", "name": "A very long player name_12345",
        "avatar": None, "guild": "Test"}


class CardTests(unittest.TestCase):
    def test_nomination_card_renders_in_every_theme_with_and_without_extras(self):
        for theme in (1, 2, 3):
            for extra in ({}, {"pos": "Bowler", "prev_team": "RCB", "upcoming": [{"name": "Next Player", "base": 1}] * 6}, {"pos": "Allrounder"}):
                data = dict(BASE, theme=theme, lot=3, total=40, base=100000, step=10000, clock="15s", methods="+b", **dict({"upcoming": []}, **extra))
                self.assertTrue(ai.render_lot(data).startswith(PNG), (theme, extra))

    def test_result_cards_render(self):
        sold = dict(BASE, status="sold", team="Melbourne Stars", team_color=(60, 210, 220), team_logo=None, price=420000, base=100000,
                    bids=14, left=1230000, count=6, max=15)
        self.assertTrue(ai.render_result(sold).startswith(PNG))
        self.assertTrue(ai.render_result(dict(sold, retained=True)).startswith(PNG))
        self.assertTrue(ai.render_result(dict(sold, purse=None, count=15, max=15, left=0)).startswith(PNG))
        self.assertTrue(ai.render_result(dict(BASE, status="unsold", base=100000, bids=0)).startswith(PNG))


if __name__ == "__main__":
    unittest.main()
