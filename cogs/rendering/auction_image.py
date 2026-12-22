"""Picture cards for the auction: the player on the block, SOLD / UNSOLD, a team squad, and the final summary.

Every render_* takes plain dicts (built in cogs/teams/auction.py) and returns PNG bytes.
"""
import threading

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from cogs.rendering import premium_image as art
from cogs.rendering.report_frame import panel, report_png
from cogs.teams.auctioncore import short
from cogs.rendering.ballstats_image import _player_color
from cogs.stocks_image import BLUE, DOWN, GOLD, UP, VIOLET, _INK
from cogs.rendering.teaminfo_image import DIM, MUTED, WHITE, _clip, _fit, _mix, _pill, _text, font
from cogs.rendering.versus_image import _footer, _title

TOP, BOTTOM = 150, 852


W, H = 1600, 900
EMERALD = (46, 204, 150)


THEMES = {
    1: dict(accent=(83, 145, 210), panel=(17, 22, 33), edge=(42, 52, 72)),
    2: dict(accent=(89, 194, 132), panel=(15, 40, 32), edge=(37, 80, 67)),
    3: dict(accent=(169, 121, 232), panel=(28, 20, 43), edge=(72, 56, 95)),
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
    """Draft cards use quieter surfaces while retaining all three saved theme choices."""

    def __init__(self, accent):
        theme = _th()
        self.accent = art.mix(theme["accent"], accent, .42)
        self.image = art.backdrop((W, H), self.accent).copy()
        if getattr(_current, "number", 1) == 2:
            art.spot(self.image, (1190, 400), (780, 680), (34, 103, 76), .51)
        self.d = ImageDraw.Draw(self.image)


def _page(title, subtitle, badge, boxes, colors, *, badge_color=GOLD):
    c = _Stage(colors[0])
    panel(c.image, (50, 22, 1550, 127), c.accent, radius=15, featured=True, shadow=False)
    for box, color in zip(boxes, colors):
        panel(c.image, box, color, radius=19, featured=True)
    d = c.d
    art.put(d, (83, 46), title, 39, art.WHITE, "lt", "heavy", width=1080, minimum=23)
    art.caption(d, (84, 99), subtitle, 17, art.MUTED, width=1060)
    if badge:
        art.put(d, (1521, 69), badge, 25, art.mix(badge_color, art.WHITE, .21), "rm", "heavy", width=290)
    return c, d


def _avatar(c, data, cx, cy, r, name, color):
    """Round picture of the player (their Discord avatar) or a coloured initial."""
    art.avatar(c.image, (cx, cy), 2 * r, str(name), color, data)


def _bar(d, x1, x2, y, h, share, color):
    d.rounded_rectangle((x1, y, x2, y + h), radius=h // 2, fill=_mix(_INK, WHITE, 0.12))
    share = max(0.0, min(1.0, share))
    if share > 0.01:
        d.rounded_rectangle((x1, y, x1 + max(h, int((x2 - x1) * share)), y + h), radius=h // 2, fill=color)


def _stat(d, x, y, w, label, value, color, size=40):
    d.line((x + 12, y + 8, x + w - 12, y + 8), fill=art.mix((34, 41, 55), color, .28))
    art.caption(d, (x + 12, y + 23), label.upper(), 15, art.MUTED, width=w - 26)
    art.put(d, (x + 12, y + 49), value, size, color, "lt", "heavy", width=w - 26, minimum=19)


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


@_themed
def render_lot(data):
    """The card posted when a player comes up (same layout as always, with extra polish).
    It is posted once and never redrawn, so nothing on it can go stale.

    data: auction, name, pos, base, prev_team, lot, total, avatar, upcoming[{name,base}], step, clock, methods, currency_display"""
    color = _player_color(data["name"])
    cur = data.get("currency_display", "HCG")
    boxes = [(50, TOP, 900, BOTTOM), (920, TOP, 1550, 560), (920, 580, 1550, BOTTOM)]
    badge = f"LOT {data['lot']} / {data['total']}"
    c, d = _page(data["auction"], "Now on the block", badge, boxes, [color, GOLD, EMERALD])
    # soft light behind the player and behind the price
    _glow(c, 250, 330, 230, color, 0.23)
    d = c.d
    _avatar(c, data.get("avatar"), 220, 348, 123, data["name"], color)
    name = data["name"]
    art.put(d, (377, 294), name, 60, art.WHITE, "lt", "heavy", width=486, minimum=24)
    if data.get("pos"):
        art.caption(d, (379, 373), str(data["pos"]).upper(), 20, BLUE, width=476)
    if data.get("prev_team"):
        art.caption(d, (379, 422), "PREVIOUS TEAM", 15, art.DIM)
        art.put(d, (379, 450), data["prev_team"], 26, art.WHITE, "lt", "heavy", width=476, minimum=17)
    d.line((90, 580, 860, 580), fill=_th()["edge"], width=2)
    d.rounded_rectangle((90, 579, 190, 582), radius=2, fill=EMERALD)
    _text(d, (90, 624), "HOW TO BID", 16, EMERALD, "lm")
    _text(d, (90, 668), _clip(d, data.get("methods") or "Bidding is closed", 760, 26), 26, WHITE, "lm")
    art.caption(d, (90, 767), "DRAFT PROGRESS", 17, art.DIM)
    _bar(d, 90, 860, 799, 12, data["lot"] / max(1, data["total"]), GOLD)

    # right: the rules of this lot (static on purpose, see the docstring)
    _text(d, (954, 198), "OPENING PRICE", 18, GOLD, "lm")
    _title(d, (954, 280), short(data["base"]), 112, WHITE, "lm", "head")
    _text(d, (956, 352), f"{data['base']:,} {cur}", 18, DIM, "lm")
    _stat(d, 954, 385, 190, "Bid step", short(data.get("step") or 0), EMERALD, 30)
    _stat(d, 1170, 385, 190, "Clock", str(data.get("clock") or "15s"), BLUE, 30)
    _text(d, (954, 532), _clip(d, "Every bid restarts the clock. Sold when it runs out.", 590, 17), 17, MUTED, "lm")
    _text(d, (954, 622), "UP NEXT", 16, BLUE, "lm")
    nxt = (data.get("upcoming") or [])[:5]
    for i, p in enumerate(nxt):
        y = 668 + i * 38
        if i:
            d.line((956, y - 19, 1520, y - 19), fill=_mix(_th()["panel"], WHITE, 0.07), width=1)
        d.ellipse((954, y - 11, 976, y + 11), fill=_mix(BLUE, _INK, 0.8), outline=_mix(BLUE, _INK, 0.45))
        _text(d, (965, y), f"{i + 1}", 14, BLUE, "mm")
        _text(d, (990, y), _clip(d, p["name"], 360, 21), 21, WHITE, "lm")
        _text(d, (1520, y), short(p["base"]), 21, MUTED, "rm", "head")
    if not nxt:
        _text(d, (956, 680), "Last player in the queue", 20, MUTED, "lm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return report_png(c.image, "PLAYER DRAFT", data.get("guild"), c.accent)


@_themed
def render_result(data):
    """data: auction, name, category, status('sold'|'unsold'), team, team_color, team_logo, price, base, bids, retained,
    left, count, max, avatar, currency_display"""
    sold = data["status"] == "sold"
    team_color = tuple(data["team_color"]) if data.get("team_color") else None
    accent = (team_color or UP) if sold else DOWN
    color = _player_color(data["name"])
    cur = data.get("currency_display", "HCG")
    boxes = [(50, TOP, 790, BOTTOM), (810, TOP, 1550, BOTTOM)]
    c, d = _page(data["auction"], "Result", "SOLD" if sold else "UNSOLD", boxes, [color, accent], badge_color=accent)
    _glow(c, 420, 330, 210, accent if sold else (90, 90, 100), 0.45 if sold else 0.22)
    if sold:
        _glow(c, 1180, 500, 170, GOLD, 0.26)
    d = c.d
    _avatar(c, data.get("avatar"), 420, 330, 130, data["name"], color if sold else _mix(color, (110, 110, 120), 0.6))
    size = _fit(d, data["name"], 640, 58, 26, "head")
    _title(d, (420, 530), _clip(d, data["name"], 660, size, "head"), size, WHITE, "mm", "head")
    if data.get("category"):
        _pill(d, 420 - int((d.textlength(data["category"].upper(), font=font(20, "bold")) + 36) / 2), 585, data["category"].upper(), 20, fill=_mix(color, _INK, 0.8), fg=color,
              outline=_mix(color, _INK, 0.4), pad=18, h=40)
    _text(d, (420, 700), f"Base price {short(data['base'])}", 22, MUTED, "mm")
    if data.get("bids"):
        _text(d, (420, 740), f"{data['bids']} bids", 20, DIM, "mm")

    if sold:
        _stamp(c, "RETAINED" if data.get("retained") else "SOLD", (1180, 236), accent, 84, 0)
        d = c.d
        _text(d, (1180, 322), "TO", 20, MUTED, "mm")
        wide = 660
        if data.get("team_logo"):
            _avatar(c, data["team_logo"], 862, 380, 38, data["team"], accent)
            wide = 540
        tsize = _fit(d, data["team"], wide, 58, 26, "head")
        _title(d, (1190 if data.get("team_logo") else 1180, 380), _clip(d, data["team"], wide + 20, tsize, "head"), tsize, WHITE, "mm", "head")
        _title(d, (1180, 500), short(data["price"]), 100, GOLD, "mm", "head")
        _text(d, (1180, 570), f"{data['price']:,} {cur}", 22, MUTED, "mm")
        mult = data["price"] / max(1, data["base"])
        _stat(d, 850, 640, 200, "Over base", f"{mult:.1f}x", accent, 36)
        _stat(d, 1070, 640, 200, "Purse left", short(data["left"]), BLUE, 36)
        _stat(d, 1290, 640, 220, "Squad", f"{data['count']}/{data['max']}", VIOLET, 36)
    else:
        _stamp(c, "UNSOLD", (1180, 330), DOWN, 100, 0)
        d = c.d
        _text(d, (1180, 450), "No team could or would pay the base price.", 22, MUTED, "mm")
        _text(d, (1180, 500), "Stored as unsold. Staff can bring them back later.", 20, DIM, "mm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return report_png(c.image, "PLAYER DRAFT", data.get("guild"), c.accent)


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
    return report_png(c.image, "PLAYER DRAFT", data.get("guild"), c.accent)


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
    return report_png(c.image, "PLAYER DRAFT", data.get("guild"), c.accent)
