"""Picture cards for the auction: the player on the block, SOLD / UNSOLD, a team squad, and the final summary.

Every render_* takes plain dicts (built in cogs/auction.py) and returns PNG bytes.
"""
import io
import math
import threading

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .auctioncore import short
from .ballstats_image import _player_color
from .stocks_image import BLUE, DOWN, GOLD, UP, VIOLET, _INK
from .teaminfo_image import DIM, MUTED, WHITE, _clip, _fit, _mix, _pill, _text, font
from .versus_image import _footer, _png, _title

TOP, BOTTOM = 150, 852


W, H = 1600, 900
EMERALD = (46, 204, 150)


THEMES = {
    1: dict(top=(7, 10, 16), bot=(14, 18, 30), panel=(17, 22, 33), edge=(42, 52, 72), beams=(EMERALD, GOLD), dot=(30, 38, 54), tag=GOLD),
    2: dict(top=(8, 38, 24), bot=(5, 24, 16), panel=(10, 44, 30), edge=(40, 110, 78), beams=((255, 255, 255), (120, 230, 160)), dot=None, tag=(240, 240, 235)),
    3: dict(top=(20, 8, 40), bot=(10, 6, 26), panel=(26, 16, 52), edge=(90, 62, 140), beams=((200, 120, 255), GOLD), dot=(60, 40, 100), tag=(255, 196, 70)),
}
_current = threading.local()


def _themed(fn):
    """Render with the theme named in data['theme'] (1 Floodlight, 2 Pitch, 3 Royal night)."""
    def wrapper(data):
        _current.theme = THEMES.get(int(data.get("theme") or 1), THEMES[1])
        _current.number = int(data.get("theme") or 1) if int(data.get("theme") or 1) in THEMES else 1
        return fn(data)
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _th():
    return getattr(_current, "theme", THEMES[1])


