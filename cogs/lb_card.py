"""The 16:9 Googli Manager leaderboard shared by +lbh and +testlb."""

import re

from PIL import ImageDraw

from . import premium_image as art

W, H = 1920, 1080
CATEGORY_COLORS = {
    "Batting": art.BAT, "Bowling": art.BOWL, "Fielding": art.FIELD,
    "Team Fielding": art.FIELD, "Fantasy Points": art.FANTASY,
}
X, RIGHT = 58, 1862
SUPPORT_X = (855, 1022, 1189)
FORM_X = 1370
TITLES = {
    "Most Catches Caught": "Catches", "Most Catches Dropped": "Dropped Catches",
    "Highest Catch Efficiency": "Catch Efficiency", "Total Fantasy Points": "Fantasy Points",
}
SUPPORT_LABELS = {"STRIKE RATE": "SR", "AVERAGE": "AVG", "CATCH RATE": "RATE"}


def _split_value(value):
    value = str(value)
    fielder = re.fullmatch(r"(.*) \((\d+) catches\)", value)
    if fielder:
        return fielder[2], fielder[1]
    ratio = re.fullmatch(r"(\S+) \((\d+/\d+)\)", value)
    return (ratio[1], ratio[2]) if ratio else (value, "")


def _form(recent):
    match = re.fullmatch(r"LAST (\d+) (\S+)\s+(.*)", recent or "")
    if not match:
        return None, []
    words = {"RUNS": "runs", "WKTS": "wickets", "CATCHES": "catches", "R/W": "runs / wickets"}
    return f"Last {match[1]} {words.get(match[2], match[2].lower())}", match[3].split(" · ")


def _trend(draw, x, y, values, accent, *, wide):
    numbers = all(value.isdecimal() for value in values)
    step = (45 if numbers else 49) if wide else 34
    peak = max((int(value) for value in values), default=1) if numbers else 1
    for i, value in enumerate(values):
        pos = x + step * i
        latest = i == len(values) - 1
        color = art.mix(accent, art.WHITE, .26) if latest else art.MUTED
        art.put(draw, (pos + (14 if numbers else 20), y), value, 19 if wide and numbers else 17,
                color, "mt", width=step - 5, minimum=12)
        if numbers:
            bar = round(min(1, int(value) / max(peak, 1)) * 27)
            draw.line((pos, y + 25, pos + 27, y + 25), fill=art.mix(art.INK, accent, .21), width=2)
            if bar:
                draw.line((pos, y + 25, pos + bar, y + 25), fill=art.mix(art.INK, color, .68), width=2)


def _movement(draw, x, y, delta):
    if delta:
        arrow, color = ("↑", art.GREEN) if delta > 0 else ("↓", art.RED)
        art.put(draw, (x, y), f"{arrow}{abs(delta)}", 17, color, "lm", width=47)
    elif delta == 0:
        draw.ellipse((x + 2, y - 2, x + 6, y + 2), fill=art.DIM)


