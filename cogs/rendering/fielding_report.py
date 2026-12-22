"""Fielding reports for the three named +fdstats views."""

from PIL import ImageDraw

from cogs.rendering import premium_image as art

W, H = 1600, 900
MINT, DROP = art.FIELD, (255, 144, 139)
EDGE = art.mix(art.INK, MINT, .47)
TRACK = (32, 47, 54)
ASSIST = (130, 166, 194)


def _rate(caught, dropped, pct):
    return f"{pct:.2f}%" if caught + dropped else "—"


def _panel(image, box, *, featured=False):
    edge = art.mix(EDGE, MINT, .27) if featured else EDGE
    art.place_surface(image, box, art.surface(box, edge, featured=featured))


def _measure(draw, x, y, label, value, width, *, size=47, color=art.WHITE):
    art.caption(draw, (x, y), label, 17, art.MUTED, width=width)
    art.put(draw, (x, y + 28), value, size, color, "lt", "heavy", width=width, minimum=23)


def _bar(draw, x, y, w, h, parts, scale):
    """Stack recorded counts on a shared scale; an empty count stays an empty track."""
    draw.rounded_rectangle((x, y, x + w, y + h), radius=h // 2, fill=TRACK)
    if not scale:
        return
    used = 0
    for value, color in parts:
        start = x + round(w * used / scale)
        used += value
        end = x + round(w * used / scale)
        if end > start:
            draw.rectangle((start, y, end - 1, y + h), fill=color)


def _player(image, data):
    name, team = data["name"], data.get("team")
    art.avatar(image, (104, 148), 96, name, data.get("team_color") or MINT, data.get("avatar"))
    d = ImageDraw.Draw(image)
    art.put(d, (177, 106 if team else 129), name, 60, art.WHITE, "lt", "heavy", width=1335, minimum=27)
    if team:
        art.caption(d, (180, 177), team, 23, art.MUTED, width=1300)

    caught, dropped = data["caught"], data["dropped"]
    chances = caught + dropped
    recent = data["recent"]
    tracked, cost = data["drop_cost"]
    _panel(image, (48, 232, 456, 614 if recent or tracked else 470), featured=True)
    rate = _rate(caught, dropped, data["efficiency"])
    art.caption(d, (80, 268), "CATCH EFFICIENCY", 21, art.mix(MINT, art.WHITE, .27))
    art.put(d, (74, 317), rate, 103, art.WHITE, "lt", "heavy", width=387, minimum=56)
    _bar(d, 80, 430, 391, 13, ((caught, MINT), (dropped, DROP)), chances)
    for x, label, value, color in ((80, "CAUGHT", caught, MINT), (215, "DROPPED", dropped, DROP),
                                   (350, "CHANCES", chances, art.WHITE)):
        _measure(d, x, 495, label, value, 117, size=45, color=color)
    if recent or tracked:
        d.line((80, 621, 471, 621), fill=art.mix(art.INK, MINT, .25))
    if recent:
        taken, drops, eff = data["recent_totals"]
        width = 183 if tracked else 383
        _measure(d, 80, 651, "RECENT CATCH RATE", _rate(taken, drops, eff), width,
                 size=44 if tracked else 57, color=MINT)
        art.caption(d, (80, 746), f"Last {len(recent)} recorded {'match' if len(recent) == 1 else 'matches'}",
                    20, art.MUTED, width=width)
    if tracked:
        x, width = (279, 192) if recent else (80, 383)
        _measure(d, x, 651, "RUNS COST BY DROPS", cost, width, size=44 if recent else 57, color=DROP)
        art.caption(d, (x, 746), f"{tracked} tracked {'drop' if tracked == 1 else 'drops'}",
                    20, art.MUTED, width=width)
    elif not recent and not chances:
        art.caption(d, (80, 626), "No catch attempts recorded.", 23, art.MUTED, width=383)

    _panel(image, (529, 232, 1023, 614 if recent else 230))
    art.put(d, (562, 264), "Recent matches", 39, art.WHITE, "lt", "heavy")
    if not recent:
        art.caption(d, (562, 337), "No match records yet.", 24)
        return

    top, step = 354, 75
    for x, label, color, anchor in ((562, "OPPONENT OR DATE", art.MUTED, "lt"),
                                     (958, "ATTEMPTS", art.MUTED, "lt"), (1265, "CAUGHT", MINT, "rt"),
                                     (1385, "DROPPED", DROP, "rt"), (1517, "CHANCES", art.MUTED, "rt")):
        art.caption(d, (x, 326), label, 17, color, anchor)
    scale = max(match["chances"] for match in recent)
    for i, match in enumerate(recent):
        y = top + step * i
        d.line((561, y, 1519, y), fill=art.mix(art.INK, MINT, .19))
        opponent = match.get("opponent")
        date = match["date"]
        art.put(d, (562, y + (25 if opponent else 37)), opponent or date, 27, art.WHITE, "lm", "heavy",
                width=372, minimum=18)
        if opponent:
            art.caption(d, (562, y + 48), date, 17, art.MUTED, "lm", width=372)
        taken, drops, chances = match["caught"], match["dropped"], match["chances"]
        parts = ((taken, MINT), (drops, DROP), (chances - taken - drops, ASSIST))
        _bar(d, 958, y + 32, 198, 10, parts, scale)
        for x, value, color in ((1265, taken, MINT), (1385, drops, DROP), (1517, chances, art.WHITE)):
            art.put(d, (x, y + 38), value, 31, color, "rm", "heavy", width=103)
    taken, drops, _ = data["recent_totals"]
    y = top + step * len(recent)
    d.line((561, y, 1519, y), fill=art.mix(art.INK, MINT, .30))
    art.put(d, (562, y + 23), f"LAST {len(recent)}", 21, art.WHITE, "lt", "heavy")
    art.put(d, (726, y + 23), f"{taken} caught  ·  {drops} dropped", 20, art.MUTED, width=773)


def _compare(draw, x, y, heading, yours, team, *, pct):
    maximum = 100 if pct else max(yours, team)
    art.caption(draw, (x, y), heading, 17, art.mix(MINT, art.WHITE, .23))
    for offset, (label, value, color) in enumerate((("Player", yours, MINT), ("Team", team, ASSIST))):
        yy = y + 36 + offset * 43
        art.put(draw, (x, yy), label, 20, art.MUTED, "lm")
        _bar(draw, x + 82, yy - 4, 260, 9, ((value, color),), maximum)
        val = f"{value:.2f}%" if pct else f"{value:.2f}".rstrip("0").rstrip(".")
        art.put(draw, (x + 490, yy), val, 30, art.WHITE, "rm", "heavy", width=132)


def _team(image, data):
    d = ImageDraw.Draw(image)
    art.put(d, (48, 91), "Team comparison", 56, art.WHITE, "lt", "heavy")
    if data.get("team"):
        art.caption(d, (49, 164), data["team"], 25, art.MUTED, width=885)
    art.avatar(image, (1122, 130), 62, data["name"], data.get("team_color") or MINT, data.get("avatar"))
    art.put(d, (1168, 130), data["name"], 29, art.WHITE, "lm", "heavy", width=380, minimum=20)

    left_w, top = 896, 218
    _panel(image, (48, top, left_w, 625))
    _panel(image, (968, top, 584, 625), featured=True)
    art.put(d, (80, 250), "Ranked fielders", 37, art.WHITE, "lt", "heavy")
    leaders = data["leaders"]
    if leaders:
        for x, label, anchor in ((81, "RANK", "lt"), (212, "PLAYER", "lt"), (724, "CAUGHT", "rt"),
                                  (915, "CATCH RATE", "rt")):
            art.caption(d, (x, 320), label, 17, art.MUTED, anchor)
        for i, row in enumerate(leaders):
            y = 353 + i * 82
            if row["me"]:
                d.rounded_rectangle((75, y + 5, 920, y + 77), radius=10,
                                    fill=art.mix((20, 30, 39), MINT, .11))
                d.line((76, y + 18, 76, y + 64), fill=MINT, width=2)
            else:
                d.line((78, y, 916, y), fill=art.mix(art.INK, MINT, .21))
            cy = y + 41
            art.put(d, (92, cy), f"{row['rank']:02}", 30, MINT if row["me"] else art.MUTED,
                    "lm", "heavy", width=59)
            art.avatar(image, (165, cy), 44, row["name"], EDGE, row.get("avatar"))
            art.put(d, (211, cy), row["name"], 30, art.WHITE, "lm", "heavy", width=456, minimum=19)
            art.put(d, (724, cy), row["caught"], 37, MINT, "rm", "heavy", width=141)
            art.put(d, (915, cy), _rate(row["caught"], row["dropped"], row["efficiency"]),
                    30, art.WHITE, "rm", "heavy", width=177)
        art.caption(d, (80, 789), f"Ranked by catches, then efficiency and chances. {data['min_chances']}+ chances to qualify.",
                    18, art.MUTED, width=840)
    else:
        reason = "No fielding records qualify for a team rank." if data.get("team") else "No approved team on record."
        art.caption(d, (81, 321), reason, 23, art.MUTED, width=822)

    placement = data.get("placement")
    if placement:
        rank, count = placement
        art.caption(d, (999, 251), "PLAYER PLACEMENT", 17, art.mix(MINT, art.WHITE, .30))
        art.put(d, (996, 286), f"#{rank}", 80, MINT, "lt", "heavy", width=244)
        art.caption(d, (1223, 327), f"OF {count} RANKED", 23, art.MUTED, "lm", width=294)
    elif data.get("team"):
        art.put(d, (999, 258), "Unranked", 40, art.WHITE, "lt", "heavy")
        art.caption(d, (999, 318), f"{data['min_chances']} catch chances are needed to qualify.", 21,
                    art.MUTED, width=505)
    else:
        art.put(d, (999, 258), "Player totals", 40, art.WHITE, "lt", "heavy")
    caught, dropped = data["caught"], data["dropped"]
    third_label, third_value = (("SHARE OF TEAM", f"{data['share']:.2f}%") if placement
                                else ("CATCH RATE", _rate(caught, dropped, data["efficiency"])))
    for x, label, value, color in ((999, "CAUGHT", caught, MINT), (1169, "DROPPED", dropped, DROP),
                                   (1339, third_label, third_value, art.WHITE)):
        _measure(d, x, 399, label, value, 159, size=39, color=color)

    if placement:
        d.line((999, 491, 1519, 491), fill=art.mix(art.INK, MINT, .24))
        _compare(d, 999, 522, "CATCH EFFICIENCY", data["efficiency"], data["team_efficiency"], pct=True)
        _compare(d, 999, 671, "CATCHES VS TEAM AVG / FIELDER", caught, data["average"], pct=False)


def _overview(image, data):
    d = ImageDraw.Draw(image)
    art.put(d, (48, 88), "Server fielding overview", 55, art.WHITE, "lt", "heavy", width=1495)
    art.caption(d, (49, 159), data["guild"], 24, art.MUTED, width=1495)
    _panel(image, (48, 214, 1504, 284), featured=True)
    caught, dropped = data["caught"], data["dropped"]
    rate = _rate(caught, dropped, data["efficiency"])
    _measure(d, 83, 255, "CATCH EFFICIENCY", rate, 482, size=93, color=MINT)
    _bar(d, 84, 399, 444, 15, ((caught, MINT), (dropped, DROP)), caught + dropped)
    d.line((573, 258, 573, 453), fill=art.mix(art.INK, MINT, .31))
    for x, label, value, tone in ((642, "CATCHES CAUGHT", caught, MINT), (947, "CATCHES DROPPED", dropped, DROP),
                                  (1252, "PLAYERS TRACKED", data["tracked"], art.WHITE)):
        _measure(d, x, 302, label, value, 262, size=72, color=tone)

    art.put(d, (48, 535), "Leading catchers", 40, art.WHITE, "lt", "heavy")
    leaders = data["leaders"]
    if not leaders:
        art.caption(d, (49, 606), "No catches recorded in this competition.", 25)
        return
    peak = leaders[0]["caught"]
    for i, row in enumerate(leaders):
        x = 48 + i * 509
        _panel(image, (x, 608, 486, 227))
        art.caption(d, (x + 25, 631), f"RANK {row['rank']:02}", 17, art.mix(MINT, art.WHITE, .24))
        art.avatar(image, (x + 57, 719), 63, row["name"], EDGE, row.get("avatar"))
        art.put(d, (x + 104, 705), row["name"], 29, art.WHITE, "lm", "heavy", width=264, minimum=17)
        art.caption(d, (x + 105, 734), "CATCHES CAUGHT", 15, art.MUTED)
        art.put(d, (x + 460, 718), row["caught"], 50, MINT, "rm", "heavy", width=87, minimum=21)
        _bar(d, x + 25, 794, 436, 9, ((row["caught"], MINT),), peak)


def render_report(page, data):
    image = art.backdrop((W, H), data.get("team_color") or MINT).copy()
    titles = {"player": "PLAYER FIELDING", "team": "TEAM COMPARISON", "overview": "SERVER FIELDING"}
    art.header(image, titles[page], data["competition"], MINT)
    {"player": _player, "team": _team, "overview": _overview}[page](image, data)
    return art.png(image)
