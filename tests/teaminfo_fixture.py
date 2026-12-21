"""Synthetic team-profile data for renderer tests (no database, no Discord)."""
import io

from PIL import Image, ImageDraw


def png(size, color, shape="rect"):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if shape == "rect":
        draw.rectangle((0, 0, size[0] - 1, size[1] - 1), fill=color)
        draw.rectangle((size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4), fill=(255, 255, 255, 255))
    else:
        draw.ellipse((0, 0, size[0] - 1, size[1] - 1), fill=color)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def player(uid, name, *, played=True, role="", fantasy=120.0, avatar=True):
    batted = bowled = played
    return {
        "uid": uid, "name": name, "handle": name.lower(),
        "avatar_bytes": png((256, 256), (40 + uid * 9 % 200, 90, 180, 255), "round") if avatar else None,
        "role": role, "matches": 7 if played else 0,
        "runs": 90 + uid if batted else 0, "batted": batted,
        "bat_avg": 18.5 if batted else 0.0, "strike_rate": 142.3 if batted else 0.0, "hs": 41,
        "wickets": 9 if bowled else 0, "bowled": bowled, "economy": 7.4 if bowled else 0.0,
        "bowl_avg": 14.2 if bowled else None, "best": "3/21" if bowled else "—",
        "catches": 4 if played else 0, "dropped": 1 if played else 0,
        "fantasy": fantasy if played else 0.0,
    }


def team_data(*, fielding=True, method="rpwr", logo_size=(900, 300), players=14,
              name="Delhi Capitals", long_names=False, history=True, standing=True):
    names = [f"player_{i}" + ("_with_an_extremely_long_username_here" if long_names and i % 3 == 0 else "") for i in range(players)]
    roster = [player(i + 1, n, played=(i % 5 != 4), fantasy=300 - i * 11,
                     role="C" if i == 0 else ("VC" if i == 1 else "")) for i, n in enumerate(names)]
    by = lambda key: sorted([p for p in roster if p[key] > 0], key=lambda p: -p[key])
    def top(key):
        return [{"player": p, "value": p[key], "label": str(p[key])} for p in by(key)[:5]]
    sections = [
        {"title": "BATTING", "color": (255, 128, 94), "tiles": [("RUNS", "1,204"), ("AVERAGE", "21.3"), ("STRIKE RATE", "139.0")],
         "list_title": "TOP RUN SCORERS", "top": top("runs")},
        {"title": "BOWLING", "color": (156, 128, 255), "tiles": [("WICKETS", "61"), ("ECONOMY", "7.80"), ("OVERS", "92.3")],
         "list_title": "TOP WICKET TAKERS", "top": top("wickets")},
    ]
    if fielding:
        sections.append({"title": "FIELDING", "color": (62, 224, 172), "tiles": [("CATCHES", "30"), ("DROPPED", "6"), ("EFFICIENCY", "83%")],
                         "list_title": "TOP FIELDERS", "top": top("catches")})
    sections.append({"title": "FANTASY", "color": (255, 206, 90),
                     "tiles": [("POINTS", "2,874.0"), ("AVG / PLAYER", "239.5"), ("PLAYERS", "12")],
                     "list_title": "FANTASY RANKINGS", "top": top("fantasy")})
    leaders = []
    categories = [
        ("TOP RUN SCORER", (255, 128, 94), "runs", "RUNS", 8, [("AVERAGE", "18.5"), ("STRIKE RATE", "142.3")]),
        ("TOP WICKET TAKER", (156, 128, 255), "wickets", "WICKETS", 2, [("ECONOMY", "7.4"), ("BEST", "3/21")]),
    ]
    if fielding:
        categories.append(("TOP FIELDER", (62, 224, 172), "catches", "CATCHES", 3,
                           [("DROPPED", 1), ("CATCH RATE", "80.0%")]))
    categories.append(("FANTASY LEADER", (255, 206, 90), "fantasy", "POINTS", 5,
                       [("MATCHES", 7), ("RUNS", 91), ("WICKETS", 9)]))
    for label, color, key, unit, rank, stats in categories:
        best = (by(key) or [None])[0]
        leaders.append({"label": label, "color": color, "player": best, "unit": unit,
                        "rank": rank if best else None, "value": best[key] if best else 0, "stats": stats})
    stand = None
    if standing:
        stand = {"group": "Group A", "stage": "League Stage", "rank": 2, "of": 6, "won": 4, "lost": 2, "tied": 1,
                 "no_results": 1, "points": 9, "history": ["W", "L", "W", "T", "W"], "method": method,
                 "metric": {"rpwr": "1.19", "nrr": "+0.482", "tiebreak": None}[method]}
    hist = []
    if history:
        for stage, rank in (("League Stage", 2), ("Season 2 Playoffs", 1), ("Season 1 League", 5), ("Season 1 Qualifier", 3)):
            hist.append({"stage": stage, "group": "Group A", "competition": "X", "competition_label": "Season 3 Cup",
                         "rank": rank, "of": 6, "won": 4, "lost": 2, "tied": 0, "no_results": 0, "points": 8,
                         "method": method, "metric": {"rpwr": "1.05", "nrr": "-0.210", "tiebreak": None}[method],
                         "matches": [{"opp": "Mumbai Indians", "result": "W", "own": "150/6", "theirs": "120/10"},
                                     {"opp": "Punjab Kings" + (" Of The Very Long Franchise Name" if long_names else ""),
                                      "result": "L", "own": "99/9", "theirs": "101/3"}]})
    return {
        "name": name + (" The Unbelievably Long Registered Team Name" if long_names else ""),
        "guild": "Googli League", "logo": png(logo_size, (30, 120, 220, 255)), "team_color": (30, 120, 220),
        "players": roster, "captain": roster[0] if roster else None, "vice": roster[1] if len(roster) > 1 else None,
        "roster_size": players, "roster_max": 25, "standing": stand, "sections": sections, "leaders": leaders,
        "competition": "Season 3 Cup", "ranking": method, "fielding_enabled": fielding,
        "history": hist, "totals": {},
    }
