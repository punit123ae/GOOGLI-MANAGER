"""Native render contracts with the shapes used by the informational Discord commands."""

import io
import unittest
from functools import partial

from PIL import Image

from cogs import stocks_image, stocks_tools_image
from cogs.rendering import (auction_image, ballstats_image, dream_image, insights_image, match_preview_image,
                           versus_cards, versus_image, xi_image)
from cogs.statistics import awards, lb, stats
from cogs.teams import xi_engine
from cogs.tournaments import qualify

LEAGUE = "Googli Summer League"
BLUE = (100, 152, 237)
CORAL = (237, 112, 92)


def lineup(name, start, color, avatar=None, logo=None):
    profiles = [xi_engine.profile(uid, [
        {"mid": i, "runs": (uid * 7 + i * 11) % 77, "balls_faced": 21 + i,
         "runs_conceded": 20 + i * 6, "balls_bowled": 18, "wickets": (uid + i) % 4, "not_out": i == 2}
        for i in range(1, 6)
    ], uid % 12, uid % 4, lb._totals, lambda rows: stats.fantasy_raw_points(rows)[2])
        for uid in range(start, start + 16)]
    result = xi_engine.build(profiles, xi_engine.Pool(profiles), captain=start, vice=start + 1)
    people = {p["uid"]: {"name": "long_on_the_boundary_at_midnight" if p["uid"] == start else f"Player {p['uid']:02}",
                         "avatar": avatar if p["uid"] in (start, start + 4) else None}
              for p in profiles}
    return dict(result, name=name, logo=logo, color=color, guild=LEAGUE, roster=len(profiles), people=people)


def stock_samples(avatar=None):
    common = dict(guild=LEAGUE, supply=120, rows=[
        dict(rank=i, name="beast_highonlife" if i == 1 else f"Player {i:02}", ticker=f"GM{i:02}",
             left=0 if i == 6 else 120 - i * 6, avatar=avatar if i == 1 else None,
             price=23180 - i * 670, spark=[19500, 19300, 20040, 20000, 22240 - 640 * i], change=(6 - i) * 1.25)
        for i in range(1, 11)
    ], trend=3.6, sort="Price descending", count=16, page=1, pages=2)
    stock = dict(name="beast_highonlife", avatar=avatar, ticker="GM01", price=22510, base=16300, games=6,
                 change=6.2, rank=1, listed=16, left=114, supply=120, holding=None, first=1, max=12,
                 history=[17400, 19770, 18910, 21100, 21900, 22510], guild=LEAGUE,
                 factors=[("Batting", 2940), ("Bowling", 2410), ("Fielding", 1330), ("Dismissals", -470)],
                 sr=175.9, wickets=17, wpo=1.4, eco=8.6, ducks=0, catches=13, drops=5)
    return common, stock


