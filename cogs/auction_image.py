"""Picture cards for the auction: the player on the block, SOLD / UNSOLD, a team squad, and the final summary.

Every render_* takes plain dicts (built in cogs/auction.py) and returns PNG bytes.
"""
import io
import math
import threading

from PIL import Image, ImageChops, ImageDraw, ImageFilter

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


def _sq_avatar(c, data, cx, cy, size, name, color, frame=GOLD, gray=False):
    """The player's picture in a rounded square with gold corner brackets (no circle, no panel)."""
    half = size // 2
    box = (cx - half, cy - half, cx + half, cy + half)
    c.d.rounded_rectangle((box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10), radius=34, fill=_mix(frame, _INK, 0.72))
    tile = None
    if data:
        try:
            tile = Image.open(io.BytesIO(data)).convert("RGB").resize((size, size), Image.LANCZOS)
        except Exception:
            tile = None
    if tile is None:
        tile = Image.new("RGB", (size, size), _mix(color, _INK, 0.65))
        ImageDraw.Draw(tile).text((half, half), (str(name).strip(". _") or "?")[:1].upper(), font=font(int(size * 0.55), "head"), fill=color, anchor="mm")
    if gray:
        tile = ImageChops.blend(tile, Image.new("RGB", (size, size), (70, 70, 80)), 0.55)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=26, fill=255)
    c.image.paste(tile, (box[0], box[1]), mask)
    c.d = ImageDraw.Draw(c.image)
    arm = 46
    for (x, y, dx, dy) in ((box[0] - 14, box[1] - 14, 1, 1), (box[2] + 14, box[1] - 14, -1, 1), (box[0] - 14, box[3] + 14, 1, -1), (box[2] + 14, box[3] + 14, -1, -1)):
        c.d.line((x, y, x + dx * arm, y), fill=frame, width=7)
        c.d.line((x, y, x, y + dy * arm), fill=frame, width=7)


def _spotlight(c, cx, color, strength=0.20):
    """A cone of stage light falling from the top of the card onto the player."""
    layer = Image.new("RGB", (W, H), (0, 0, 0))
    ImageDraw.Draw(layer).polygon([(cx - 60, 0), (cx + 60, 0), (cx + 520, H), (cx - 520, H)], fill=_mix((0, 0, 0), color, strength))
    c.image.paste(ImageChops.add(c.image, layer.filter(ImageFilter.GaussianBlur(40))))
    c.d = ImageDraw.Draw(c.image)


def _watermark(c, text, center, color, size=560):
    """A huge faint number behind the hero, like a jersey."""
    c.d.text(center, str(text), font=font(size, "head"), fill=_mix(_th()["top"], color, 0.16), anchor="mm")


def _ticket(c, box, color):
    """A ticket-shaped card: rounded body with a punched notch on each side."""
    x1, y1, x2, y2 = box
    mid = (y1 + y2) // 2
    c.d.rounded_rectangle(box, radius=20, fill=_th()["panel"], outline=_th()["edge"], width=2)
    for x in (x1, x2):
        c.d.ellipse((x - 16, mid - 16, x + 16, mid + 16), fill=_th()["top"], outline=_th()["edge"], width=2)
    c.d.rectangle((x1 + 28, y1 - 1, x1 + 120, y1 + 4), fill=color)


