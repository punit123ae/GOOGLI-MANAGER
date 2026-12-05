"""Picture cards for the auction: the player on the block, SOLD / UNSOLD, a team squad, and the final summary.

Every render_* takes plain dicts (built in cogs/auction.py) and returns PNG bytes.
"""
import io

from PIL import Image, ImageDraw

from .auctioncore import short
from .awards import _tile_glass
from .ballstats_image import _player_color
from .stocks_image import BLUE, DOWN, GOLD, UP, VIOLET, _INK
from .teaminfo_image import DIM, MUTED, WHITE, _clip, _fit, _mix, _pill, _text, font
from .versus_image import _Canvas, _footer, _png, _title

TOP, BOTTOM = 150, 852


def _page(title, subtitle, badge, boxes, colors, accent_a=BLUE, accent_b=VIOLET, badge_color=GOLD):
    c = _Canvas(accent_a, accent_b)
    c.card((50, 22, 1550, 128), 26, 170)
    for box in boxes:
        c.card(box, 26, 150)
    d = c.seal()
    _tile_glass(c, (50, 22, 1550, 128), accent_a)
    for box, color in zip(boxes, colors):
        _tile_glass(c, box, color)
    _title(d, (82, 52), _clip(d, title, 1050, 38, "head"), 38, WHITE, "lm", "head")
    _text(d, (82, 98), _clip(d, subtitle, 1100, 17, "bold"), 17, MUTED, "lm", "bold")
    if badge:
        width = d.textlength(badge, font=font(18, "bold")) + 40
        _pill(d, int(1550 - 30 - width), 50, badge, 18, fill=_mix(badge_color, _INK, 0.85), fg=badge_color, outline=_mix(badge_color, _INK, 0.4), pad=20, h=44)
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
def render_lot(data):
    """data: auction, name, category, pos, base, prev_team, lot, total, round, rounds, avatar, upcoming[{name,base,category}], teams[{name,remaining,purse,count,max}]"""
    color = _player_color(data["name"])
    boxes = [(50, TOP, 930, BOTTOM), (950, TOP, 1550, 470), (950, 490, 1550, BOTTOM)]
    badge = f"LOT {data['lot']} / {data['total']}"
    sub = f"Round {data['round']} of {data['rounds']}" if data.get("rounds", 1) > 1 else "Live auction"
    c, d = _page(data["auction"], sub, badge, boxes, [color, BLUE, VIOLET])
    _avatar(c, data.get("avatar"), 280, 360, 150, data["name"], color)
    name = data["name"]
    size = _fit(d, name, 400, 76, 26, "head")
    _title(d, (490, 280), _clip(d, name, 410, size, "head"), size, WHITE, "lm", "head")
    x = 490
    if data.get("category"):
        x += _pill(d, x, 330, data["category"].upper(), 20, fill=_mix(color, _INK, 0.8), fg=color, outline=_mix(color, _INK, 0.35), pad=18, h=42) + 12
    if data.get("pos"):
        _pill(d, x, 330, str(data["pos"]).upper(), 20, fill=_mix(BLUE, _INK, 0.85), fg=BLUE, outline=_mix(BLUE, _INK, 0.4), pad=18, h=42)
    _text(d, (490, 430), "BASE PRICE", 18, MUTED, "lm")
    _title(d, (490, 490), short(data["base"]), 84, GOLD, "lm", "head")
    _text(d, (490, 552), f"{data['base']:,} {data.get('currency_display', 'HCG')}", 20, MUTED, "lm")
    if data.get("prev_team"):
        _pill(d, 90, 700, f"PREVIOUS TEAM: {data['prev_team'].upper()}", 20, fill=_mix(GOLD, _INK, 0.88), fg=GOLD, outline=_mix(GOLD, _INK, 0.45), pad=20, h=44)
    _text(d, (90, 800), "Bid with the buttons, `+b`, or just type a number.", 20, MUTED, "lm")

    _text(d, (980, 184), "UP NEXT", 20, BLUE, "lm")
    for i, p in enumerate((data.get("upcoming") or [])[:5]):
        y = 232 + i * 46
        _text(d, (982, y), f"{i + 1}", 18, DIM, "lm")
        _text(d, (1015, y), _clip(d, p["name"], 330, 22), 22, WHITE, "lm")
        _text(d, (1520, y), short(p["base"]), 22, GOLD, "rm", "head")
    if not data.get("upcoming"):
        _text(d, (982, 240), "Last player of this round", 20, MUTED, "lm")

    teams = data.get("teams") or []
    _text(d, (980, 524), "TEAM PURSES", 20, VIOLET, "lm")
    rows = teams[:8]
    step = min(40, 290 // max(1, len(rows)))
    for i, t in enumerate(rows):
        y = 575 + i * step
        _text(d, (982, y), _clip(d, t["name"], 230, 19), 19, WHITE, "lm")
        _bar(d, 1225, 1395, y - 6, 12, t["remaining"] / max(1, t["purse"]), VIOLET)
        _text(d, (1520, y), f"{short(t['remaining'])}  {t['count']}/{t['max']}", 18, MUTED, "rm")
    _footer(c, "Googli Manager auction", data.get("guild"))
    return _png(c.image)


# ======================================================================================================== sold / unsold
def render_result(data):
    """data: auction, name, category, status('sold'|'unsold'), team, price, base, bids, rtm, retained, left, count, max, avatar"""
    sold = data["status"] == "sold"
    accent = GOLD if data.get("rtm") else (UP if sold else DOWN)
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
        tsize = _fit(d, data["team"], 660, 58, 26, "head")
        _title(d, (1180, 372), _clip(d, data["team"], 680, tsize, "head"), tsize, WHITE, "mm", "head")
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
def render_squad(data):
    """data: auction, team, captain(str), purse, spent, remaining, count, max, rtm, players[{name,category,price,retained}], categories{label:n}"""
    boxes = [(50, TOP, 1060, BOTTOM), (1080, TOP, 1550, BOTTOM)]
    c, d = _page(data["team"], f"{data['auction']}  •  Captain: {data['captain']}", f"{data['count']}/{data['max']} PLAYERS", boxes, [BLUE, VIOLET])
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
