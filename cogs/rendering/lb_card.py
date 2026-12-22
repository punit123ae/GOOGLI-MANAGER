"""The 16:9 Googli Manager leaderboard shared by +lbh and +testlb."""

import re

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from cogs.rendering import premium_image as art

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


def _trend(draw, x, y, values, accent, *, wide, cell=None):
    numbers = all(value.isdecimal() for value in values)
    step = cell or ((45 if numbers else 49) if wide else 34)
    peak = max((int(value) for value in values), default=1) if numbers else 1
    for i, value in enumerate(values):
        pos = x + step * i
        latest = i == len(values) - 1
        color = art.mix(accent, art.WHITE, .26) if latest else art.MUTED
        art.put(draw, (pos + (14 if numbers else step // 2), y), value, 19 if wide and numbers else 17,
                color, "mt", width=step - 5, minimum=12)
        if numbers:
            bar = round(min(1, int(value) / max(peak, 1)) * 27)
            draw.line((pos, y + 25, pos + 27, y + 25), fill=art.mix(art.INK, accent, .21), width=2)
            if bar:
                draw.line((pos, y + 25, pos + bar, y + 25), fill=art.mix(art.INK, color, .68), width=2)


def _fantasy_form(draw, x, y, values, accent, width, *, labels=True):
    """Give runs and wickets their own aligned lines instead of repeated slash pairs."""
    inset = 61 if labels else 0
    step = (width - inset) / 5
    for row, unit in enumerate(("RUNS", "WKTS")):
        yy = y + row * 22
        if labels:
            art.caption(draw, (x, yy + 1), unit, 13, art.DIM)
        for i, value in enumerate(values):
            number = value.split("/", 1)[row]
            tone = art.mix(accent, art.WHITE, .22) if i == len(values) - 1 else art.MUTED
            art.put(draw, (x + inset + step * (i + .5), yy), number, 17, tone, "mt",
                    width=step - 4, minimum=14)


def _movement(draw, x, y, delta):
    if delta:
        arrow, color = ("↑", art.GREEN) if delta > 0 else ("↓", art.RED)
        art.put(draw, (x, y), f"{arrow}{abs(delta)}", 17, color, "lm", width=47)
    elif delta == 0:
        draw.ellipse((x + 2, y - 2, x + 6, y + 2), fill=art.DIM)


def _personal_accent(you, category_accent):
    rgb = you.get("team_color")
    if not rgb or max(rgb) - min(rgb) < 25 or max(rgb) < 48:
        return category_accent
    strongest = max(rgb)
    # Bring dark, usable team colours up to the same legibility as the category palette.
    lifted = tuple(round(channel * max(1, 182 / strongest)) for channel in rgb)
    return art.mix(lifted, art.WHITE, .25)


def _podium_surface(box, edge, first):
    _, _, w, h = box
    size = w, h
    slate = (26, 27, 36)
    face = art.gradient(size, [art.mix(slate, edge, .12), slate, (15, 16, 23)])
    art.spot(face, (w * 3 // 4, 42), (w * 3 // 4, h * 2), art.mix(slate, edge, .28 if first else .17), .76)
    art.spot(face, (12, h // 2), (w // 2, h), (11, 13, 21), .62)
    frame = art.gradient(size, [art.mix(slate, edge, .50), art.mix(slate, edge, .31), (30, 30, 39)])
    frame.paste(face, (0, 0), art.rounded(size, 21, 1))
    glint = Image.new("L", size)
    gleam = ImageDraw.Draw(glint)
    length = int(w * .79) - 38
    for x in range(length):
        t = x / length
        gleam.point((38 + x, 1), fill=round(118 * min(t * 9, 1) * (1 - t)))
    frame.paste(art.mix(edge, art.WHITE, .20), (0, 0), glint.filter(ImageFilter.GaussianBlur(.3)))
    return frame


def _rank_mark(layer, rank, edge):
    """An illuminated imprint on the panel, with a soft lower edge and a thin light catch."""
    w, h = layer.size
    first = rank == 1
    size = 225 if first else 188
    mask = Image.new("L", layer.size)
    at = (w - 16, 11 if first else 19)
    ImageDraw.Draw(mask).text(at, f"{rank:02}", font=art.font(size, "italic"), anchor="rt", fill=255)
    dark = Image.new("L", layer.size)
    dark.paste(mask.crop((0, 0, w, h - 4)), (0, 4))
    layer.paste((7, 8, 13), (0, 0), dark.filter(ImageFilter.GaussianBlur(3)).point(lambda v: v // 4))
    base = (24, 26, 37)
    tone = art.gradient(layer.size, [art.mix(base, edge, .46), art.mix(base, edge, .26), (22, 24, 33)])
    art.spot(tone, (w - 102, 28), (230, 205), art.mix(base, edge, .56), .63)
    layer.paste(tone, (0, 0), mask.point(lambda v: v * (79 if first else 56) // 100))
    lower = Image.new("L", layer.size)
    lower.paste(mask.crop((0, 0, w, h - 1)), (0, 1))
    crest = ImageChops.subtract(mask, lower).point(lambda v: v * (48 if first else 32) // 100)
    layer.paste(art.mix(base, edge, .67), (0, 0), crest)


def _tag(draw, pos, text, color):
    x, y = pos
    width = round(draw.textlength(text, font=art.font(14, "label"))) + 21
    draw.rounded_rectangle((x, y, x + width, y + 22), radius=6,
                           fill=art.mix((17, 18, 27), color, .20),
                           outline=art.mix((39, 41, 56), color, .44))
    art.caption(draw, (x + width / 2, y + 11), text, 14, art.mix(color, art.WHITE, .35), "mm")


def _personal_rim(image, box, color, radius):
    x, y, w, h = box
    size = (w, h)
    outer = art.rounded(size, radius)
    inner = art.rounded(size, radius - 2, 2)
    edge = ImageChops.subtract(outer, inner)
    # The reflected colour is strongest by the rank and fades along the far edge.
    wash = Image.linear_gradient("L").rotate(270).resize(size)
    wash = wash.point(lambda v: round(85 + .52 * v))
    image.paste(color, (x, y), ImageChops.multiply(edge, wash))


def _podium(image, box, entry, accent, metric, you, *, fantasy=False):
    _, _, w, h = box
    rank = entry["rank"]
    first = rank == 1
    personal = bool(you and rank == you["rank"])
    identity_tone = _personal_accent(you, accent) if personal else None
    edge = accent if first else (155, 162, 187) if rank == 2 else art.mix(accent, (150, 149, 173), .49)
    layer = _podium_surface(box, edge, first)
    _rank_mark(layer, rank, edge)
    draw = ImageDraw.Draw(layer)
    left = 24
    art.caption(draw, (left, 19), f"RANK {rank:02}", 17, art.mix(edge, art.WHITE, .25))
    _movement(draw, left + 85, 26, entry.get("delta"))
    if personal:
        _tag(draw, (left + 135, 15), "YOUR TEAM" if entry.get("is_team") else "YOU", identity_tone)

    diameter = 104 if first else 88
    art.avatar(layer, (left + diameter // 2, 54 + diameter // 2), diameter, entry["name"], identity_tone or edge,
               entry.get("avatar"), entry.get("logo"), team=entry.get("is_team", False))
    identity = left + diameter + 20
    team_name = entry.get("team")
    art.put(draw, (identity, 66 if team_name else 81), entry["name"], 39 if first else 34,
            art.WHITE, "lt", "heavy", width=w - identity - 25, minimum=20)
    if team_name:
        art.put(draw, (identity, 111), team_name, 22, art.MUTED, width=w - identity - 25)

    value, detail = _split_value(entry["value"])
    form_title, recent = _form(entry.get("recent"))
    stat_width = 266 if first else 222
    form_width = w - 2 * left - stat_width - 20
    # Recent form and the main value have disjoint columns for all metrics and lengths.
    if recent:
        if fantasy:
            art.caption(draw, (left, h - 125), f"LAST {len(recent)} MATCHES", 15, art.MUTED, width=form_width)
            _fantasy_form(draw, left, h - 103, recent, accent, form_width)
        else:
            art.caption(draw, (left, h - 127), form_title.upper(), 16, art.MUTED, width=form_width)
            _trend(draw, left, h - 103, recent, accent, wide=True, cell=min(57, form_width // 5))
    art.put(draw, (w - left, h - 91), value, 109 if first else 93,
            art.mix(accent, art.WHITE, .15) if first else accent, "rb", "heavy",
            width=stat_width, minimum=24)
    art.caption(draw, (w - left, h - 83), detail or metric, 17,
                art.mix(accent, art.WHITE, .38), "rt", width=stat_width)

    metrics = entry.get("support", ())
    if metrics:
        sep = h - 58
        draw.line((left, sep, w - left, sep), fill=art.mix((30, 32, 45), edge, .24))
        step = (w - 2 * left) // max(3, len(metrics))
        for i, (label, number) in enumerate(metrics):
            x = left + i * step
            art.put(draw, (x, h - 48), number, 28, art.WHITE, "lt", "heavy", width=step - 12)
            art.caption(draw, (x, h - 21), SUPPORT_LABELS.get(label, label), 13, art.MUTED, width=step - 12)
    art.place_surface(image, box, layer)
    if identity_tone:
        _personal_rim(image, box, identity_tone, 22)


def _row_surface(image, box, accent, identity_tone):
    x, y, w, h = box
    top, bottom = (26, 27, 37), (15, 17, 25)
    if identity_tone:
        top, bottom = art.mix(top, identity_tone, .17), art.mix(bottom, identity_tone, .07)
    pane = art.gradient((w, h), [top, bottom])
    art.spot(pane, (w, h // 2), (340, h * 3), art.mix(top, accent, .20), .54)
    mask = art.rounded((w, h), 10)
    image.paste((11, 11, 17), (x, y + 2), mask)
    image.paste(pane, (x, y), mask)
    draw = ImageDraw.Draw(image)
    draw.line((x + 24, y, x + w - 24, y), fill=art.mix(top, identity_tone or accent, .22 if identity_tone else .11))
    if identity_tone:
        _personal_rim(image, box, identity_tone, 10)


def _standings(image, entries, accent, metric, y, you, *, fantasy=False):
    d = ImageDraw.Draw(image)
    schemas = {tuple(label for label, _ in entry.get("support", ())) for entry in entries
               if entry.get("support")}
    schema = next(iter(schemas)) if len(schemas) == 1 else ()
    form_titles = {title for entry in entries if (title := _form(entry.get("recent"))[0])}
    heading = "RECENT FORM"
    if form_titles and len({title.split(maxsplit=2)[-1] for title in form_titles}) == 1:
        unit = next(iter(form_titles)).split(maxsplit=2)[-1]
        heading = "RECENT " + ("INNINGS" if unit == "runs" else unit.upper())
    art.caption(d, (X + 20, y), "RANK")
    art.caption(d, (X + 190, y), "TEAM" if entries[0].get("is_team") else "PLAYER")
    for x, label in zip(SUPPORT_X, schema):
        art.caption(d, (x, y), label, width=147)
    if schemas and not schema:
        art.caption(d, (SUPPORT_X[0], y), "SUPPORTING STATS")
    if form_titles:
        art.caption(d, (FORM_X - (25 if fantasy else 0), y),
                    "RECENT  ·  RUNS / WKTS" if fantasy else heading, width=270)
    art.caption(d, (RIGHT - 26, y), metric, 18, art.mix(accent, art.WHITE, .22), "rt", width=237)

    top = y + 29
    row_height = 72 if y > 400 else min(96, 810 // len(entries))
    for i, entry in enumerate(entries):
        yy = top + row_height * i
        rank = entry["rank"]
        identity_tone = _personal_accent(you, accent) if you and rank == you["rank"] else None
        _row_surface(image, (X, yy, RIGHT - X, row_height - 8), accent, identity_tone)
        cy = yy + (row_height - 8) // 2
        if identity_tone:
            art.put(d, (X + 20, cy - 8), f"{rank:02}", 29, identity_tone, "lm", "heavy", width=58)
            art.caption(d, (X + 20, cy + 15), "YOUR TEAM" if entry.get("is_team") else "YOU",
                        13, art.mix(identity_tone, art.WHITE, .22), "lm", width=72)
        else:
            art.put(d, (X + 20, cy), f"{rank:02}", 31, art.MUTED, "lm", "heavy", width=58)
        _movement(d, X + 77, cy - 7 if identity_tone else cy, entry.get("delta"))
        art.avatar(image, (X + 148, cy), 40, entry["name"], identity_tone or art.mix(accent, art.DIM, .52),
                   entry.get("avatar"), entry.get("logo"), team=entry.get("is_team", False))
        team = entry.get("team")
        art.put(d, (X + 190, cy - 9 if team else cy), entry["name"], 31, art.WHITE, "lm", "heavy",
                width=SUPPORT_X[0] - X - 215)
        if team:
            art.caption(d, (X + 191, cy + 16), team, 19, art.MUTED, "lm", width=SUPPORT_X[0] - X - 217)
        for sx, (label, number) in zip(SUPPORT_X, entry.get("support", ())):
            art.put(d, (sx, cy if schema else cy - 8), number, 30, art.WHITE, "lm", width=141)
            if not schema:
                art.caption(d, (sx, cy + 16), label, 15, art.MUTED, "lm", width=141)
        _, recent = _form(entry.get("recent"))
        if recent:
            if fantasy:
                _fantasy_form(d, FORM_X - 25, cy - 21, recent, accent, 244, labels=False)
            else:
                _trend(d, FORM_X, cy - 13, recent, accent, wide=True, cell=44)
        value, detail = _split_value(entry["value"])
        art.put(d, (RIGHT - 26, cy - 9 if detail else cy), value, 45, accent, "rm", "heavy",
                width=236, minimum=22)
        if detail:
            art.caption(d, (RIGHT - 26, cy + 18), detail, 17, art.MUTED, "rm", width=236)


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
    fantasy = category == "Fantasy Points"

    current = entries[:10]
    if page_number == 1 and current:
        # Keep championship rank central only when a full podium exists.
        if len(current) >= 3:
            for i, box in ((1, (58, 183, 543, 285)), (0, (624, 155, 672, 313)), (2, (1319, 183, 543, 285))):
                _podium(image, box, current[i], accent, metric, you, fantasy=fantasy)
        else:
            width = 672
            gap = 22
            start = (W - (len(current) * width + (len(current) - 1) * gap)) // 2
            for i, entry in enumerate(current):
                _podium(image, (start + i * (width + gap), 155, width, 313), entry, accent, metric, you, fantasy=fantasy)
        if len(current) > 3:
            _standings(image, current[3:], accent, metric, 493, you, fantasy=fantasy)
    elif current:
        _standings(image, current, accent, metric, 165, you, fantasy=fantasy)
    else:
        box = (X, 169, RIGHT - X, 270)
        art.place_surface(image, box, art.surface(box, art.mix(art.INK, accent, .50)))
        art.put(d, (W // 2, 287), "No recorded results", 43, art.WHITE, "mm", "heavy")
        art.caption(d, (W // 2, 338), "No players or teams qualify for this metric.", 22, art.MUTED, "mt")

    noun = "TEAMS" if category == "Team Fielding" else "PLAYERS"
    first = (page_number - 1) * 10 + 1
    span = f"{first}–{first + len(current) - 1} OF {total}" if current else f"{total}"
    if you and not any(entry["rank"] == you["rank"] for entry in current):
        value, _ = _split_value(you["value"])
        art.put(d, (X, 1052), f"YOUR RANK  #{you['rank']}   ·   {value}", 20, art.mix(accent, art.WHITE, .27), "lm")
    elif you == {}:
        art.caption(d, (X, 1052), "NO RANK FOR THIS METRIC", 18, art.MUTED, "lm")
    if server_name:
        art.caption(d, (W // 2, 1052), server_name.upper(), 17, art.DIM, "mm", width=650)
    art.caption(d, (RIGHT, 1052), f"{span} {noun}    /    PAGE {page_number} OF {pages}", 19, art.MUTED, "rm")
    return art.png(image)
