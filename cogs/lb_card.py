"""Googli Manager leaderboard cards. Entries already carry their competition positions.

Visual identity "Forged Honours", taken from the official logo: chiselled metal bevels, shield points and
ball-seam stitching. Ranks 1-3 are shield plaques (gold, chrome, copper); everyone else sits on a slim bar.
"""
import random
import re
from functools import lru_cache
from math import cos, pi, radians, sin

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from . import teaminfo_image as ti

W = 1600
SS = 2  # supersampling for polygon edges

CATEGORY_COLORS = {
    "Batting": (255, 122, 89), "Bowling": (172, 132, 255), "Fielding": (60, 224, 176),
    "Team Fielding": (60, 224, 176), "Fantasy Points": (255, 196, 64),
}
INK, ELECTRIC = (4, 8, 20), (30, 139, 255)
WHITE, ICE, MUTED = (246, 249, 255), (184, 210, 244), (128, 150, 188)
UP, DOWN = (70, 224, 140), (255, 92, 108)
METALS = {  # light, mid, dark
    1: ((255, 242, 190), (236, 176, 52), (112, 70, 8)),
    2: ((255, 255, 255), (164, 188, 222), (54, 72, 108)),
    3: ((255, 214, 176), (214, 122, 66), (98, 44, 18)),
}
STEEL_EDGE = ((150, 190, 244), (52, 82, 134), (18, 32, 62))
_FACES = {"display": "InterDisplay-BlackItalic.otf", "heavy": "InterDisplay-ExtraBold.otf",
          "label": "InterDisplay-SemiBold.otf"}


@lru_cache(maxsize=256)
def _font(size, face):
    try:
        return ImageFont.truetype(str(ti._HERE / "fonts" / _FACES[face]), size)
    except OSError:
        return ti.font(size, "bold")


def _fit(d, value, width, size, minimum, face):
    value = " ".join(str(value).split())
    while size > minimum and d.textlength(value, font=_font(size, face)) > width:
        size -= 1
    if d.textlength(value, font=_font(size, face)) > width:
        while value and d.textlength(value + "…", font=_font(size, face)) > width:
            value = value[:-1]
        value = value.rstrip() + "…"
    return value, _font(size, face)


def _put(d, xy, value, width, size, minimum, color=WHITE, anchor="mm", face="heavy"):
    value, font = _fit(d, value, width, size, minimum, face)
    d.text(xy, value, font=font, fill=color, anchor=anchor)
    return d.textlength(value, font=font)


def _metal_text(image, xy, value, width, size, minimum, stops, anchor="mm", face="display", shadow=6):
    """Text filled with a vertical metal gradient over a soft drop shadow."""
    mask = Image.new("L", image.size, 0)
    md = ImageDraw.Draw(mask)
    _put(md, xy, value, width, size, minimum, 255, anchor, face)
    box = mask.getbbox()
    if not box:
        return
    if shadow:
        pad = shadow * 3
        area = (max(0, box[0] - pad), max(0, box[1] - pad), min(image.width, box[2] + pad),
                min(image.height, box[3] + pad))
        soft = mask.crop(area).filter(ImageFilter.GaussianBlur(shadow)).point(lambda v: int(v * 0.8))
        image.paste((0, 0, 8), (area[0], area[1] + shadow), soft)
    fill = _gradient((box[2] - box[0], box[3] - box[1]), stops)
    image.paste(fill, box[:2], mask.crop(box))


def _gradient(size, stops, grain=0.0):
    """Vertical gradient through evenly spaced colour stops, optionally with fine per-row grain."""
    w, h = size
    noise = random.Random(7)
    column = Image.new("RGB", (1, h))
    pixels = []
    for y in range(h):
        position = y / max(1, h - 1) * (len(stops) - 1)
        i = min(int(position), len(stops) - 2)
        g = noise.gauss(0, grain) if grain else 0
        pixels.append(tuple(max(0, min(255, round(a + (b - a) * (position - i) + g)))
                            for a, b in zip(stops[i], stops[i + 1])))
    column.putdata(pixels)
    return column.resize((w, h), Image.Resampling.NEAREST)


