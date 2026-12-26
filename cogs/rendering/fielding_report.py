"""Image reports for the three +fdstats views."""

from functools import lru_cache

from PIL import ImageDraw

from cogs.rendering import premium_image as art
from cogs.rendering import teaminfo_image as ti

W, H = 1600, 900
MINT, DROP = art.FIELD, (255, 145, 148)
SERVER = (41, 174, 153)
TRACK = (45, 59, 76)
BASE = (12, 19, 33)


@lru_cache(maxsize=3)
def _background(accent):
    color = art.mix(ti._backdrop_color(accent), ti._visible_accent(accent), .24)
    image = art.gradient((W, H), [art.mix(BASE, color, .21), BASE, (8, 13, 24)])
    art.spot(image, (209, 134), (1400, 790), art.mix(BASE, color, .59), .74)
    art.spot(image, (1340, 770), (1350, 780), art.mix(BASE, color, .45), .56)
    return image


def _panel(image, box, accent, *, featured=False, rank=None):
    edge = art.mix((37, 58, 79), ti._visible_accent(accent), .38 if featured else .26)
    layer = art.surface(box, edge, featured=featured)
    art.spot(layer, (0, 0), (box[2], box[3] + 120), edge, .25 if featured else .11)
    if rank is not None:
        art.watermark(layer, f"{rank:02}", accent, size=155, position=(box[2] - 21, 5), depth=.22)
    art.place_surface(image, box, layer)


def _rate(caught, dropped, efficiency):
    return f"{efficiency:.1f}%" if caught + dropped else "—"


def _count(value, chances):
    return value if chances else "—"


def _measure(draw, x, y, label, value, width, *, color=art.WHITE, size=62):
    art.put(draw, (x, y), value, size, color, "lt", "heavy", width=width, minimum=27)
    art.caption(draw, (x + 2, y + size + 6), label, 19, art.MUTED, width=width)


