"""Googli Manager fielding reports for the overview, player and team pages."""

from PIL import ImageDraw

from . import premium_image as art
from . import teaminfo_image as ti

W, H = 1600, 900
MINT = art.FIELD
EDGE = art.mix(art.INK, MINT, .42)


def _metric(draw, x, y, label, value, size=55, color=art.WHITE, width=256):
    art.caption(draw, (x, y), label, 19, art.MUTED, width=width)
    art.put(draw, (x, y + 29), value, size, color, "lt", "heavy", width=width, minimum=28)


def _rate(caught, dropped, pct):
    return f"{pct:.2f}%" if caught + dropped else "—"


def _gauge(image, center, caught, dropped, pct, *, diameter=153):
    cx, cy = center
    track = art.mix(art.INK, MINT, .22)
    ring = ti._donut(diameter, pct / 100, MINT, track, 7)
    ti._paste(image, ring, (cx - diameter // 2, cy - diameter // 2))
    d = ImageDraw.Draw(image)
    art.put(d, (cx, cy - 10), _rate(caught, dropped, pct), 35, art.WHITE, "mm", "heavy", width=diameter - 16)
    art.caption(d, (cx, cy + 21), "CATCH RATE", 14, art.MUTED, "mm")


def _panel(image, box, *, featured=False):
    art.place_surface(image, box, art.surface(box, EDGE if not featured else art.mix(EDGE, MINT, .24),
                                              featured=featured))


def _leader_rows(image, rows, *, y, height, show_efficiency):
    d = ImageDraw.Draw(image)
    for i, row in enumerate(rows):
        yy = y + i * height
        active = row.get("me") and show_efficiency
        if i:
            d.line((65, yy, 1535, yy), fill=art.mix(art.INK, MINT, .15))
        if active:
            d.line((65, yy + 10, 65, yy + height - 10), fill=MINT, width=2)
        cy = yy + height // 2
        art.put(d, (83, cy), f"{row['rank']:02}", 30, MINT if active else art.MUTED, "lm", "heavy")
        art.avatar(image, (157, cy), min(46, height - 13), row["name"], EDGE, row.get("avatar"))
        art.put(d, (202, cy), row["name"], 32, art.WHITE, "lm", "heavy", width=899)
        art.put(d, (1350 if show_efficiency else 1520, cy), row["caught"], 36, MINT, "rm", "heavy", width=154)
        if show_efficiency:
            art.put(d, (1520, cy), _rate(row["caught"], row["dropped"], row["efficiency"]),
                    28, art.WHITE, "rm", width=160)


def _identity(image, data, *, cy=168):
    name = data["name"]
    art.avatar(image, (142, cy), 127, name, EDGE, data.get("avatar"), data.get("logo"))
    d = ImageDraw.Draw(image)
    art.put(d, (237, cy - 20 if data.get("team") else cy), name, 53, art.WHITE, "lm", "heavy", width=573, minimum=28)
    if data.get("team"):
        art.caption(d, (238, cy + 31), data["team"], 24, art.MUTED, "lm", width=565)


def _overview(image, data):
    _panel(image, (48, 154, 1504, 268), featured=True)
    d = ImageDraw.Draw(image)
    art.put(d, (48, 79), "Fielding overview", 53, art.WHITE, "lt", "heavy")
    art.caption(d, (1552, 110), data["guild"], 23, art.MUTED, "rm", width=560)
    _metric(d, 85, 208, "CATCHES CAUGHT", data["caught"], 116, MINT, width=370)
    _metric(d, 504, 246, "CATCHES DROPPED", data["dropped"], 64)
    _metric(d, 837, 246, "PLAYERS TRACKED", data["tracked"], 64)
    _gauge(image, (1372, 287), data["caught"], data["dropped"], data["efficiency"], diameter=184)

    art.put(d, (48, 469), "Top fielders", 37, art.WHITE, "lt", "heavy")
    if data["leaders"]:
        art.caption(d, (1520, 515), "CAUGHT", 17, MINT, "rt")
        _panel(image, (48, 545, 1504, len(data["leaders"]) * 88))
        _leader_rows(image, data["leaders"], y=545, height=88, show_efficiency=False)
    else:
        art.caption(d, (49, 528), "No catches recorded in this competition.", 25)


def _player(image, data):
    _panel(image, (48, 81, 1504, 216), featured=True)
    _identity(image, data, cy=188)
    d = ImageDraw.Draw(image)
    _metric(d, 847, 128, "CAUGHT", data["caught"], 75, MINT, width=173)
    _metric(d, 1041, 128, "DROPPED", data["dropped"], 75, width=173)
    _gauge(image, (1383, 188), data["caught"], data["dropped"], data["efficiency"], diameter=154)

    art.put(d, (48, 337), "Recent matches", 40, art.WHITE, "lt", "heavy")
    tracked, cost = data["drop_cost"]
    if tracked:
        art.put(d, (1552, 348), f"{cost} runs cost from {tracked} tracked {'drop' if tracked == 1 else 'drops'}",
                23, art.MUTED, "rt", width=554)
    recent = data["recent"]
    if not recent:
        art.caption(d, (49, 405), "No match records yet.", 25)
        return

    for x, label in ((75, "MATCH"), (975, "CAUGHT"), (1230, "DROPPED"), (1517, "CHANCES")):
        art.caption(d, (x, 399), label, 17, MINT if label == "CAUGHT" else art.MUTED,
                    "lt" if label == "MATCH" else "rt")
    top, height = 430, 66
    _panel(image, (48, top, 1504, len(recent) * height))
    d = ImageDraw.Draw(image)
    for i, match in enumerate(recent):
        y = top + i * height
        if i:
            d.line((65, y, 1535, y), fill=art.mix(art.INK, MINT, .15))
        opponent = match.get("opponent")
        art.put(d, (74, y + 33), f"vs {opponent}" if opponent else match["date"],
                30, art.WHITE, "lm", "heavy", width=640)
        if opponent:
            art.caption(d, (797, y + 33), match["date"], 18, art.MUTED, "rm")
        for x, value, color in ((975, match["caught"], MINT), (1230, match["dropped"], art.WHITE),
                                (1517, match["chances"], art.WHITE)):
            art.put(d, (x, y + 33), value, 32, color, "rm", "heavy", width=163)
    taken, dropped, eff = data["recent_totals"]
    art.put(d, (51, top + len(recent) * height + 30),
            f"LAST {len(recent)}   ·   {taken} caught   ·   {dropped} dropped   ·   {_rate(taken, dropped, eff)} catch rate",
            23, art.MUTED, width=1450)


def _team(image, data):
    hero = (48, 81, 1504, 212)
    body = art.surface(hero, EDGE, featured=True)
    placement = data.get("placement")
    if placement:
        art.watermark(body, f"{placement[0]:02}", MINT, size=204, position=(1458, 18))
    art.place_surface(image, hero, body)
    _identity(image, data, cy=183)
    d = ImageDraw.Draw(image)
    if placement:
        rank, count = placement
        art.caption(d, (1509, 107), "TEAM PLACEMENT", 18, art.MUTED, "rt")
        art.put(d, (1509, 141), f"#{rank}", 70, MINT, "rt", "heavy", width=167)
        art.caption(d, (1509, 225), f"OF {count} RANKED FIELDERS", 18, art.MUTED, "rt")
    elif not data.get("team"):
        art.caption(d, (831, 179), "No approved team on record.", 25, art.MUTED, "lm", width=660)
    else:
        chances = data["caught"] + data["dropped"]
        subtitle = (f"{chances} chances recorded · {data['min_chances']} needed to rank"
                    if chances else "No recorded fielding for this player.")
        art.caption(d, (831, 179), subtitle, 24, art.MUTED, "lm", width=660)

    _panel(image, (48, 313, 1504, 138))
    step = 239 if placement else 483
    _metric(d, 74, 340, "CAUGHT", data["caught"], 49, MINT, width=202)
    _metric(d, 74 + step, 340, "DROPPED", data["dropped"], 49, width=202)
    _metric(d, 74 + 2 * step, 340, "CATCH RATE",
            _rate(data["caught"], data["dropped"], data["efficiency"]), 46, width=212)
    if placement:
        _metric(d, 794, 340, "SHARE OF TEAM CATCHES", f"{data['share']:.2f}%", 46, width=221)
        _metric(d, 1041, 340, "TEAM AVG / FIELDER", f"{data['average']:.2f}", 46, width=220)
        _metric(d, 1290, 340, "TEAM CATCH RATE", f"{data['team_efficiency']:.2f}%", 46, width=226)

    if data["leaders"]:
        art.put(d, (48, 476), "Team fielders", 37, art.WHITE, "lt", "heavy")
        art.caption(d, (1350, 498), "CAUGHT", 17, MINT, "rt")
        art.caption(d, (1520, 498), "CATCH RATE", 17, art.MUTED, "rt")
        _panel(image, (48, 529, 1504, len(data["leaders"]) * 59))
        _leader_rows(image, data["leaders"], y=529, height=59, show_efficiency=True)
    if data.get("team"):
        art.caption(d, (48, 855), f"Ranked by catches, then efficiency · {data['min_chances']}+ chances to rank", 18)


def render_report(page, data):
    image = art.backdrop((W, H), MINT).copy()
    titles = {"overview": "FIELDING STATS", "player": "FIELDING REPORT", "team": "TEAM FIELDING"}
    art.header(image, titles[page], data["competition"], MINT)
    {"overview": _overview, "player": _player, "team": _team}[page](image, data)
    d = ImageDraw.Draw(image)
    art.caption(d, (1552, 855), f"PAGE {data['page']} OF {data['pages']}", 18, art.MUTED, "rt")
    return art.png(image)