def report_samples(avatar=None, logo=None):
    a = lineup("Kanyakumari Titans", 1, BLUE, avatar, logo)
    b = lineup("Bay City Cricket Club", 20, CORAL)
    left = {"name": "beast_highonlife", "team": a["name"], "avatar": avatar, "color": BLUE,
            "mini": [("RUNS", 495), ("WICKETS", 18)]}
    right = {"name": "long_on_the_boundary_at_midnight", "team": b["name"], "color": CORAL,
             "mini": [("RUNS", 383), ("WICKETS", 18)]}
    row = versus_image.stat_row
    groups = [
        {"title": "BATTING", "color": CORAL, "rows": [row("Runs", 495, 383), row("Average", 82.5, 51.4)]},
        {"title": "BOWLING", "color": BLUE, "rows": [row("Wickets", 18, 18), row("Economy", 10.4, 8.2)]},
        {"title": "FIELDING", "color": (79, 213, 154), "rows": [row("Caught", 13, 10), row("Dropped", 6, 4)]},
        {"title": "RECORD", "color": (222, 177, 79), "rows": [row("Matches", 6, 6), row("Wins", 5, 4)]},
    ]
    h2h = dict(a=left, b=right, groups=groups[:3], matches=[], match_total=0, guild=LEAGUE)
    teams = dict(a=dict(a, roster="16 PLAYERS"), b=dict(b, roster="16 PLAYERS"), groups=groups, guild=LEAGUE)
    match = {"a": teams["a"], "b": teams["b"], "guild": LEAGUE, "prediction": {
        "a": .57, "b": .43, "factors": [dict(label=g["title"], chance=.57, rows=g["rows"]) for g in groups]
    }}
    draft = dict(auction="Summer Cup Draft", name="beast_highonlife", theme=2, guild=LEAGUE, avatar=avatar,
                 pos="All-Rounder", prev_team="Kanyakumari Titans", lot=3, total=28, base=100000,
                 step=10000, clock="15s", methods="+b", upcoming=[dict(name="Player 07", base=80000)])
    squad = dict(draft, team="Kanyakumari Titans", captain="Captain 01", count=6, max=15, purse=1500000,
                 spent=460000, remaining=1040000, players=[dict(name=f"Player {i}", category="All-Rounder",
                 price=40000 + i * 10000, retained=i == 1) for i in range(1, 7)], categories={"All-Rounder": 6})
    market, stock = stock_samples(avatar)
    stock_a = dict(stock, spark=stock["history"], unit=2251, hold=0, rank=1)
    stock_b = dict(stock_a, name="Player 02", avatar=None, ticker="GM02", price=19910, rank=2, change=-1.4, unit=1991)
    sc = dict(a=stock_a, b=stock_b, guild=LEAGUE,
              rows=[("Runs", 495, 383, "495", "383", "hi"), ("Wickets", 18, 18, "18", "18", "hi")],
              verdict=dict(side="a", name=stock_a["name"], reason="Stronger batting figures",
                           a_score=42.2, b_score=28.9))
    games = [dict(team=a["name"], opp=b["name"], bat="70 (32)", bowl="2/36", field="1 catch", fantasy=90 - i*8)
             for i in range(5)]
    player_a = dict(left, p=a["xi"][0], uid=a["xi"][0]["uid"])
    player_b = dict(right, p=b["xi"][0], uid=b["xi"][0]["uid"])
    form = dict(who=player_a, matches=games, guild=LEAGUE)
    meta = dict(match=5, teams={"ONE": a["name"], "TWO": b["name"]}, guild=LEAGUE, result="Titans won by 1 run")
    worm = [
        dict(innings="ONE", balls=24, total=42, points=[(0, 0), (6, 10), (12, 22), (18, 31), (24, 42)], wickets=[(12, 22)]),
        dict(innings="TWO", balls=24, total=41, points=[(0, 0), (6, 14), (12, 21), (18, 28), (24, 41)], wickets=[(18, 28)], target=43),
    ]
    dream = dict(a, team_counts=[(a["name"], logo, len(a["xi"]))], players=32, teams_total=2,
                 teams={uid: {"name": a["name"], "color": BLUE} for uid in a["people"]},
                 captain=1, vice=2)
    awards_data = dict(guild=LEAGUE, pages=[[dict(color=CORAL, title="Most runs", subtitle="Season batting",
                       winner=dict(left, value=495, sub="82.50 average"), icon="star")]])
    race = dict(guild=LEAGUE, group="Group A", spots=2, table=[
        dict(name=f"Team {i}", rank=i, color=BLUE, status=("IN CONTENTION", BLUE), w=6-i, l=i, pts=12-2*i,
             left=2, chance=1-i*.15, outright=1-i*.19, tied=i*.09)
        for i in range(1, 6)
    ])

    def renderers():
        yield "draft-lot", partial(auction_image.render_lot, draft)
        yield "draft-squad", partial(auction_image.render_squad, squad)
        yield "stock-market", partial(stocks_image.render_market_png, market)
        yield "stock-profile", partial(stocks_image.render_stock_png, stock)
        yield "stock-comparison", partial(stocks_tools_image.render_compare_png, sc)
        yield "player-comparison", partial(versus_image.render_h2h_page, h2h, 0)
        yield "player-stat-comparison", partial(insights_image.render_compare_players, dict(a=player_a, b=player_b, guild=LEAGUE))
        yield "team-comparison", partial(versus_image.render_compare_page, teams, 0)
        yield "comparison-preview", partial(versus_cards.render_overview, "Player Comparison", dict(left, chips=[]),
                                            dict(right, chips=[]), [], [])
        yield "match-preview", partial(match_preview_image.render_match_preview, match)
        yield "ball-by-ball", partial(ballstats_image.render_png, "worm", worm, meta)
        yield "player-form", partial(insights_image.render_form, form)
        yield "player-scout", partial(insights_image.render_scout_player, dict(who=player_a, guild=LEAGUE))
        yield "playing-xi", partial(xi_image.render_xi_page, a, 0)
        yield "playing-xi-order", partial(xi_image.render_xi_page, a, 1)
        yield "compare-xi", partial(xi_image.render_cxi_page, a, b, 0)
        yield "dream-xi", partial(dream_image.render_dream_page, dream, 0)
        yield "season-awards", partial(awards.render_awards_page, awards_data, 0)
        yield "qualification", partial(qualify.render_qualify_page, race, 0)
        yield "qualification-empty", partial(qualify.render_qualify_page, dict(race, table=[]), 0)
    return renderers()


class InformationalImageTests(unittest.TestCase):
    def test_command_renderers_share_the_brand_rail_without_cropping_the_body(self):
        for name, render in report_samples():
            with self.subTest(name=name):
                with Image.open(io.BytesIO(render())) as image:
                    self.assertEqual(image.size, (1600, 965))
                    self.assertEqual(image.format, "PNG")
                    self.assertTrue(any(low < high for low, high in image.crop((48, 9, 88, 46)).getextrema()))