def _gauge(image, draw, x, y, caught, dropped, efficiency):
    size = 142
    ring = ti._donut(size, efficiency / 100, MINT, TRACK, 8)
    image.paste(ring, (x - size // 2, y - size // 2), ring)
    art.put(draw, (x, y - 8), _rate(caught, dropped, efficiency), 39, art.WHITE, "mm", "heavy", width=120)
    art.caption(draw, (x, y + 23), "CATCH RATE", 14, art.MUTED, "mm")


def _heading(draw, x, y, eyebrow, title, accent, width):
    art.caption(draw, (x, y), eyebrow, 18, art.mix(ti._visible_accent(accent), art.WHITE, .28), width=width)
    art.put(draw, (x - 2, y + 35), title, 45, art.WHITE, "lt", "heavy", width=width, minimum=26)


def _stack(draw, x, y, width, parts, scale):
    draw.rounded_rectangle((x, y, x + width, y + 7), radius=3, fill=TRACK)
    offset = x
    total = 0
    for value, tone in parts:
        total += value
        end = x + round(width * total / scale)
        if end > offset:
            draw.rectangle((offset, y, end - 1, y + 7), fill=tone)
        offset = end


def _player(image, data, accent):
    d = ImageDraw.Draw(image)
    caught, dropped = data["caught"], data["dropped"]
    chances = caught + dropped
    _panel(image, (52, 84, 1496, 200), accent, featured=True)
    art.avatar(image, (145, 184), 125, data["name"], accent, data.get("avatar"))
    art.caption(d, (234, 115), data.get("team") or "NO REGISTERED TEAM", 21, art.MUTED, width=590)
    art.put(d, (230, 148), data["name"], 53, art.WHITE, "lt", "heavy", width=580, minimum=26)
    placement = data.get("placement")
    if placement:
        art.caption(d, (235, 219), f"TEAM RANK  #{placement[0]}  /  {placement[1]}", 19, MINT)
    elif data.get("team"):
        art.caption(d, (235, 219), f"Team rank requires {data['min_chances']} chances", 19, art.DIM)
    _gauge(image, d, 925, 183, caught, dropped, data["efficiency"])
    for x, label, value, tone in ((1045, "CAUGHT", caught, MINT), (1203, "DROPS", dropped, DROP),
                                  (1361, "CHANCES", chances, art.WHITE)):
        _measure(d, x, 138, label, _count(value, chances), 142, color=tone)

    _panel(image, (52, 310, 1496, 543), accent)
    _heading(d, 87, 349, "MATCH BY MATCH", "Recent fielding", accent, 382)
    recent = data["recent"]
    if not recent:
        art.put(d, (89, 478), "No recent match records", 33, art.WHITE, "lt", "heavy")
        art.caption(d, (90, 533), "This player has no imported fielding results in this competition.", 24)
    else:
        taken, drops, efficiency = data["recent_totals"]
        _measure(d, 85, 475, "RECENT CATCH RATE", _rate(taken, drops, efficiency), 347, color=MINT, size=75)
        art.caption(d, (90, 600), f"{taken} caught   •   {drops} dropped", 24, art.WHITE)
        art.caption(d, (90, 639), f"Last {len(recent)} imported {'match' if len(recent) == 1 else 'matches'}",
                    21, art.DIM)
        _recent_chart(d, recent)
    tracked, cost = data["drop_cost"]
    if tracked:
        _measure(d, 89, 719, f"HISTORICAL DROP COST  /  {tracked} TRACKED", f"{cost} runs", 363,
                 color=DROP, size=37)


def _recent_chart(draw, recent):
    x, w, baseline = 491, 1013, 677
    draw.line((x - 31, 358, x - 31, 802), fill=(61, 76, 98))
    for lx, label, color in ((x, "CATCHES", MINT), (x + 153, "DROPS", DROP)):
        draw.rounded_rectangle((lx, 365, lx + 11, 376), radius=3, fill=color)
        art.caption(draw, (lx + 21, 361), label, 18, art.MUTED)
    art.caption(draw, (x + w, 361), "OLDEST TO NEWEST", 18, art.DIM, "rt")
    for y in (baseline - 164, baseline - 82, baseline):
        draw.line((x, y, x + w, y), fill=(55, 68, 88), width=1)

    step = min(232, w // len(recent))
    start = x + (w - step * len(recent)) // 2
    peak = max((r["caught"] + r["dropped"] for r in recent), default=0) or 1
    has_opportunities = any(r.get("opportunities") is not None for r in recent)
    for i, match in enumerate(reversed(recent)):
        cx = start + i * step + step // 2
        taken, drops = match["caught"], match["dropped"]
        height = round(164 * (taken + drops) / peak)
        end = baseline - height
        split = baseline - round(164 * taken / peak)
        if taken and split < baseline:
            draw.rectangle((cx - 23, split, cx + 23, baseline - 1), fill=MINT)
        if drops and end < split:
            draw.rectangle((cx - 23, end, cx + 23, split - 1), fill=DROP)
        art.put(draw, (cx, end - 14), f"{taken} C  /  {drops} D", 22, art.WHITE, "mb", "heavy",
                width=step - 18)
        art.put(draw, (cx, 706), match.get("opponent") or "Match report", 24, art.WHITE,
                "mt", "heavy", width=step - 17)
        art.caption(draw, (cx, 746), f"Imported {match['date']}", 18, art.DIM, "mt", width=step - 14)
        if has_opportunities:
            opps = match.get("opportunities")
            art.caption(draw, (cx, 786), f"{opps} recorded opps" if opps is not None else "—",
                        18, art.MUTED, "mt", width=step - 14)


def _team(image, data, accent):
    d = ImageDraw.Draw(image)
    team, name = data.get("team"), data["name"]
    _panel(image, (52, 84, 1496, 161), accent, featured=True)
    art.avatar(image, (126, 165), 88, name, accent, data.get("avatar"))
    _heading(d, 198, 115, name, team or "Player fielding comparison", accent, 770)
    if team and data.get("team_efficiency") is not None:
        art.caption(d, (1076, 119), "ROSTER TOTALS", 17, art.MUTED)
        for x, label, value, tone in ((1074, "CAUGHT", data["team_caught"], MINT),
                                       (1224, "DROPS", data["team_dropped"], DROP),
                                       (1353, "CHANCES", data["team_caught"] + data["team_dropped"], art.WHITE)):
            _measure(d, x, 149, label, value, 130, color=tone, size=35)

    caught, dropped = data["caught"], data["dropped"]
    chances = caught + dropped
    if not team:
        _panel(image, (52, 275, 1496, 340), accent)
        _heading(d, 86, 312, "PLAYER RECORD", "No approved team on record", accent, 1300)
        art.caption(d, (87, 421), "Team comparisons use the approved roster.", 24)
        for x, label, value, color in ((85, "CAUGHT", _count(caught, chances), MINT),
                                       (395, "DROPS", _count(dropped, chances), DROP),
                                       (707, "CATCH RATE", _rate(caught, dropped, data["efficiency"]), art.WHITE)):
            _measure(d, x, 493, label, value, 255, color=color, size=55)
        return

    placement = data.get("placement")
    _panel(image, (52, 271, 850, 582), accent)
    _panel(image, (926, 271, 622, 582), accent, featured=True, rank=placement[0] if placement else None)
    art.put(d, (83, 307), "Ranked fielders", 38, art.WHITE, "lt", "heavy")
    leaders = data["leaders"]
    if leaders:
        for x, label in ((625, "CAUGHT"), (726, "DROPS"), (869, "CATCH RATE")):
            art.caption(d, (x, 376), label, 17, art.MUTED, "rt")
        for i, row in enumerate(leaders):
            cy = 433 + i * 77
            if row["me"]:
                d.rounded_rectangle((74, cy - 31, 882, cy + 31), radius=12, fill=(47, 63, 82))
                d.rounded_rectangle((75, cy - 17, 78, cy + 17), radius=1, fill=ti._visible_accent(accent))
            art.put(d, (88, cy), f"{row['rank']:02}", 29, MINT if row["me"] else art.DIM, "lm", "heavy",
                    width=54)
            art.avatar(image, (162, cy), 48, row["name"], accent, row.get("avatar"))
            art.put(d, (207, cy), row["name"], 28, art.WHITE, "lm", "heavy", width=317, minimum=17)
            for x, value, tone in ((625, row["caught"], MINT), (726, row["dropped"], DROP),
                                   (869, _rate(row["caught"], row["dropped"], row["efficiency"]), art.WHITE)):
                art.put(d, (x, cy), value, 30, tone, "rm", "heavy", width=122)
    else:
        art.caption(d, (84, 406), "No fielders on this roster qualify for a rank.", 24, width=777)
    art.caption(d, (85, 818), f"Catches first, then efficiency   •   {data['min_chances']}+ chances to qualify",
                18, art.DIM, width=785)

    art.caption(d, (960, 307), "PLAYER VS TEAM", 19, art.MUTED)
    if placement:
        art.put(d, (956, 352), f"#{placement[0]}", 69, MINT, face="heavy")
        art.caption(d, (961, 432), f"OF {placement[1]} RANKED ON THE TEAM", 18, art.MUTED)
    else:
        art.put(d, (957, 359), "Unranked", 56, art.WHITE, face="heavy")
        art.caption(d, (961, 432), f"{data['min_chances']} recorded chances needed", 20, art.MUTED)
    share = data.get("share")
    if share is not None:
        art.put(d, (1513, 495), f"{share:.1f}% of team catches", 21, MINT, "rt", "heavy", width=539)
    if data.get("team_efficiency") is None:
        art.caption(d, (961, 544), "No catch attempts recorded for this roster.", 22, width=552)
        return
    _compare(d, 960, 541, "CATCH EFFICIENCY", data["efficiency"] if chances else None, data["team_efficiency"],
             ti._visible_accent(accent), percent=True)
    _compare(d, 960, 693, "CATCHES VS AVERAGE PER ACTIVE FIELDER", caught if chances else None, data["average"],
             ti._visible_accent(accent))


def _compare(draw, x, y, title, player, team, accent, *, percent=False):
    art.caption(draw, (x, y), title, 18, art.WHITE, width=550)
    scale = 100 if percent else max(player or 0, team, 1)
    for i, (label, value, tone) in enumerate((("Player", player, MINT), ("Team", team, accent))):
        cy = y + 48 + i * 44
        art.caption(draw, (x + 1, cy), label, 21, art.MUTED, "lm")
        _stack(draw, x + 99, cy - 4, 315, ((value or 0, tone),), scale)
        formatted = "—" if value is None else f"{value:.1f}%" if percent else f"{value:.1f}".removesuffix(".0")
        art.put(draw, (x + 551, cy), formatted, 29, tone, "rm", "heavy", width=123)


def _overview(image, data, accent):
    d = ImageDraw.Draw(image)
    caught, dropped = data["caught"], data["dropped"]
    chances = caught + dropped
    _panel(image, (52, 84, 1496, 253), accent, featured=True)
    _heading(d, 87, 120, "COMPETITION FIELDING", data["guild"], accent, 946)
    for x, label, value, tone in ((85, "CAUGHT", caught, MINT), (302, "DROPS", dropped, DROP),
                                  (519, "CHANCES", chances, art.WHITE), (766, "ACTIVE FIELDERS", data["tracked"], art.WHITE)):
        _measure(d, x, 213, label, _count(value, chances), 198, size=54, color=tone)
    _stack(d, 1072, 209, 166, ((caught, MINT), (dropped, DROP)), chances or 1)
    art.caption(d, (1072, 231), "CATCH OUTCOMES", 17, art.MUTED)
    _gauge(image, d, 1399, 211, caught, dropped, data["efficiency"])

    _panel(image, (52, 364, 1496, 486), accent)
    art.put(d, (85, 401), "Leading catchers", 40, art.WHITE, "lt", "heavy")
    leaders = data["leaders"]
    if not leaders:
        art.caption(d, (87, 486), "No catches recorded in this competition.", 24)
        return
    for x, label, anchor in ((656, "ATTEMPT VOLUME", "lt"), (1156, "CAUGHT", "rt"),
                              (1308, "DROPS", "rt"), (1506, "CATCH RATE", "rt")):
        art.caption(d, (x, 479), label, 18, art.MUTED, anchor)
    scale = max(row["caught"] + row["dropped"] for row in leaders)
    for i, row in enumerate(leaders):
        cy = 549 + i * 110
        if i:
            d.line((85, cy - 56, 1506, cy - 56), fill=(58, 78, 91))
        art.put(d, (87, cy), f"{row['rank']:02}", 45, art.mix(MINT, art.WHITE, .23), "lm", "heavy", width=83)
        art.avatar(image, (207, cy), 66, row["name"], row.get("team_color") or accent, row.get("avatar"))
        team = row.get("team")
        art.put(d, (261, cy - 11 if team else cy), row["name"], 31, art.WHITE, "lm", "heavy", width=363,
                minimum=18)
        if team:
            art.caption(d, (262, cy + 22), team, 19, art.MUTED, "lm", width=363)
        c, dr = row["caught"], row["dropped"]
        _stack(d, 656, cy - 4, 339, ((c, MINT), (dr, DROP)), scale)
        for x, value, tone in ((1156, c, MINT), (1308, dr, DROP),
                               (1506, _rate(c, dr, row["efficiency"]), art.WHITE)):
            art.put(d, (x, cy), value, 38, tone, "rm", "heavy", width=161)


def render_report(page, data):
    title, draw_page = {"player": ("PLAYER FIELDING", _player), "team": ("TEAM COMPARISON", _team),
                        "overview": ("SERVER FIELDING", _overview)}[page]
    accent = SERVER if page == "overview" else data.get("team_color") or art.SLATE
    image = _background(accent).copy()
    art.header(image, title, data["competition"], accent)
    draw_page(image, data, accent)
    return art.png(image)