def _glow(c, cx, cy, radius, color, strength=0.55):
    """Soft coloured light behind something (a player picture, a price)."""
    layer = Image.new("RGB", (W, H), (0, 0, 0))
    ImageDraw.Draw(layer).ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=_mix((0, 0, 0), color, strength))
    c.image.paste(ImageChops.add(c.image, layer.filter(ImageFilter.GaussianBlur(radius // 2))))
    c.d = ImageDraw.Draw(c.image)


def _stamp(c, text, center, color, size=96, angle=-8):
    """A rubber-stamp style word (SOLD / UNSOLD) drawn at a slant with a double border."""
    f = font(size, "head")
    tw = int(c.d.textlength(text, font=f))
    pad = 26
    layer = Image.new("RGBA", (tw + pad * 2 + 20, size + pad * 2 + 10), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    box = (6, 6, layer.width - 7, layer.height - 7)
    ld.rounded_rectangle(box, radius=16, outline=color + (255,), width=6)
    ld.rounded_rectangle((box[0] + 12, box[1] + 12, box[2] - 12, box[3] - 12), radius=10, outline=color + (140,), width=2)
    ld.text((layer.width // 2, layer.height // 2 + 2), text, font=f, fill=color + (255,), anchor="mm")
    layer = layer.rotate(angle, expand=True, resample=Image.BICUBIC)
    c.image.paste(layer, (center[0] - layer.width // 2, center[1] - layer.height // 2), layer)
    c.d = ImageDraw.Draw(c.image)


def _confetti(c, seed, color, count=46):
    import random
    rnd = random.Random(seed)
    palette = [color, GOLD, WHITE, _mix(color, WHITE, 0.5)]
    for _ in range(count):
        x, y = rnd.randint(820, 1530), rnd.randint(165, 560)
        if 870 <= x <= 1500 and 330 <= y <= 560:   # keep the team name and price readable
            continue
        w, h = rnd.randint(5, 12), rnd.randint(8, 18)
        col = _mix(_INK, rnd.choice(palette), rnd.uniform(0.45, 0.9))
        piece = Image.new("RGBA", (h * 2, h * 2), (0, 0, 0, 0))
        ImageDraw.Draw(piece).rectangle((h - w // 2, h // 2, h + w // 2, h + h // 2), fill=col + (255,))
        piece = piece.rotate(rnd.randint(0, 180), resample=Image.BICUBIC)
        c.image.paste(piece, (x, y), piece)
    c.d = ImageDraw.Draw(c.image)


def render_lot(data):
    """The card posted when a player comes up. It is posted once and never redrawn, so nothing on it can go stale.

    data: auction, name, pos, base, prev_team, lot, total, avatar, upcoming[{name,base}], step, clock, methods, currency_display"""
    color = _player_color(data["name"])
    cur = data.get("currency_display", "HCG")
    c, d = _page(data["auction"], "On the block", f"LOT {data['lot']} OF {data['total']}", [], [])
    _spotlight(c, 800, color)
    _watermark(c, data["lot"], (800, 470), color)
    d = c.d
    _glow(c, 800, 360, 230, color, 0.45)
    _sq_avatar(c, data.get("avatar"), 800, 360, 300, data["name"], color)
    d = c.d
    name = str(data["name"])
    size = _fit(d, name, 760, 74, 30, "head")
    _title(d, (800, 586), _clip(d, name, 760, size, "head"), size, WHITE, "mm", "head")
    chips = []
    if data.get("pos"):
        chips.append((str(data["pos"]).upper(), BLUE))
    if data.get("prev_team"):
        chips.append(("PREV  " + str(data["prev_team"]).upper(), GOLD))
    widths = [int(d.textlength(t, font=font(20, "bold"))) + 40 for t, _ in chips]
    x = 800 - (sum(widths) + 14 * (len(chips) - 1)) // 2
    for (t, col), w in zip(chips, widths):
        _pill(d, x, 626, t, 20, fill=_mix(col, _INK, 0.85), fg=col, outline=_mix(col, _INK, 0.4), pad=20, h=44)
        x += w + 14

    # left ticket: the opening price
    _ticket(c, (60, 250, 440, 560), GOLD)
    d = c.d
    _text(d, (250, 312), "BASE PRICE", 18, MUTED, "mm")
    _glow(c, 250, 400, 110, GOLD, 0.20)
    d = c.d
    _title(d, (250, 404), short(data["base"]), _fit(d, short(data["base"]), 310, 96, 48, "head"), GOLD, "mm", "head")
    d.line((100, 470, 400, 470), fill=_th()["edge"], width=2)
    _text(d, (250, 512), f"{data['base']:,} {cur}", 22, DIM, "mm")

    # right ticket: the rules of this lot
    _ticket(c, (1160, 250, 1540, 560), EMERALD)
    d = c.d
    _text(d, (1350, 312), "BID STEP", 18, MUTED, "mm")
    _title(d, (1350, 372), short(data.get("step") or 0), 58, EMERALD, "mm", "head")
    d.line((1200, 430, 1500, 430), fill=_th()["edge"], width=2)
    _text(d, (1350, 468), "CLOCK", 18, MUTED, "mm")
    _title(d, (1350, 520), str(data.get("clock") or "15s"), 46, BLUE, "mm", "head")

    # bottom: what comes next and how to bid
    d.line((60, 720, 1540, 720), fill=_th()["edge"], width=1)
    nxt = (data.get("upcoming") or [])[:4]
    _text(d, (60, 764), "UP NEXT" if nxt else "LAST IN THE QUEUE", 16, BLUE, "lm")
    x = 200
    for p in nxt:
        label = _clip(d, p["name"], 230, 20)
        w = int(d.textlength(label, font=font(20, "bold"))) + 36
        if x + w > 1540:
            break
        d.rounded_rectangle((x, 742, x + w, 786), radius=22, fill=_mix(BLUE, _INK, 0.9), outline=_mix(BLUE, _INK, 0.55), width=2)
        _text(d, (x + w // 2, 764), label, 20, WHITE, "mm")
        x += w + 12
    _text(d, (60, 822), _clip(d, "Bid with  " + (data.get("methods") or "closed"), 1300, 22), 22, MUTED, "lm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return _png(c.image)


# ======================================================================================================== sold / unsold
@_themed
def render_result(data):
    """data: auction, name, status('sold'|'unsold'), team, team_color, team_logo, price, base, bids, retained, left, count, max,
    avatar, currency_display"""
    sold = data["status"] == "sold"
    team_color = tuple(data["team_color"]) if data.get("team_color") else None
    accent = (team_color or UP) if sold else DOWN
    color = _player_color(data["name"])
    cur = data.get("currency_display", "HCG")
    badge = ("RETAINED" if data.get("retained") else "SOLD") if sold else "UNSOLD"
    c, d = _page(data["auction"], "Result", badge, [], [], badge_color=accent)
    # a wash of the winning team's colour sweeping in from the right
    wash = Image.new("RGB", (W, H), (0, 0, 0))
    ImageDraw.Draw(wash).polygon([(820, 130), (W, 130), (W, H), (560, H)], fill=_mix((0, 0, 0), accent, 0.22 if sold else 0.08))
    c.image.paste(ImageChops.add(c.image, wash.filter(ImageFilter.GaussianBlur(30))))
    c.d = ImageDraw.Draw(c.image)
    d = c.d
    d.line((820, 150, 560, H - 40), fill=_mix(accent, _INK, 0.4), width=3)

    # player, left
    _glow(c, 330, 430, 220, accent if sold else (80, 80, 90), 0.38 if sold else 0.2)
    _sq_avatar(c, data.get("avatar"), 330, 430, 340, data["name"], color, frame=GOLD if sold else (130, 130, 140), gray=not sold)
    d = c.d
    size = _fit(d, data["name"], 500, 56, 26, "head")
    _title(d, (330, 690), _clip(d, data["name"], 520, size, "head"), size, WHITE, "mm", "head")
    _text(d, (330, 740), f"Base price  {short(data['base'])}", 22, MUTED, "mm")
    if data.get("bids"):
        _text(d, (330, 776), f"{data['bids']} bids", 20, DIM, "mm")

    if sold:
        _confetti(c, data["name"], accent)
        _stamp(c, "RETAINED" if data.get("retained") else "SOLD", (1190, 262), accent, 100, -6)
        d = c.d
        _text(d, (1190, 356), "TO", 20, MUTED, "mm")
        wide = 640
        if data.get("team_logo"):
            _avatar(c, data["team_logo"], 900, 416, 40, data["team"], accent)
            wide = 520
        tsize = _fit(d, data["team"], wide, 60, 26, "head")
        _title(d, (1210 if data.get("team_logo") else 1190, 416), _clip(d, data["team"], wide + 20, tsize, "head"), tsize, WHITE, "mm", "head")
        _glow(c, 1190, 540, 170, GOLD, 0.30)
        d = c.d
        _title(d, (1190, 544), short(data["price"]), _fit(d, short(data["price"]), 560, 120, 60, "head"), GOLD, "mm", "head")
        _text(d, (1190, 622), f"{data['price']:,} {cur}", 22, MUTED, "mm")
        mult = data["price"] / max(1, data["base"])
        chips = [(f"{mult:.1f}x over base", accent), (f"purse left {short(data['left'])}", BLUE), (f"squad {data['count']}/{data['max']}", VIOLET)]
        widths = [int(d.textlength(t, font=font(22, "bold"))) + 44 for t, _ in chips]
        x = 1190 - (sum(widths) + 14 * (len(chips) - 1)) // 2
        for (t, col), w in zip(chips, widths):
            _pill(d, x, 690, t, 22, fill=_mix(col, _INK, 0.85), fg=col, outline=_mix(col, _INK, 0.4), pad=22, h=50)
            x += w + 14
    else:
        _stamp(c, "UNSOLD", (1190, 380), DOWN, 112, -6)
        d = c.d
        _text(d, (1190, 520), "No team could or would pay the base price.", 24, MUTED, "mm")
        _text(d, (1190, 568), f"Base price  {data['base']:,} {cur}", 22, WHITE, "mm")
        _text(d, (1190, 640), "Staff can bring unsold players back with  +auction startunsolds", 20, DIM, "mm")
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
