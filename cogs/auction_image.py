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


# ======================================================================================================== on the block
@_themed
def render_lot(data):
    """data: auction, name, pos, base, prev_team, lot, total, round, rounds, avatar, upcoming[{name,base}], teams[...],
    bid (current amount, 0 = none), leader (team name), next_bid, recent[{team,amount}], methods (text), currency_display"""
    color = _player_color(data["name"])
    cur = data.get("currency_display", "HCG")
    boxes = [(50, TOP, 900, BOTTOM), (920, TOP, 1550, 560), (920, 580, 1550, BOTTOM)]
    badge = f"LOT {data['lot']} / {data['total']}"
    sub = f"Round {data['round']} of {data['rounds']}" if data.get("rounds", 1) > 1 else "Live auction"
    c, d = _page(data["auction"], sub, badge, boxes, [color, GOLD, EMERALD])
    _avatar(c, data.get("avatar"), 250, 330, 140, data["name"], color)
    name = data["name"]
    size = _fit(d, name, 470, 70, 26, "head")
    _title(d, (440, 290), _clip(d, name, 450, size, "head"), size, WHITE, "lm", "head")
    x = 440
    if data.get("pos"):
        x += _pill(d, x, 345, str(data["pos"]).upper(), 20, fill=_mix(BLUE, _INK, 0.85), fg=BLUE, outline=_mix(BLUE, _INK, 0.4), pad=18, h=42) + 12
    if data.get("prev_team"):
        _pill(d, x, 345, "PREV " + str(data["prev_team"]).upper(), 18, fill=_mix(GOLD, _INK, 0.88), fg=GOLD, outline=_mix(GOLD, _INK, 0.45), pad=16, h=42)
    _text(d, (440, 440), "BASE PRICE", 16, MUTED, "lm")
    _title(d, (440, 490), short(data["base"]), 64, WHITE, "lm", "head")
    _text(d, (440, 540), f"{data['base']:,} {cur}", 18, DIM, "lm")
    d.line((90, 560, 860, 560), fill=_th()["edge"], width=2)
    _text(d, (90, 604), "HOW TO BID", 16, EMERALD, "lm")
    _text(d, (90, 646), _clip(d, data.get("methods") or "Bidding is closed", 760, 24), 24, WHITE, "lm")
    _text(d, (90, 800), f"Round {data['round']}  |  {data['lot']} of {data['total']} players", 17, DIM, "lm")

    bid = data.get("bid") or 0
    _text(d, (954, 198), "CURRENT BID" if bid else "OPENING PRICE", 18, GOLD, "lm")
    _title(d, (954, 280), short(bid or data["base"]), 112, GOLD if bid else WHITE, "lm", "head")
    _text(d, (956, 352), f"{(bid or data['base']):,} {cur}", 18, DIM, "lm")
    if data.get("leader"):
        lc = tuple(data.get("leader_color") or EMERALD)
        px = 954
        if data.get("leader_logo"):
            _avatar(c, data["leader_logo"], 954 + 30, 408, 26, data["leader"], lc)
            px = 954 + 72
        _pill(d, px, 384, "LEADING: " + str(data["leader"]).upper()[:24], 22, fill=_mix(lc, _INK, 0.82), fg=lc, outline=_mix(lc, _INK, 0.35), pad=20, h=48)
    else:
        _text(d, (956, 408), "Waiting for the first bid", 22, MUTED, "lm")
    _text(d, (1520, 200), "NEXT BID", 16, MUTED, "rm")
    _text(d, (1520, 236), short(data.get("next_bid") or 0), 34, WHITE, "rm", "head")
    recent = (data.get("recent") or [])[:3]
    for i, r in enumerate(recent):
        y = 470 + i * 28
        _text(d, (956, y), _clip(d, r["team"], 300, 19), 19, WHITE if i == 0 else MUTED, "lm")
        _text(d, (1520, y), short(r["amount"]), 19, GOLD if i == 0 else MUTED, "rm", "head")

    _text(d, (954, 622), "UP NEXT", 16, BLUE, "lm")
    nxt = (data.get("upcoming") or [])[:5]
    for i, p in enumerate(nxt):
        y = 668 + i * 38
        _text(d, (956, y), f"{i + 1}", 16, DIM, "lm")
        _text(d, (990, y), _clip(d, p["name"], 360, 21), 21, WHITE, "lm")
        _text(d, (1520, y), short(p["base"]), 21, MUTED, "rm", "head")
    if not nxt:
        _text(d, (956, 680), "Last player of this round", 20, MUTED, "lm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return _png(c.image)


# ======================================================================================================== sold / unsold
@_themed
def render_result(data):
    """data: auction, name, category, status('sold'|'unsold'), team, price, base, bids, rtm, retained, left, count, max, avatar"""
    sold = data["status"] == "sold"
    team_color = tuple(data["team_color"]) if data.get("team_color") else None
    accent = GOLD if data.get("rtm") else (team_color or UP) if sold else DOWN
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
        label = "RIGHT TO MATCH" if data.get("rtm") else ("RETAINED" if data.get("retained") else "SOLD")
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
        _text(d, (1180, 500), "Unsold players come back in the next round.", 20, DIM, "mm")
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
    _stat(d, 1325, 304, 195, "RTM cards", str(data.get("rtm", 0)), VIOLET, 32)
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
