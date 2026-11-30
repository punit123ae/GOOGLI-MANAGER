"""Cards for +cs (compare two stocks) and +advice (the stock advisor).

compare {"guild", "a": side, "b": side, "rows": [(label, a_value, b_value, a_text, b_text, kind)], "verdict": {...}}
        side = {"name", "ticker", "avatar", "price", "change", "games", "history": [prices], "unit": coins for one share}
        kind = "hi" (higher is better) | "lo" (lower is better) | "flat" (just compare)
        verdict = {"name", "ticker", "reason", "a_score", "b_score", "side": "a" | "b" | None}

advice  {"guild", "user": {"name", "avatar"}, "risk": "low" | "balanced" | "high", "mode": "balance" | "free",
         "cash", "plan_cost", "left", "buys": [{"name", "ticker", "avatar", "price", "qty", "cost", "score", "tags", "note"}],
         "sells": [{"name", "ticker", "avatar", "shares", "pl", "pl_pct", "action": "SELL" | "HOLD", "why"}],
         "has_holdings": bool}
"""
from .awards import _tile_glass
from .stocks_image import (BLUE, DOWN, GOLD, UP, VIOLET, _INK, _change_pill, _coin, money, pct, signed, tone)
from .teaminfo_image import DIM, MUTED, WHITE, _clip, _fit, _mix, _open, _paste, _pill, _round_image, _text, font
from .versus_image import _Canvas, _footer, _png

RISK_STYLE = {"low": ("LOW RISK", UP), "balanced": ("BALANCED", GOLD), "high": ("HIGH RISK", DOWN)}