class _Stage:
    """Auction-only look: flat panels with a coloured notch (not the glass cards used elsewhere), drawn per theme."""

    def __init__(self, accent):
        t = _th()
        img = Image.new("RGB", (W, H), t["top"])
        px = ImageDraw.Draw(img)
        for y in range(H):
            px.line((0, y, W, y), fill=_mix(t["top"], t["bot"], y / H))
        number = getattr(_current, "number", 1)
        if number == 2:  # mown-grass stripes and pitch markings
            for i, x in enumerate(range(0, W, 100)):
                if i % 2 == 0:
                    px.rectangle((x, 0, x + 99, H), fill=_mix(t["top"], (30, 90, 55), 0.35))
            px.rounded_rectangle((-40, 130, W + 40, H + 40), radius=60, outline=(60, 140, 100), width=3)
            px.ellipse((W // 2 - 260, 200, W // 2 + 260, 720), outline=(50, 120, 85), width=3)
        beams = Image.new("RGB", (W, H), (0, 0, 0))
        bd = ImageDraw.Draw(beams)
        cols = t["beams"]
        for x0, w, col in ((-80, 260, accent if number == 1 else cols[0]), (420, 200, cols[0]), (1050, 240, cols[1]), (1500, 200, accent if number == 1 else cols[1])):
            bd.polygon([(x0 + w // 2, -20), (x0 + w // 2 + 60, -20), (x0 + w + 420, H), (x0 - 300, H)], fill=_mix((0, 0, 0), col, 0.22 if number != 2 else 0.12))
        img = ImageChops.add(img, beams.filter(ImageFilter.GaussianBlur(60)))
        dots = ImageDraw.Draw(img)
        if number == 3:  # hexagon lattice
            for gx in range(0, W, 90):
                for gy in range(170, H, 78):
                    ox = 45 if (gy // 78) % 2 else 0
                    cx, cy = gx + ox, gy
                    dots.polygon([(cx + 30 * math.cos(k * 1.0472), cy + 30 * math.sin(k * 1.0472)) for k in range(6)], outline=t["dot"])
        elif t["dot"]:
            for gx in range(20, W, 40):
                for gy in range(170, H, 40):
                    dots.point((gx, gy), fill=t["dot"])
        self.image = img
        self.d = ImageDraw.Draw(img)
        self.accent = accent

    def panel(self, box, color):
        t = _th()
        x1, y1, x2, y2 = box
        self.d.rounded_rectangle(box, radius=14, fill=t["panel"], outline=t["edge"], width=2)
        self.d.rounded_rectangle((x1 + 22, y1 - 1, x1 + 110, y1 + 4), radius=3, fill=color)


def _page(title, subtitle, badge, boxes, colors, accent_a=EMERALD, accent_b=VIOLET, badge_color=GOLD):
    c = _Stage(colors[0] if colors else accent_a)
    d = c.d
    d.polygon([(50, 30), (66, 30), (50, 118), (34, 118)], fill=_th()["tag"])
    for box, color in zip(boxes, colors):
        c.panel(box, color)
    _title(d, (92, 58), _clip(d, title, 1050, 40, "head"), 40, WHITE, "lm", "head")
    _text(d, (92, 102), _clip(d, str(subtitle).upper(), 1100, 16, "bold"), 16, MUTED, "lm", "bold")
    if badge:
        width = d.textlength(badge, font=font(20, "bold")) + 44
        d.polygon([(1550 - width, 40), (1550, 40), (1550 - 18, 92), (1550 - width - 18, 92)], fill=_mix(badge_color, _INK, 0.8), outline=badge_color)
        _text(d, (1550 - width / 2 - 9, 66), badge, 20, badge_color, "mm", "bold")
    return c, d


def _avatar(c, data, cx, cy, r, name, color):
    """Round picture of the player (their Discord avatar) or a coloured initial."""
    ring = r + 6
    c.d.ellipse((cx - ring, cy - ring, cx + ring, cy + ring), fill=_mix(color, _INK, 0.55), outline=color, width=4)
    if data:
        try:
            img = Image.open(io.BytesIO(data)).convert("RGB").resize((r * 2, r * 2), Image.LANCZOS)
            mask = Image.new("L", (r * 2, r * 2), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, r * 2 - 1, r * 2 - 1), fill=255)
            c.image.paste(img, (cx - r, cy - r), mask)
            return
        except Exception:
            pass
    letter = (str(name).strip(". _") or "?")[:1].upper()
    c.d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_mix(color, _INK, 0.7))
    _text(c.d, (cx, cy), letter, int(r * 1.0), color, "mm", "head")


def _bar(d, x1, x2, y, h, share, color):
    d.rounded_rectangle((x1, y, x2, y + h), radius=h // 2, fill=_mix(_INK, WHITE, 0.12))
    share = max(0.0, min(1.0, share))
    if share > 0.01:
        d.rounded_rectangle((x1, y, x1 + max(h, int((x2 - x1) * share)), y + h), radius=h // 2, fill=color)


def _stat(d, x, y, w, label, value, color, size=40):
    d.rounded_rectangle((x, y, x + w, y + 104), radius=18, fill=_mix(color, _INK, 0.86), outline=_mix(color, _INK, 0.6), width=2)
    _text(d, (x + 20, y + 22), label.upper(), 14, MUTED, "lm")
    _text(d, (x + 20, y + 64), _clip(d, value, w - 40, _fit(d, value, w - 40, size, 20), "head"), _fit(d, value, w - 40, size, 20), color, "lm", "head")


# ======================================================================================================== editorial auction cards
def _auction_palette():
    """Light editorial surface + a contrasting ink colour; all three themes remain selectable."""
    return {
        1: ((242, 244, 239), (20, 31, 38), (16, 119, 105)),
        2: ((234, 243, 231), (19, 48, 36), (31, 114, 66)),
        3: ((243, 237, 250), (35, 24, 55), (112, 67, 162)),
    }.get(getattr(_current, "number", 1), ((242, 244, 239), (20, 31, 38), (16, 119, 105)))


def _fit_text(d, xy, value, width, size, fill, anchor="lm", kind="head", minimum=18):
    size = _fit(d, str(value), width, size, minimum, kind)
    _text(d, xy, _clip(d, str(value), width, size, kind), size, fill, anchor, kind)


def _portrait_tile(img, photo, name, box, accent, ink, radius=22):
    """Use the actual avatar / team logo, with a square initial fallback."""
    x, y, right, bottom = box
    w, h = right - x, bottom - y
    tile = Image.new("RGB", (w, h), _mix(ink, accent, 0.22))
    if photo:
        try:
            with Image.open(io.BytesIO(photo)) as src:
                rgba = ImageOps.contain(src.convert("RGBA"), (w, h), Image.LANCZOS)
                tile.paste(rgba, ((w - rgba.width) // 2, (h - rgba.height) // 2), rgba)
        except (OSError, ValueError, TypeError):
            photo = None
    if not photo:
        td = ImageDraw.Draw(tile)
        _text(td, (w // 2, h // 2), (str(name).strip(". _") or "?")[:1].upper(),
              max(24, min(w, h) // 2), _mix(accent, WHITE, 0.45), "mm", "head")
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    img.paste(tile, (x, y), mask)


@_themed
def render_lot(data):
    """Static player announcement: editorial layout, large portrait, price and upcoming strip."""
    paper, ink, accent = _auction_palette()
    muted = _mix(ink, paper, 0.36)
    pale = _mix(ink, paper, 0.73)
    img = Image.new("RGB", (W, H), paper)
    d = ImageDraw.Draw(img)
    # Full-height identity rail, no boxed dashboard.
    d.rectangle((0, 0, 520, 668), fill=ink)
    d.rectangle((0, 0, 12, 668), fill=accent)
    d.line((56, 119, 464, 119), fill=_mix(ink, WHITE, 0.20), width=2)
    _text(d, (56, 66), "PLAYER AUCTION", 24, WHITE, "lm")
    _text(d, (464, 66), "LIVE", 19, _mix(accent, WHITE, 0.55), "rm")
    _portrait_tile(img, data.get("avatar"), data["name"], (64, 155, 456, 547),
                   _player_color(data["name"]), ink)
    d = ImageDraw.Draw(img)
    _text(d, (64, 595), "LOT NUMBER", 17, _mix(ink, WHITE, 0.55), "lm")
    _fit_text(d, (456, 605), f"{data['lot']:02d} / {data['total']:02d}", 260, 38, WHITE, "rm")
    # Main editorial area: one clear price, no duplicated price panels.
    _fit_text(d, (580, 62), str(data["auction"]).upper(), 760, 25, ink, kind="bold")
    _text(d, (1540, 62), "ON THE BLOCK", 22, accent, "rm")
    d.line((580, 105, 1540, 105), fill=pale, width=2)
    _text(d, (580, 160), "NOW BIDDING ON", 18, accent, "lm")
    _fit_text(d, (580, 241), data["name"], 960, 92, ink, minimum=28)
    tags = "  /  ".join(str(x) for x in (data.get("pos"), ("PREV: " + str(data["prev_team"])) if data.get("prev_team") else None) if x)
    if tags:
        _fit_text(d, (582, 312), tags, 950, 23, muted, kind="bold")
    d.line((580, 353, 1540, 353), fill=pale, width=2)
    _text(d, (580, 391), "OPENING PRICE", 19, muted, "lm")
    _fit_text(d, (580, 469), short(data["base"]), 455, 112, ink)
    _fit_text(d, (584, 536), f"{data['base']:,} {data.get('currency_display', 'HCG')}", 455, 23, muted, kind="bold")
    d.line((1060, 390, 1060, 553), fill=pale, width=2)
    _text(d, (1090, 415), "BID STEP", 18, muted, "lm")
    _fit_text(d, (1090, 485), short(data.get("step") or 0), 206, 52, accent)
    _text(d, (1330, 415), "BID TIMER", 18, muted, "lm")
    _fit_text(d, (1330, 485), str(data.get("clock") or "15s"), 210, 52, ink)
    d.rectangle((580, 577, 1540, 640), fill=_mix(paper, accent, 0.10))
    _fit_text(d, (600, 608), "HOW TO BID  /  " + (data.get("methods") or "Bidding is closed"), 920, 23, ink, kind="bold")
    # Continuous queue strip, readable even in a mobile thumbnail.
    d.rectangle((0, 668, W, H), fill=_mix(ink, (0, 0, 0), 0.18))
    d.rectangle((0, 668, W, 675), fill=accent)
    _text(d, (56, 713), "UP NEXT", 22, WHITE, "lm")
    nxt = (data.get("upcoming") or [])[:5]
    for i, p in enumerate(nxt):
        x = 56 + i * 303
        if i:
            d.line((x - 19, 752, x - 19, 838), fill=_mix(ink, WHITE, 0.22), width=2)
        _text(d, (x, 762), f"{i + 1:02d}", 16, _mix(accent, WHITE, 0.55), "lm")
        _fit_text(d, (x, 798), p["name"], 270, 27, WHITE)
        _text(d, (x, 832), short(p["base"]), 20, _mix(ink, WHITE, 0.62), "lm")
    if not nxt:
        _text(d, (56, 799), "Last player in the queue", 27, WHITE, "lm")
    _text(d, (56, 877), "GOOGLI MANAGER", 13, _mix(ink, WHITE, 0.58), "lm")
    _fit_text(d, (1540, 877), str(data.get("guild") or "").upper(), 850, 13, _mix(ink, WHITE, 0.58), "rm", "bold", 10)
    return _png(img)


def _render_sold_editorial(data):
    """Signing-announcement composition with team colour, portrait and final price."""
    paper, ink, accent = _auction_palette()
    raw = tuple(data.get("team_color") or accent)
    # Blend extreme role colours to ensure visible lettering and a readable badge.
    team = _mix(raw, paper, 0.28)
    deep = _mix(ink, raw, 0.22)
    soft = _mix(ink, WHITE, 0.64)
    img = Image.new("RGB", (W, H), ink)
    d = ImageDraw.Draw(img)
    # Distinct full-bleed signing graphic; no repeated card grid.
    d.polygon([(0, 0), (735, 0), (600, 740), (0, 740)], fill=deep)
    d.polygon([(0, 0), (24, 0), (24, 740), (0, 740)], fill=team)
    d.polygon([(650, 0), (710, 0), (575, 740), (515, 740)], fill=_mix(deep, team, 0.18))
    _fit_text(d, (64, 62), str(data["auction"]).upper(), 1050, 26, WHITE, kind="bold")
    _text(d, (1540, 62), "OFFICIAL AUCTION RESULT", 18, soft, "rm")
    d.line((64, 108, 1540, 108), fill=_mix(ink, WHITE, 0.18), width=2)
    _portrait_tile(img, data.get("avatar"), data["name"], (70, 154, 500, 584),
                   _player_color(data["name"]), ink, radius=24)
    d = ImageDraw.Draw(img)
    _fit_text(d, (70, 638), data["name"], 480, 52, WHITE)
    if data.get("category"):
        _fit_text(d, (72, 691), str(data["category"]).upper(), 470, 20, soft, kind="bold")
    label = "RETAINED" if data.get("retained") else "SOLD"
    _fit_text(d, (730, 229), label, 810, 158, team, minimum=70)
    d.line((730, 326, 1540, 326), fill=_mix(ink, WHITE, 0.24), width=2)
    _text(d, (730, 363), "SIGNED BY", 18, soft, "lm")
    _portrait_tile(img, data.get("team_logo"), data["team"], (730, 389, 816, 475),
                   team, deep, radius=13)
    d = ImageDraw.Draw(img)
    _fit_text(d, (844, 432), data["team"], 696, 57, WHITE, minimum=24)
    _text(d, (730, 513), "FINAL PRICE", 19, soft, "lm")
    _fit_text(d, (730, 587), short(data["price"]), 810, 115, WHITE)
    _fit_text(d, (734, 665), f"{data['price']:,} {data.get('currency_display', 'HCG')}", 805, 24, team, kind="bold")
    # One light transaction strip, distinct from the nomination layout.
    d.rectangle((0, 740, W, H), fill=paper)
    stats = [("BASE PRICE", short(data["base"])), ("TOTAL BIDS", str(data.get("bids") or 0)),
             ("PURSE LEFT", short(data["left"])), ("SQUAD", f"{data['count']}/{data['max']}")]
    for i, (title, value) in enumerate(stats):
        x = 64 + i * 390
        if i:
            d.line((x - 22, 770, x - 22, 850), fill=_mix(paper, ink, 0.19), width=2)
        _text(d, (x, 787), title, 17, _mix(ink, paper, 0.36), "lm")
        _fit_text(d, (x, 831), value, 340, 46, ink)
    _text(d, (64, 877), "GOOGLI MANAGER", 13, _mix(ink, paper, 0.36), "lm")
    _fit_text(d, (1540, 877), str(data.get("guild") or "").upper(), 850, 13, _mix(ink, paper, 0.36), "rm", "bold", 10)
    return _png(img)


# ======================================================================================================== sold / unsold
@_themed
def render_result(data):
    """data: auction, name, category, status('sold'|'unsold'), team, price, base, bids, rtm, retained, left, count, max, avatar"""
    sold = data["status"] == "sold"
    if sold:
        return _render_sold_editorial(data)
    team_color = tuple(data["team_color"]) if data.get("team_color") else None
    accent = (team_color or UP) if sold else DOWN
    color = _player_color(data["name"])
    boxes = [(50, TOP, 790, BOTTOM), (810, TOP, 1550, BOTTOM)]
    c, d = _page(data["auction"], "Result", "SOLD" if sold else "UNSOLD", boxes, [color, accent], badge_color=accent)
    _avatar(c, data.get("avatar"), 420, 330, 130, data["name"], color)
    size = _fit(d, data["name"], 640, 58, 26, "head")
    _title(d, (420, 530), _clip(d, data["name"], 660, size, "head"), size, WHITE, "mm", "head")
    if data.get("category"):
        _pill(d, 420 - int((d.textlength(data["category"].upper(), font=font(20, "bold")) + 36) / 2), 585, data["category"].upper(), 20, fill=_mix(color, _INK, 0.8), fg=color, outline=_mix(color, _INK, 0.35), pad=18, h=42)
    _text(d, (420, 700), f"Base price {short(data['base'])}", 22, MUTED, "mm")
    if data.get("bids"):
        _text(d, (420, 740), f"{data['bids']} bids", 20, DIM, "mm")

    if sold:
        label = "RETAINED" if data.get("retained") else "SOLD"
        _title(d, (1180, 232), label, 76, accent, "mm", "head")
        _text(d, (1180, 312), "TO", 20, MUTED, "mm")
        wide = 660
        if data.get("team_logo"):
            _avatar(c, data["team_logo"], 862, 372, 38, data["team"], accent)
            wide = 540
        tsize = _fit(d, data["team"], wide, 58, 26, "head")
        _title(d, (1190 if data.get("team_logo") else 1180, 372), _clip(d, data["team"], wide + 20, tsize, "head"), tsize, WHITE, "mm", "head")
        _title(d, (1180, 500), short(data["price"]), 100, GOLD, "mm", "head")
        _text(d, (1180, 570), f"{data['price']:,} {data.get('currency_display', 'HCG')}", 22, MUTED, "mm")
        mult = data["price"] / max(1, data["base"])
        _stat(d, 850, 640, 200, "Over base", f"{mult:.1f}x", accent, 36)
        _stat(d, 1070, 640, 200, "Purse left", short(data["left"]), BLUE, 36)
        _stat(d, 1290, 640, 220, "Squad", f"{data['count']}/{data['max']}", VIOLET, 36)
    else:
        _title(d, (1180, 360), "UNSOLD", 92, DOWN, "mm", "head")
        _text(d, (1180, 450), "No team could or would pay the base price.", 22, MUTED, "mm")
        _text(d, (1180, 500), "Stored as unsold. Staff can bring them back later.", 20, DIM, "mm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return _png(c.image)


# ======================================================================================================== squad
@_themed
def render_squad(data):
    """data: auction, team, captain(str), purse, spent, remaining, count, max, rtm, players[{name,category,price,retained}], categories{label:n}"""
    boxes = [(50, TOP, 1060, BOTTOM), (1080, TOP, 1550, BOTTOM)]
    c, d = _page(data["team"], f"{data['auction']}  •  Captain: {data['captain']}", f"{data['count']}/{data['max']} PLAYERS", boxes, [tuple(data["team_color"]) if data.get("team_color") else BLUE, VIOLET])
    players = data["players"]
    _text(d, (82, 184), "SQUAD", 20, BLUE, "lm")
    per_col = 11
    cols = 2 if len(players) > per_col else 1
    colw = 450 if cols == 2 else 900
    shown = players[: per_col * 2]
    for i, p in enumerate(shown):
        col, row = divmod(i, per_col)
        x = 82 + col * (colw + 30)
        y = 232 + row * 52
        color = _player_color(p["name"])
        d.ellipse((x, y - 16, x + 32, y + 16), fill=_mix(color, _INK, 0.7), outline=color, width=2)
        _text(d, (x + 16, y), (p["name"].strip(". _") or "?")[:1].upper(), 17, color, "mm", "head")
        _text(d, (x + 46, y - 8), _clip(d, p["name"], colw - 180, 22), 22, WHITE, "lm")
        tag = " • ".join(t for t in (p.get("category"), "retained" if p.get("retained") else "") if t)
        if tag:
            _text(d, (x + 46, y + 14), _clip(d, tag, colw - 180, 15), 15, MUTED, "lm")
        _text(d, (x + colw - 6, y), short(p["price"]), 24, GOLD, "rm", "head")
    if len(players) > len(shown):
        _text(d, (82, 818), f"+ {len(players) - len(shown)} more", 18, MUTED, "lm")
    if not players:
        _text(d, (82, 260), "No players bought yet.", 24, MUTED, "lm")

    _stat(d, 1110, 184, 410, "Purse left", short(data["remaining"]), UP, 46)
    _stat(d, 1110, 304, 195, "Spent", short(data["spent"]), GOLD, 32)
    _stat(d, 1325, 304, 195, "Slots left", str(max(0, data["max"] - data["count"])), VIOLET, 32)
    _bar(d, 1110, 1520, 438, 14, data["remaining"] / max(1, data["purse"]), UP)
    _text(d, (1110, 480), f"of {short(data['purse'])} total purse", 16, MUTED, "lm")
    cats = data.get("categories") or {}
    if cats:
        _text(d, (1110, 540), "BY CATEGORY", 18, VIOLET, "lm")
    for i, (label, n) in enumerate(list(cats.items())[:7]):
        y = 586 + i * 36
        _text(d, (1112, y), _clip(d, label, 280, 20), 20, WHITE, "lm")
        _text(d, (1520, y), str(n), 22, GOLD, "rm", "head")
    if players:
        top = max(players, key=lambda p: p["price"])
        _text(d, (1110, 836), _clip(d, f"Top buy: {top['name']} ({short(top['price'])})", 410, 16), 16, MUTED, "lm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return _png(c.image)


# ======================================================================================================== summary
@_themed
def render_summary(data):
    """data: auction, teams[{name,count,spent,remaining,purse,max}], top[{name,team,price,base}], sold, unsold, retained, total, avg, war, multiple"""
    boxes = [(50, TOP, 960, BOTTOM), (980, TOP, 1550, BOTTOM)]
    status = "FINAL" if data.get("final") else "LIVE"
    c, d = _page(data["auction"], f"{data['sold']} sold  •  {data['unsold']} unsold  •  {short(data['total'])} spent in total", status, boxes, [BLUE, GOLD])
    _text(d, (82, 184), "TEAMS BY SPEND", 20, BLUE, "lm")
    teams = data["teams"][:11]
    step = min(56, 600 // max(1, len(teams)))
    peak = max([t["spent"] for t in teams] + [1])
    for i, t in enumerate(teams):
        y = 240 + i * step
        _text(d, (84, y), f"{i + 1}", 18, DIM, "lm")
        _text(d, (120, y - 8), _clip(d, t["name"], 330, 23), 23, WHITE, "lm")
        _text(d, (120, y + 14), f"{t['count']}/{t['max']} players  •  {short(t['remaining'])} left", 15, MUTED, "lm")
        _bar(d, 470, 760, y - 6, 12, t["spent"] / peak, BLUE)
        _text(d, (925, y), short(t["spent"]), 25, GOLD, "rm", "head")
    if len(data["teams"]) > len(teams):
        _text(d, (84, 836), f"+ {len(data['teams']) - len(teams)} more teams", 16, MUTED, "lm")

    _text(d, (1010, 184), "TOP BUYS", 20, GOLD, "lm")
    for i, p in enumerate(data["top"][:5]):
        y = 236 + i * 62
        _text(d, (1012, y - 10), _clip(d, p["name"], 330, 22), 22, WHITE, "lm")
        _text(d, (1012, y + 14), _clip(d, p["team"], 330, 15), 15, MUTED, "lm")
        _text(d, (1520, y), short(p["price"]), 28, GOLD, "rm", "head")
    if not data["top"]:
        _text(d, (1012, 250), "No sales yet.", 20, MUTED, "lm")
    _stat(d, 1010, 560, 245, "Average price", short(data["avg"]), UP, 34)
    _stat(d, 1275, 560, 245, "Retained", str(data["retained"]), VIOLET, 34)
    war, mult = data.get("war"), data.get("multiple")
    if war:
        _text(d, (1012, 700), _clip(d, f"Hottest battle: {war['name']} ({war['bids']} bids)", 510, 18), 18, WHITE, "lm")
    if mult and mult["base"] and mult["price"] > mult["base"]:
        _text(d, (1012, 736), _clip(d, f"Biggest jump: {mult['name']} {mult['price'] / mult['base']:.1f}x base", 510, 18), 18, WHITE, "lm")
    _text(d, (1012, 790), f"{data['left']} still to come", 16, MUTED, "lm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return _png(c.image)