def _spot(image, color, center, radius_x, radius_y, strength, power):
    """Soft elliptical light: `strength` at the centre, fading to nothing at the radius."""
    mask = Image.radial_gradient("L").point(lambda v: int(max(0.0, 1 - v / 180) ** power * strength * 255))  # 180 = mid-edge
    mask = mask.resize((int(radius_x * 2), int(radius_y * 2)), Image.Resampling.BILINEAR)
    image.paste(color, (int(center[0] - radius_x), int(center[1] - radius_y),
                        int(center[0] - radius_x) + mask.width, int(center[1] - radius_y) + mask.height), mask)


def _inset(points, amount):
    """Offset a convex clockwise (screen coordinates) polygon inwards, keeping its vertex count."""
    lines = []
    for i, (ax, ay) in enumerate(points):
        bx, by = points[(i + 1) % len(points)]
        length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
        nx, ny = -(by - ay) / length, (bx - ax) / length
        lines.append((ax + nx * amount, ay + ny * amount, bx - ax, by - ay))
    result = []
    for i in range(len(points)):
        px, py, pdx, pdy = lines[i - 1]
        qx, qy, qdx, qdy = lines[i]
        cross = pdx * qdy - pdy * qdx
        t = ((qx - px) * qdy - (qy - py) * qdx) / cross if cross else 1
        result.append((px + pdx * t, py + pdy * t))
    return result