def _podium(image, box, entry, accent, metric):
    _, _, w, h = box
    rank = entry["rank"]
    first = rank == 1
    edge = accent if first else (157, 151, 170) if rank == 2 else art.mix(accent, (168, 139, 154), .65)
    rim = art.mix(edge, art.WHITE, .15)
    layer = art.surface(box, edge, featured=first)
    art.watermark(layer, f"{rank:02}", edge, size=199 if first else 176, position=(w - 22, 26))
    draw = ImageDraw.Draw(layer)
    if first:
        draw.rounded_rectangle((24, 23, 80, 51), radius=7,
                               fill=art.mix(art.INK, accent, .23), outline=art.mix(art.INK, accent, .47))
        art.put(draw, (52, 37), f"#{rank:02}", 18, rim, "mm", "heavy")
    else:
        draw.line((25, 37, 42, 37), fill=art.mix(art.INK, rim, .68), width=2)
        art.put(draw, (50, 37), f"#{rank:02}", 18, rim, "lm", "heavy")
    _movement(draw, 93, 37, entry.get("delta"))

    diameter = 124 if first else 111
    art.avatar(layer, (27 + diameter // 2, 74 + diameter // 2), diameter, entry["name"], edge,
               entry.get("avatar"), entry.get("logo"), team=entry.get("is_team", False))
    identity = 174 if first else 156
    art.put(draw, (identity, 87), entry["name"], 42 if first else 36, art.WHITE, "lt", "heavy",
            width=w - identity - 27, minimum=23)
    if entry.get("team"):
        art.put(draw, (identity, 143 if first else 135), entry["team"], 23, art.MUTED,
                width=w - identity - 27)

    value, detail = _split_value(entry["value"])
    form_title, recent = _form(entry.get("recent"))
    baseline = h - 72
    metrics = entry.get("support", ())
    draw.line((24, baseline, w - 199, baseline), fill=art.mix(art.INK, edge, .27))
    spacing = 93 if recent or len(metrics) < 3 else 111
    for i, (label, number) in enumerate(metrics):
        x = 24 + i * spacing
        art.put(draw, (x, baseline + 10), number, 30, art.WHITE, "lt", "heavy", width=spacing - 7)
        art.caption(draw, (x, baseline + 43), SUPPORT_LABELS.get(label, label), 15, art.MUTED,
                    width=spacing - 7)
    if recent:
        if len(metrics) == 3:
            form_label = form_title.upper().replace("RUNS / WICKETS", "R/W")
            art.caption(draw, (identity, 173), f"{form_label}  {' · '.join(recent)}",
                        16, art.MUTED, width=w - identity - 24)
        else:
            x = 24 + 2 * spacing + 13
            art.caption(draw, (x, baseline + 9), form_title.upper(), 14, art.MUTED, width=167)
            _trend(draw, x, baseline + 30, recent, accent, wide=False)

    art.put(draw, (w - 25, baseline + 28), value, 106 if first else 91,
            art.mix(accent, art.WHITE, .16) if first else accent, "rs", "heavy",
            width=182 if first else 171, minimum=38)
    art.caption(draw, (w - 26, baseline + 45), detail or metric, 16, rim, "rt",
                width=181 if first else 167)
    art.place_surface(image, box, layer)


def _standings(image, entries, accent, metric, y):
    d = ImageDraw.Draw(image)
    schemas = {tuple(label for label, _ in entry.get("support", ())) for entry in entries
               if entry.get("support")}
    schema = next(iter(schemas)) if len(schemas) == 1 else ()
    form_titles = {title for entry in entries if (title := _form(entry.get("recent"))[0])}
    heading = "RECENT FORM"
    if form_titles and len({title.split(maxsplit=2)[-1] for title in form_titles}) == 1:
        unit = next(iter(form_titles)).split(maxsplit=2)[-1]
        heading = "RECENT " + ("INNINGS" if unit == "runs" else unit.upper())
    art.caption(d, (X + 20, y), "POS")
    art.caption(d, (X + 190, y), "TEAM" if entries[0].get("is_team") else "PLAYER")
    for x, label in zip(SUPPORT_X, schema):
        art.caption(d, (x, y), label, width=147)
    if schemas and not schema:
        art.caption(d, (SUPPORT_X[0], y), "SUPPORTING STATS")
    if form_titles:
        art.caption(d, (FORM_X, y), heading, width=270)
    art.caption(d, (RIGHT - 26, y), metric, 18, art.mix(accent, art.WHITE, .22), "rt", width=202)

    top = y + 29
    row_height = 72 if y > 400 else min(96, 810 // len(entries))
    w = RIGHT - X
    h = row_height * len(entries)
    layer = art.gradient((w, h), [art.mix(art.INK, accent, .072), (19, 17, 24)])
    art.spot(layer, (w + 40, h // 3), (560, h + 360), art.mix(art.INK, accent, .22), .6)
    art.place_surface(image, (X, top, w, h), layer, shadow=False)
    d.rounded_rectangle((X, top, RIGHT - 1, top + h - 1), radius=22, outline=art.mix(art.INK, accent, .20))

    for i, entry in enumerate(entries):
        yy = top + row_height * i
        if i:
            d.line((X + 14, yy, RIGHT - 14, yy), fill=art.mix(art.INK, accent, .17))
        cy = yy + row_height // 2
        art.put(d, (X + 20, cy), f"{entry['rank']:02}", 31, art.MUTED, "lm", "heavy", width=58)
        _movement(d, X + 73, cy, entry.get("delta"))
        art.avatar(image, (X + 152, cy), 44, entry["name"], art.mix(accent, art.DIM, .52),
                   entry.get("avatar"), entry.get("logo"), team=entry.get("is_team", False))
        team = entry.get("team")
        art.put(d, (X + 190, cy - 11 if team else cy), entry["name"], 31, art.WHITE, "lm", "heavy",
                width=SUPPORT_X[0] - X - 215)
        if team:
            art.caption(d, (X + 192, cy + 15), team, 19, art.MUTED, "lm", width=SUPPORT_X[0] - X - 217)
        for sx, (label, number) in zip(SUPPORT_X, entry.get("support", ())):
            art.put(d, (sx, cy if schema else cy - 8), number, 31, art.WHITE, "lm", width=141)
            if not schema:
                art.caption(d, (sx, cy + 17), label, 15, art.MUTED, "lm", width=141)
        _, recent = _form(entry.get("recent"))
        if recent:
            _trend(d, FORM_X, cy - 13, recent, accent, wide=True)
        value, detail = _split_value(entry["value"])
        art.put(d, (RIGHT - 26, cy - 9 if detail else cy), value, 46, accent, "rm", "heavy",
                width=213, minimum=25)
        if detail:
            art.caption(d, (RIGHT - 26, cy + 20), detail, 18, art.MUTED, "rm", width=225)


def render_card(competition, category, stat_label, entries, page_number, pages, total, *, server_name="", you=None):
    """Draw competition ranks and the selected metric without reading or changing statistics."""
    accent = CATEGORY_COLORS[category]
    image = art.backdrop((W, H), accent).copy()
    art.header(image, "LEADERBOARD", competition, accent)
    d = ImageDraw.Draw(image)
    title = TITLES.get(stat_label, stat_label)
    title, _, qualifier = title.partition(" (minimum ")
    art.put(d, (X, 87), title, 69, art.WHITE, "lt", "heavy", width=1515, minimum=37)
    if qualifier:
        art.caption(d, (RIGHT, 117), ("MINIMUM " + qualifier.rstrip(")")).upper(), 19, art.MUTED, "rt",
                    width=300)
    metric = title.upper()

    current = entries[:10]
    if page_number == 1 and current:
        # Keep championship rank central only when a full podium exists.
        if len(current) >= 3:
            for i, box in ((1, (58, 187, 543, 278)), (0, (624, 161, 672, 304)), (2, (1319, 187, 543, 278))):
                _podium(image, box, current[i], accent, metric)
        else:
            width = 672
            gap = 22
            start = (W - (len(current) * width + (len(current) - 1) * gap)) // 2
            for i, entry in enumerate(current):
                _podium(image, (start + i * (width + gap), 161, width, 304), entry, accent, metric)
        if len(current) > 3:
            _standings(image, current[3:], accent, metric, 493)
    elif current:
        _standings(image, current, accent, metric, 165)
    else:
        box = (X, 169, RIGHT - X, 270)
        art.place_surface(image, box, art.surface(box, art.mix(art.INK, accent, .50)))
        art.put(d, (W // 2, 287), "No recorded results", 43, art.WHITE, "mm", "heavy")
        art.caption(d, (W // 2, 338), "No players or teams qualify for this metric.", 22, art.MUTED, "mt")

    noun = "TEAMS" if category == "Team Fielding" else "PLAYERS"
    first = (page_number - 1) * 10 + 1
    span = f"{first}–{first + len(current) - 1} OF {total}" if current else f"{total}"
    if you:
        value, _ = _split_value(you["value"])
        art.put(d, (X, 1052), f"YOUR RANK  #{you['rank']}   ·   {value}", 20, art.mix(accent, art.WHITE, .27), "lm")
    elif you is not None:
        art.caption(d, (X, 1052), "NO RANK FOR THIS METRIC", 18, art.MUTED, "lm")
    if server_name:
        art.caption(d, (W // 2, 1052), server_name.upper(), 17, art.DIM, "mm", width=650)
    art.caption(d, (RIGHT, 1052), f"{span} {noun}    /    PAGE {page_number} OF {pages}", 19, art.MUTED, "rm")
    return art.png(image)