def _side_header(c, d, side, x, color, align):
    """Avatar, name, ticker and price for one side of the compare card. align 'l' or 'r'."""
    ring = _round_image(_open(side.get("avatar")), 120, ring=color, ring_w=5, initial=side["name"][:1])
    edge = x if align == "l" else x - ring.size[0]
    _paste(c.image, ring, (edge, 127 - ring.size[1] // 2))
    tx = x + 150 if align == "l" else x - 150
    anchor = "lm" if align == "l" else "rm"
    name = side["name"].upper()
    size = _fit(d, name, 330, 34, 16, "head")
    _text(d, (tx, 74), _clip(d, name, 330, size, "head"), size, WHITE, anchor, "head")
    label = money(side["price"])
    if align == "l":
        _coin(d, tx + 12, 124, 13)
        _text(d, (tx + 36, 124), label, 46, WHITE, "lm", "head")
        _pill(d, tx, 170, side["ticker"], 13, fill=_mix(color, _INK, 0.75), fg=color, pad=14, h=26)
        _change_pill(d, tx + 90, 170, side["change"], h=26, size=14)
    else:
        _coin(d, tx - 12, 124, 13)
        _text(d, (tx - 36, 124), label, 46, WHITE, "rm", "head")
        w = _pill(d, tx - 150, 170, side["ticker"], 13, fill=_mix(color, _INK, 0.75), fg=color, pad=14, h=26)
        _change_pill(d, tx - 290, 170, side["change"], h=26, size=14)


def _lines_chart(c, d, box, a, b):
    """Both price histories on one axis, lined up on the latest game."""
    x1, y1, x2, y2 = box
    series = [(a["history"], BLUE), (b["history"], VIOLET)]
    values = [v for h, _c in series for v in h]
    if not values:
        return
    lo, hi = min(values), max(values)
    pad = max(1.0, (hi - lo) * 0.15)
    lo, hi = lo - pad, hi + pad
    n = max(len(h) for h, _c in series)
    for i in range(5):
        y = y1 + (y2 - y1) * i / 4
        d.line((x1, y, x2, y), fill=_mix(MUTED, _INK, 0.85), width=1)
        _text(d, (x1 + 4, y - 9), money(hi - (hi - lo) * i / 4), 11, DIM, "lm", "bold")
    for hist, color in series:
        pts = []
        for i, v in enumerate(hist):
            gx = x2 - (len(hist) - 1 - i) * ((x2 - x1 - 70) / max(1, n - 1)) if n > 1 else x2
            gy = y2 - (v - lo) / (hi - lo) * (y2 - y1)
            pts.append((gx, gy))
        if len(pts) > 1:
            d.line(pts, fill=color, width=4, joint="curve")
        for px, py in pts[-1:]:
            d.ellipse((px - 7, py - 7, px + 7, py + 7), fill=color, outline=WHITE, width=2)


def render_compare(data):
    a, b = data["a"], data["b"]
    v = data["verdict"]
    c = _Canvas(BLUE, VIOLET)
    c.card((50, 22, 1550, 232), 28, 168)
    c.card((50, 248, 950, 852), 26, 150)
    c.card((966, 248, 1550, 852), 26, 150)
    d = c.seal()
    _tile_glass(c, (50, 22, 1550, 232), BLUE)
    _side_header(c, d, a, 90, BLUE, "l")
    _side_header(c, d, b, 1510, VIOLET, "r")
    d.ellipse((740, 82, 860, 202), fill=_mix(GOLD, _INK, 0.85), outline=GOLD, width=3)
    _text(d, (800, 142), "VS", 40, GOLD, "mm", "head")
    # head to head bars
    _tile_glass(c, (50, 248, 950, 852), BLUE)
    _text(d, (82, 282), "HEAD TO HEAD", 18, BLUE, "lm", "head")
    rows = data["rows"]
    row_h = min(70, int(520 / max(1, len(rows))))
    for i, (label, va, vb, ta, tb, kind) in enumerate(rows):
        y = 316 + i * row_h
        if kind == "hi":
            win = "a" if va > vb else "b" if vb > va else None
        elif kind == "lo":
            win = "a" if va < vb else "b" if vb < va else None
        else:
            win = None
        top = max(abs(va), abs(vb), 1e-9)
        la, lb = int(abs(va) / top * 230), int(abs(vb) / top * 230)
        _text(d, (500, y + 8), label, 13, MUTED, "mm", "head")
        for side, length, color, won, text in (("a", la, BLUE, win == "a", ta), ("b", lb, VIOLET, win == "b", tb)):
            shade = color if (won or win is None) else _mix(color, _INK, 0.45)
            if side == "a":
                d.rounded_rectangle((400 - max(6, length), y + 24, 400, y + 42), radius=9, fill=shade)
                _text(d, (82, y + 33), text, 22, WHITE if won or win is None else MUTED, "lm", "head")
            else:
                d.rounded_rectangle((600, y + 24, 600 + max(6, length), y + 42), radius=9, fill=shade)
                _text(d, (918, y + 33), text, 22, WHITE if won or win is None else MUTED, "rm", "head")
    # price chart + verdict
    _tile_glass(c, (966, 248, 1550, 852), VIOLET)
    _text(d, (998, 282), "PRICE JOURNEY", 18, VIOLET, "lm", "head")
    _text(d, (1518, 282), "LATEST GAME ON THE RIGHT", 11, DIM, "rm", "bold")
    _lines_chart(c, d, (998, 320, 1522, 560), a, b)
    x = 998
    for side, color in ((a, BLUE), (b, VIOLET)):
        d.ellipse((x, 580, x + 14, 594), fill=color)
        _text(d, (x + 22, 587), side["ticker"], 13, WHITE, "lm", "head")
        x += 140
    box = (990, 618, 1526, 828)
    tint = BLUE if v.get("side") == "a" else VIOLET if v.get("side") == "b" else GOLD
    d.rounded_rectangle(box, radius=22, fill=_mix(tint, _INK, 0.88), outline=_mix(tint, _INK, 0.4), width=2)
    _text(d, (1258, 652), "BETTER BUY RIGHT NOW" if v.get("side") else "TOO CLOSE TO CALL", 14, tint, "mm", "head")
    name = v["name"].upper()
    _text(d, (1258, 706), _clip(d, name, 480, _fit(d, name, 480, 40, 20, "head"), "head"), _fit(d, name, 480, 40, 20, "head"), WHITE, "mm", "head")
    _text(d, (1258, 752), _clip(d, v["reason"], 490, 14, "bold"), 14, MUTED, "mm", "bold")
    _text(d, (1258, 790), f"SCORE  {a['ticker']} {v['a_score']:+.1f}   •   {b['ticker']} {v['b_score']:+.1f}", 13, DIM, "mm", "bold")
    _text(d, (1258, 812), f"1 SHARE COSTS  {a['ticker']} {money(a['unit'])}   •   {b['ticker']} {money(b['unit'])}", 11, DIM, "mm", "bold")
    _footer(c, "GOOGLI MANAGER  •  STOCK EXCHANGE  •  COMPARE", data.get("guild"))
    return c.image


def render_compare_png(data):
    return _png(render_compare(data))


# =========================================================================== advisor

def _tag(d, x, y, text, color):
    w = int(d.textlength(text, font=font(11, "head"))) + 20
    d.rounded_rectangle((x, y, x + w, y + 22), radius=11, fill=_mix(color, _INK, 0.82), outline=_mix(color, _INK, 0.45), width=1)
    _text(d, (x + w // 2, y + 11), text, 11, color, "mm", "head")
    return w + 6


def render_advice(data):
    risk_label, risk_color = RISK_STYLE[data["risk"]]
    c = _Canvas(risk_color, BLUE)
    c.card((50, 22, 1550, 232), 28, 168)
    c.card((50, 248, 830, 852), 26, 150)
    c.card((846, 248, 1550, 852), 26, 150)
    d = c.seal()
    _tile_glass(c, (50, 22, 1550, 232), risk_color)
    user = data["user"]
    ring = _round_image(_open(user.get("avatar")), 130, ring=risk_color, ring_w=6, initial=user["name"][:1])
    _paste(c.image, ring, (1514 - ring.size[0], 127 - ring.size[1] // 2))
    _text(d, (86, 78), "STOCK ADVISOR", 48, WHITE, "lm", "head")
    _text(d, (88, 120), f"PICKS FOR {user['name'].upper()}"[:46], 15, MUTED, "lm", "bold")
    x = 88
    x += _pill(d, x, 150, risk_label, 15, fill=_mix(risk_color, _INK, 0.78), fg=risk_color, pad=18, h=34) + 12
    mode = "PLANNED AROUND YOUR BALANCE" if data["mode"] == "balance" else "IGNORING YOUR BALANCE"
    _pill(d, x, 150, mode, 15, fill=_mix(BLUE, _INK, 0.78), fg=BLUE, pad=18, h=34)
    # coin strip
    d.rounded_rectangle((900, 52, 1330, 206), radius=24, fill=_mix(GOLD, _INK, 0.9), outline=_mix(GOLD, _INK, 0.5), width=2)
    cells = [("YOUR COINS", data["cash"], WHITE), ("PLAN COSTS", data["plan_cost"], GOLD), ("COINS LEFT", data["left"], UP)]
    for i, (label, value, col) in enumerate(cells):
        cx = 955 + i * 135
        _text(d, (cx + 5, 92), label, 11, MUTED, "mm", "head")
        _text(d, (cx + 5, 138), money(value) if value is not None else "-", _fit(d, money(value or 0), 120, 28, 14, "head"), col, "mm", "head")
        if data["mode"] != "balance" and i > 0:
            _text(d, (cx + 5, 172), "NOT USED", 10, DIM, "mm", "bold")
    # buys
    _tile_glass(c, (50, 248, 830, 852), UP)
    _text(d, (82, 284), "BUY THESE", 19, UP, "lm", "head")
    _text(d, (798, 284), "BEST FIT FOR YOUR RISK", 11, DIM, "rm", "bold")
    buys = data["buys"]
    if not buys:
        _text(d, (440, 520), data.get("no_buy") or "NOTHING FITS RIGHT NOW", 20, DIM, "mm", "head")
    for i, b in enumerate(buys[:5]):
        y = 318 + i * 106
        d.rounded_rectangle((70, y, 810, y + 98), radius=18, fill=_mix(UP, _INK, 0.93), outline=_mix(UP, _INK, 0.7), width=1)
        _text(d, (92, y + 49), str(i + 1), 26, UP, "mm", "head")
        av = _round_image(_open(b.get("avatar")), 64, ring=UP, ring_w=3, initial=b["name"][:1])
        _paste(c.image, av, (118, y + 49 - av.size[1] // 2))
        _text(d, (204, y + 28), _clip(d, b["name"].upper(), 260, 20, "head"), 20, WHITE, "lm", "head")
        _text(d, (204, y + 52), f"{b['ticker']}  •  {money(b['price'])} EACH", 12, MUTED, "lm", "bold")
        tx = 204
        for text, col in b["tags"][:3]:
            tx += _tag(d, tx, y + 66, text, col)
        label = f"BUY {b['qty']}" if b.get("qty") else "BUY"
        _text(d, (792, y + 30), label, 24, UP, "rm", "head")
        if b.get("cost"):
            _coin(d, 792 - int(d.textlength(money(b["cost"]), font=font(16, "head"))) - 20, y + 60, 8)
            _text(d, (792, y + 60), money(b["cost"]), 16, WHITE, "rm", "head")
        _text(d, (792, y + 82), b["note"][:40], 11, DIM, "rm", "bold")
    # sells
    _tile_glass(c, (846, 248, 1550, 852), DOWN)
    _text(d, (878, 284), "YOUR SHARES: SELL OR HOLD?", 19, DOWN, "lm", "head")
    sells = data["sells"]
    if not sells:
        _text(d, (1198, 520), "YOU HOLD NO SHARES YET" if not data["has_holdings"] else "NOTHING TO REVIEW", 20, DIM, "mm", "head")
    for i, s in enumerate(sells[:5]):
        y = 318 + i * 106
        sell = s["action"] == "SELL"
        col = DOWN if sell else BLUE
        d.rounded_rectangle((866, y, 1530, y + 98), radius=18, fill=_mix(col, _INK, 0.93), outline=_mix(col, _INK, 0.7), width=1)
        av = _round_image(_open(s.get("avatar")), 64, ring=col, ring_w=3, initial=s["name"][:1])
        _paste(c.image, av, (888, y + 49 - av.size[1] // 2))
        _text(d, (972, y + 28), _clip(d, s["name"].upper(), 230, 20, "head"), 20, WHITE, "lm", "head")
        _text(d, (972, y + 52), f"{s['ticker']}  •  {s['shares']} SHARE{'S' if s['shares'] != 1 else ''}", 12, MUTED, "lm", "bold")
        _text(d, (972, y + 76), _clip(d, s["why"], 320, 12, "bold"), 12, DIM, "lm", "bold")
        pill_w = int(d.textlength(s["action"], font=font(15, "head"))) + 36
        d.rounded_rectangle((1512 - pill_w, y + 14, 1512, y + 46), radius=16, fill=_mix(col, _INK, 0.75), outline=col, width=2)
        _text(d, (1512 - pill_w // 2, y + 30), s["action"], 15, col, "mm", "head")
        _text(d, (1512, y + 66), f"{signed(s['pl'])}  ({pct(s['pl_pct'])})", 15, tone(s["pl"]), "rm", "head")
    _footer(c, "GOOGLI MANAGER  •  STOCK ADVISOR  •  FORM AND TREND, NOT A GUARANTEE", data.get("guild"))
    return c.image


def render_advice_png(data):
    return _png(render_advice(data))