def _plate(image, points, metal, body, bevel=7, shadow=18, glow=None, light=None):
    """A chiselled plate: drop shadow, optional halo, faceted metal rim lit from top-left, shaded face."""
    pad = shadow * 3
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    x0, y0 = int(min(xs)) - pad, int(min(ys)) - pad
    size = (int(max(xs)) + pad - x0, int(max(ys)) + pad - y0)
    local = [(x - x0, y - y0) for x, y in points]
    big = [(x * SS, y * SS) for x, y in local]
    hi = (size[0] * SS, size[1] * SS)

    mask = Image.new("L", hi, 0)
    ImageDraw.Draw(mask).polygon(big, fill=255)
    mask = mask.resize(size, Image.Resampling.LANCZOS)
    region = image.crop((x0, y0, x0 + size[0], y0 + size[1]))
    if glow:
        halo = mask.filter(ImageFilter.GaussianBlur(shadow * 1.3)).point(lambda v: int(v * 0.55))
        region.paste(glow, (0, 0), halo)
    if shadow:
        soft = Image.new("L", size, 0)
        soft.paste(mask, (0, shadow // 2 + 2))
        soft = soft.filter(ImageFilter.GaussianBlur(shadow / 2)).point(lambda v: int(v * 0.75))
        region.paste((0, 1, 8), (0, 0), soft)

    layer = Image.new("RGB", hi, metal[1])
    d = ImageDraw.Draw(layer)
    inner = _inset(big, bevel * SS)
    for i, a in enumerate(big):
        j = (i + 1) % len(big)
        b = big[j]
        length = ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5
        nx, ny = (b[1] - a[1]) / length, -(b[0] - a[0]) / length  # outward normal
        lit = max(-1.0, min(1.0, (-0.55 * nx - 0.83 * ny)))
        color = ti._mix(metal[1], metal[0] if lit > 0 else metal[2], abs(lit))
        d.polygon((a, b, inner[j], inner[i]), fill=color)

    face = _gradient(hi, body)
    if light:
        color, strength = light
        reach = (max(xs) - min(xs)) * 0.85 * SS
        _spot(face, color, (((min(xs) + max(xs)) / 2 - x0) * SS, (min(ys) - y0) * SS),
              reach, reach / 1.15, strength, 1.6)
    face_mask = Image.new("L", hi, 0)
    ImageDraw.Draw(face_mask).polygon(inner, fill=255)
    layer.paste(face, (0, 0), face_mask)
    d.line(inner + inner[:1], fill=(1, 3, 12), width=2 * SS)
    key = _inset(big, (bevel + 6) * SS)
    d.line(key + key[:1], fill=ti._mix(body[0], metal[1], 0.42), width=SS)

    region.paste(layer.resize(size, Image.Resampling.LANCZOS), (0, 0), mask)
    image.paste(region, (x0, y0))


def _hexagon(cx, cy, r):
    dx = r * 0.866
    return [(cx, cy - r), (cx + dx, cy - r / 2), (cx + dx, cy + r / 2), (cx, cy + r),
            (cx - dx, cy + r / 2), (cx - dx, cy - r / 2)]


def _avatar(image, entry, cx, cy, r, metal, bevel, glow=None, shadow=10):
    """Hexagonal portrait inside a bevelled frame; team logos are shown whole."""
    _plate(image, _hexagon(cx, cy, r), metal, ((20, 36, 70), (7, 13, 30)), bevel=bevel, shadow=shadow, glow=glow)
    inner = r - bevel * 1.2
    size = (int(inner * 1.732) + 2, int(inner * 2) + 2)
    mask = Image.new("L", (size[0] * SS, size[1] * SS), 0)
    ImageDraw.Draw(mask).polygon(_hexagon(size[0] * SS / 2, size[1] * SS / 2, inner * SS), fill=255)
    mask = mask.resize(size, Image.Resampling.LANCZOS)
    is_team = entry.get("is_team")
    source = ti._open(entry.get("logo" if is_team else "avatar"))
    corner = (round(cx - size[0] / 2), round(cy - size[1] / 2))
    if source is None:
        _metal_text(image, (cx, cy), str(entry["name"])[:1].upper(), r * 1.3, int(r * 0.9), 10,
                    (WHITE, metal[1]), shadow=0)
    elif is_team:
        logo = ImageOps.contain(source, (int(inner * 1.3), int(inner * 1.3)), Image.Resampling.LANCZOS)
        image.paste(logo, (round(cx - logo.width / 2), round(cy - logo.height / 2)), logo)
    else:
        picture = ImageOps.fit(source, size, method=Image.Resampling.LANCZOS)
        image.paste(picture, corner, ImageChops.multiply(mask, picture.getchannel("A")))


def _team_badge(image, entry, cx, cy, r, metal):
    logo = ti._open(entry.get("logo"))
    if logo is None or entry.get("is_team"):
        return
    _plate(image, _hexagon(cx, cy, r), metal, ((24, 42, 80), (8, 15, 34)), bevel=3, shadow=6)
    logo = ImageOps.contain(logo, (int(r * 1.25), int(r * 1.25)), Image.Resampling.LANCZOS)
    image.paste(logo, (round(cx - logo.width / 2), round(cy - logo.height / 2)), logo)


def _movement(d, x, y, delta, size=17):
    """Triangle plus places moved; drawn only when the rank actually changed."""
    if not delta:
        return
    color, h = (UP, -1) if delta > 0 else (DOWN, 1)
    d.polygon(((x - 17, y - 5 * h), (x - 3, y - 5 * h), (x - 10, y + 6 * h)), fill=color)
    d.text((x + 1, y), str(abs(delta)), font=_font(size, "heavy"), fill=color, anchor="lm")


def _split_value(value):
    """Long values get a big figure plus a caption: '83.33% (5/6)', 'name (4 catches)'."""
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


def _chips(image, values, x, y, width, height, accent, size):
    """Recent results, oldest to newest; the newest chip is filled with the category colour."""
    d = ImageDraw.Draw(image)
    step = width / 5
    for i, value in enumerate(values):
        left = x + step * i + (5 - len(values)) * step / 2
        box = (left + 3, y, left + step - 3, y + height)
        latest = i == len(values) - 1
        d.rounded_rectangle(box, radius=5, fill=accent if latest else (16, 30, 60),
                            outline=accent if latest else (48, 76, 122))
        _put(d, ((box[0] + box[2]) / 2, y + height / 2), value, step - 12, size, 11,
             INK if latest else ICE)


@lru_cache(maxsize=12)
def _background(accent, height):
    band = [(9, 20, 48), (8, 16, 38), (2, 5, 14)]
    split = min(420, height - 1)
    image = Image.new("RGB", (W, height))
    image.paste(_gradient((W, split), band[:2], 1.6), (0, 0))
    image.paste(_gradient((W, height - split), band[1:], 1.6), (0, split))
    for center, radius, color, strength in (((800, 520), 820, accent, 0.30), ((60, 0), 760, ELECTRIC, 0.34),
                                            ((W, height), 700, ELECTRIC, 0.20)):
        _spot(image, color, center, radius, radius, strength, 1.8)
    image = image.convert("RGBA")

    art = Image.new("RGBA", (W, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(art)
    for i, angle in enumerate(188 + 164 * n / 12 for n in range(13)):  # shards bursting from behind the champion
        a = radians(angle)
        length, half = (900, 0.036) if i % 2 == 0 else (660, 0.024)
        tip = (800 + length * cos(a), 690 + length * sin(a))
        base_points = [(800 + 190 * cos(a + s * half * 3), 690 + 190 * sin(a + s * half * 3)) for s in (-1, 1)]
        d.polygon((base_points[0], tip, base_points[1]), fill=ti._mix(ELECTRIC, accent, 0.45) + (26,))
    for cx, cy, radius in ((1540, -60, 350), (30, height - 30, 300)):  # ball seam: two slanted stitch rows
        d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=ICE + (34,), width=3)
        stitches = int(radius / 3.2)
        for a in (2 * pi * n / stitches for n in range(stitches)):
            for inner, outer, lean in ((-30, -10, 0.035), (30, 10, 0.035)):
                p, q = [(cx + (radius + o) * cos(a + k), cy + (radius + o) * sin(a + k))
                        for o, k in ((inner, 0), (outer, lean))]
                d.line((p, q), fill=ICE + (58,), width=4)
    return Image.alpha_composite(image, art).convert("RGB")


def _header(image, competition, category, stat_label, accent, page_number):
    logo = _brand_logo()
    if logo is not None:
        image.paste(logo, (34, 24), logo)
    d = ImageDraw.Draw(image)
    # Separate words keep the official mark distinct from the server's own footer branding.
    d.text((252, 48), "GOOGLI", font=_font(27, "display"), fill=WHITE, anchor="lm")
    x = 252 + d.textlength("GOOGLI ", font=_font(27, "display"))
    d.text((x, 48), "MANAGER", font=_font(27, "display"), fill=ti._mix(ELECTRIC, WHITE, 0.3), anchor="lm")
    title, note = stat_label, ""
    match = re.fullmatch(r"(.*?)\s*\((.*)\)", stat_label)
    if match:
        title, note = match[1], match[2][:1].upper() + match[2][1:]
    _metal_text(image, (248, 114), title.upper(), 1300, 92, 34,
                (WHITE, WHITE, (150, 182, 232)), anchor="lm")
    d = ImageDraw.Draw(image)
    used = _put(d, (252, 181), competition, 800, 30, 18, ICE, "lm")
    if note:
        _put(d, (252 + used + 28, 181), note, 1270 - used - 260, 22, 15, MUTED, "lm", "label")
    tag, font = _fit(d, category, 320, 28, 18, "display")
    width = d.textlength(tag, font=font) + 80
    _plate(image, [(1552 - width + 18, 20), (1552, 20), (1552 - 18, 68), (1552 - width, 68)],
           (ti._mix(accent, WHITE, 0.55), accent, ti._mix(accent, INK, 0.55)),
           (ti._mix(accent, INK, 0.55), ti._mix(accent, INK, 0.8)), bevel=3, shadow=8)
    ImageDraw.Draw(image).text((1552 - width / 2, 44), tag, font=font, fill=WHITE, anchor="mm")


@lru_cache(maxsize=1)
def _brand_logo():
    try:
        with Image.open(ti._HERE.parent / "website" / "site" / "logo.png") as source:
            logo = source.convert("RGBA")
            return ImageOps.contain(logo.crop(logo.getbbox()), (190, 180), Image.Resampling.LANCZOS)
    except OSError:
        return None


def _plaque(image, entry, rank_slot, accent, lift):
    """One podium shield. `rank_slot` 1 is the raised centre, 2 the left, 3 the right."""
    left, top, width = {1: (540, 232, 520), 2: (44, 302, 476), 3: (1080, 302, 476)}[rank_slot]
    anchor = 1000  # content baseline; boards without recent form trim the empty foot of the shield
    right, bottom, cx, champion = left + width, anchor - lift, left + width / 2, rank_slot == 1
    rank = entry["rank"]
    metal = METALS.get(rank, STEEL_EDGE)
    shield = [(left + 30, top), (right - 30, top), (right, top + 30), (right, bottom - 62),
              (cx, bottom), (left, bottom - 62), (left, top + 30)]
    _plate(image, shield, metal, ((18, 34, 70), (9, 18, 40), (4, 8, 20)), bevel=11 if champion else 8,
           shadow=30 if champion else 22, glow=metal[1] if champion else None,
           light=(metal[1], 0.46 if champion else 0.30))

    radius = 128 if champion else 102
    ay = top + 34 + radius
    # Oversized rank numeral etched into the face behind the portrait.
    ghost = Image.new("L", image.size, 0)
    ImageDraw.Draw(ghost).text((right - 26, top + 10), str(rank), font=_font(250 if champion else 215, "display"),
                               fill=255, anchor="rt")
    image.paste(metal[0], (0, 0), ghost.point(lambda v: v * 40 // 255))
    _avatar(image, entry, cx, ay, radius, metal, 9, glow=metal[1] if champion else None)
    _team_badge(image, entry, cx + radius * 0.82, ay + radius * 0.62, 38 if champion else 33, metal)
    tab = [(left + 24, top + 22), (left + 104, top + 22), (left + 104, top + 88), (left + 64, top + 106),
           (left + 24, top + 88)]
    _plate(image, tab, metal, (ti._mix(metal[1], INK, 0.25), ti._mix(metal[2], INK, 0.25)), bevel=4, shadow=8)
    _metal_text(image, (left + 64, top + 58), str(rank), 68, 50, 24, (WHITE, metal[0]), shadow=3)
    d = ImageDraw.Draw(image)
    _movement(d, left + 62, top + 130, entry.get("delta"), 21)

    base = top + (340 if champion else 278)
    _put(d, (cx, base), entry["name"], width - 56, 46 if champion else 40, 22)
    if entry.get("team"):
        _put(d, (cx, base + 41), entry["team"], width - 70, 23, 16, ICE, face="label")

    main, sub = _split_value(entry["value"])
    vy = anchor - 298
    _metal_text(image, (cx, vy), main, width - 70, 132 if champion else 112, 40,
                (WHITE, ti._mix(accent, WHITE, 0.45), accent), shadow=8)
    d = ImageDraw.Draw(image)
    if sub:
        _put(d, (cx, vy + 68), sub, width - 80, 23, 16, ti._mix(accent, WHITE, 0.4))

    stats = entry.get("support", [])
    if stats:
        y = anchor - 212
        d.line((left + 34, y, right - 34, y), fill=ti._mix(metal[1], INK, 0.55), width=2)
        slot = (width - 60) / len(stats)
        for i, (label, value) in enumerate(stats):
            x = left + 30 + slot * (i + 0.5)
            if i:
                d.line((x - slot / 2, y + 14, x - slot / 2, y + 72), fill=(44, 66, 108), width=2)
            _put(d, (x, y + 31), value, slot - 14, 36, 20, face="display")
            _put(d, (x, y + 65), str(label).capitalize(), slot - 12, 19, 13, MUTED, face="label")

    label, values = _form(entry.get("recent"))
    if values:
        _put(d, (cx, anchor - 118), label, width - 90, 18, 13, MUTED, face="label")
        _chips(image, values, cx - 170, anchor - 100, 340, 36, accent, 19)


def _row(image, entry, y, accent):
    points = [(62, y), (1556, y), (1556, y + 64), (1538, y + 82), (44, y + 82), (44, y + 18)]
    _plate(image, points, STEEL_EDGE, ((17, 31, 62), (8, 15, 34)), bevel=3, shadow=10)
    rank_block = [(52, y + 20), (68, y + 8), (162, y + 8), (138, y + 74), (52, y + 74)]
    _plate(image, rank_block, (ti._mix(accent, WHITE, 0.5), ti._mix(accent, INK, 0.3), ti._mix(accent, INK, 0.7)),
           (ti._mix(accent, INK, 0.62), ti._mix(accent, INK, 0.82)), bevel=2, shadow=0)
    d = ImageDraw.Draw(image)
    moved = entry.get("delta")
    _put(d, (100, y + (32 if moved else 42)), str(entry["rank"]), 80, 38 if moved else 42, 20, face="display")
    _movement(d, 101, y + 60, moved, 16)
    _avatar(image, entry, 201, y + 41, 35, STEEL_EDGE, 3, shadow=4)
    _team_badge(image, entry, 228, y + 62, 16, STEEL_EDGE)
    d = ImageDraw.Draw(image)
    team = entry.get("team")
    _put(d, (260, y + (29 if team else 41)), entry["name"], 372, 30, 18, anchor="lm")
    if team:
        _put(d, (260, y + 59), team, 372, 18, 14, MUTED, "lm", "label")

    label, values = _form(entry.get("recent"))
    if values:
        _chips(image, values, 648, y + 24, 320, 34, accent, 18)
    for i, (name, value) in enumerate(entry.get("support", [])[:3]):
        x = 1038 + i * 118
        _put(d, (x, y + 30), value, 108, 27, 16, face="display")
        _put(d, (x, y + 59), str(name).capitalize(), 110, 16, 11, MUTED, face="label")

    main, sub = _split_value(entry["value"])
    fielder = sub and "/" not in sub
    if fielder and not values:
        _put(d, (808, y + 41), sub, 320, 26, 15, ICE)
        sub = ""
    block = [(1358, y + 8), (1546, y + 8), (1546, y + 60), (1530, y + 74), (1334, y + 74)]
    _plate(image, block, (ti._mix(accent, WHITE, 0.4), ti._mix(accent, INK, 0.45), ti._mix(accent, INK, 0.75)),
           ((10, 18, 40), (5, 10, 24)), bevel=2, shadow=0)
    _metal_text(image, (1446, y + (31 if sub else 41)), main, 160, 36 if sub else 44, 20,
                (WHITE, ti._mix(accent, WHITE, 0.35), accent), shadow=3)
    if sub:
        _put(ImageDraw.Draw(image), (1446, y + 59), sub, 164, 17, 11, ICE, face="label")


def render_card(competition, category, stat_label, entries, page_number, pages, total, *, server_name="", you=None):
    """Render one 1600px-wide page; the height follows the number of entries."""
    accent = CATEGORY_COLORS.get(category, ti.DEFAULT_ACCENT)
    entries = entries[:10]
    podium = [entry for entry in entries if entry["rank"] <= 3]
    rows = [entry for entry in entries if entry["rank"] > 3]
    teams = category == "Team Fielding"

    lift = 0 if any(_form(e.get("recent"))[1] for e in podium) else 64
    top = 1054 - lift if podium else 262
    step = 92 if podium else 104
    if rows:
        height = top + len(rows) * step + 84
    else:
        height = 1124 - lift if podium else 700
    image = _background(accent, height).copy()
    _header(image, competition, category, stat_label, accent, page_number)

    slots = {entry["rank"]: entry for entry in podium}
    for rank in (2, 3, 1):  # champion last so its halo sits on top
        if rank in slots:
            _plaque(image, slots[rank], rank, accent, lift)

    if rows:
        d = ImageDraw.Draw(image)
        head = top - 20
        columns = [(100, "Rank", "mm"), (260, "Team" if teams else "Player", "lm"), (1446, stat_label, "mm")]
        label = next((_form(e.get("recent"))[0] for e in rows if e.get("recent")), None)
        if not label and any(_split_value(e["value"])[1] and "/" not in _split_value(e["value"])[1] for e in rows):
            label = "Best fielder"
        if label:
            columns.append((808, label, "mm"))
        if any(e.get("support") for e in rows):
            columns.append((1156, "Supporting stats", "mm"))
        for x, text, anchor in columns:
            text = re.sub(r"\s*\(.*\)", "", text)
            _put(d, (x, head), text, 190 if x == 1446 else 360, 18, 12, MUTED, anchor, "label")
        for i, entry in enumerate(rows):
            _row(image, entry, top + i * step, accent)
    d = ImageDraw.Draw(image)
    if not entries:
        d.text((800, 440), "No qualifying records in this competition yet", font=_font(34, "heavy"),
               fill=ICE, anchor="mm")

    foot = height - 42
    d.line((48, foot - 30, 1552, foot - 30), fill=ti._mix(ELECTRIC, INK, 0.55), width=2)
    if server_name:
        ti._profile_text(d, (50, foot), server_name.upper(), 428, 20, 14, ICE, "lm", "bold")
    if you is not None:
        rank = you.get("rank")
        value = " ".join(filter(None, _split_value(you["value"]))) if rank else ""
        label = f"Your rank  #{rank}  |  {value}" if rank else "Your rank  —"
        _put(d, (800, foot), label, 560, 23, 14, WHITE)
    kind = "teams" if teams else "players"
    ranks = f"{entries[0]['rank']}–{entries[-1]['rank']} of {total} {kind}" if entries else f"0 {kind}"
    _put(d, (1550, foot), f"{ranks}   |   Page {page_number}/{pages}", 500, 20, 14, MUTED, "rm", "label")
    return ti._png(image)
