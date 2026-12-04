"""Picture cards for the ball-by-ball match analysis (`+balltrack overs / matchups / moments / afkimpact / report`).

Every render_* takes the plain data built by cogs/ballstats.py plus a `meta` dict
    meta = {"match": 3, "result": "TEAM A won by 2 wickets" | None, "teams": {"ONE": "TEAM A", "TWO": "TEAM B"}, "guild": "Server"}
and returns a PNG (bytes).
"""
import colorsys
import zlib

from .awards import _tile_glass
from .ballparse import AFK_LIMIT, afk_status
from .stocks_image import BLUE, DOWN, GOLD, UP, VIOLET, _INK
from .teaminfo_image import DIM, H, MUTED, W, WHITE, _clip, _fit, _mix, _pill, _text, font
from .versus_image import _Canvas, _footer, _png, _title

PANEL_TOP, PANEL_BOTTOM = 150, 852
SIDE_COLORS = {"ONE": BLUE, "TWO": VIOLET}


def _boxes(n):
    """Card boxes under the header: one full-width card, or two side by side."""
    if n <= 1:
        return [(50, PANEL_TOP, 1550, PANEL_BOTTOM)]
    return [(50, PANEL_TOP, 790, PANEL_BOTTOM), (810, PANEL_TOP, 1550, PANEL_BOTTOM)]


def _team(meta, innings):
    return ((meta.get("teams") or {}).get(innings) or f"INNINGS {innings}").upper()


def _player_color(name):
    hue = (zlib.crc32(name.lower().encode()) % 360) / 360
    r, g, b = colorsys.hsv_to_rgb(hue, 0.55, 1.0)
    return int(r * 255), int(g * 255), int(b * 255)


def _initial(d, x, y, name, r=18):
    color = _player_color(name)
    d.ellipse((x - r, y - r, x + r, y + r), fill=_mix(color, _INK, 0.7), outline=color, width=2)
    _text(d, (x, y), (name.strip(". _") or "?")[:1].upper(), int(r * 0.95), color, "mm", "head")


def _page(meta, title, subtitle, boxes, colors):
    """Canvas with a header card and the content cards, sealed. Returns (canvas, draw)."""
    c = _Canvas(BLUE, VIOLET)
    c.card((50, 22, 1550, 128), 26, 170)
    for box in boxes:
        c.card(box, 26, 150)
    d = c.seal()
    _tile_glass(c, (50, 22, 1550, 128), BLUE)
    for box, color in zip(boxes, colors):
        _tile_glass(c, box, color)
    _title(d, (82, 52), title, 38, WHITE, "lm", "head")
    sub = subtitle
    _text(d, (82, 98), _clip(d, sub, 1100, 17, "bold"), 17, MUTED, "lm", "bold")
    _pill(d, 1550 - 30 - 150, 50, f"MATCH #{meta['match']}", 18, fill=_mix(GOLD, _INK, 0.85), fg=GOLD, outline=_mix(GOLD, _INK, 0.4), pad=20, h=44)
    return c, d


def _subtitle(meta, extra=""):
    parts = [meta.get("result") or "", extra]
    return "  •  ".join(p for p in parts if p) or "Ball-by-ball analysis"


# ======================================================================================================== over by over
def render_overs(tables, meta):
    boxes = _boxes(len(tables))
    colors = [SIDE_COLORS.get(t["innings"], BLUE) for t in tables]
    c, d = _page(meta, "OVER BY OVER", _subtitle(meta, "runs per over, red dots are wickets"), boxes, colors)
    for t, box, color in zip(tables, boxes, colors):
        x1, y1, x2, y2 = box
        _text(d, (x1 + 34, y1 + 40), _clip(d, _team(meta, t["innings"]), 360, 26, "head"), 26, color, "lm", "head")
        total = f"{t['total']}/{t['wickets']}"
        _text(d, (x2 - 34, y1 + 40), total, 46, WHITE, "rm", "head")
        balls = t["balls"]
        rr = t["total"] * 6 / balls if balls else 0
        _text(d, (x2 - 34, y1 + 80), f"{balls // 6}.{balls % 6} OV  •  RR {rr:.1f}", 15, MUTED, "rm", "bold")
        overs = t["overs"]
        left, right, base, top = x1 + 40, x2 - 40, y2 - 190, y1 + 150
        peak = max([o["runs"] for o in overs] + [4])
        peak = ((peak + 3) // 4) * 4                              # a round top so the grid labels are whole numbers
        for i in range(5):                                       # light grid lines with their run values
            y = base - (base - top) * i / 4
            d.line((left, y, right, y), fill=_mix(MUTED, _INK, 0.88), width=1)
            _text(d, (left - 6, y), f"{peak * i // 4}", 11, DIM, "rm", "bold")
        slot = (right - left) / max(1, len(overs))
        bar_w = min(70, int(slot * 0.62))
        for i, o in enumerate(overs):
            cx = left + slot * (i + 0.5)
            h = (base - top) * o["runs"] / peak
            tone = color if o["balls"] == 6 else _mix(color, _INK, 0.45)
            if h < 4:
                h = 4
            d.rounded_rectangle((cx - bar_w / 2, base - h, cx + bar_w / 2, base), radius=8, fill=tone)
            _text(d, (cx, base - h - 14), o["runs"], 20, WHITE, "mm", "head")
            for k in range(o["wickets"]):                        # one red dot per wicket under the bar
                d.ellipse((cx - 8 + (k - (o["wickets"] - 1) / 2) * 20, base + 16, cx + 8 + (k - (o["wickets"] - 1) / 2) * 20, base + 32),
                          fill=DOWN, outline=WHITE, width=1)
            if slot >= 80:
                label = f"OVER {o['over']}" if o["balls"] == 6 else f"OVER {o['over']} ({o['balls']}b)"
            else:                                                # long innings: just the over number, and a * for a part over
                label = f"{o['over']}" if o["balls"] == 6 else f"{o['over']}*"
            _text(d, (cx, base + 52), label, 11 if slot >= 80 else 12, MUTED, "mm", "head")
            if slot >= 52:
                _text(d, (cx, base + 76), f"{o['total']}/{o['wk_total']}", 13, WHITE, "mm", "bold")
            if slot >= 90:
                names = ", ".join(o["bowlers"])
                if names:
                    _text(d, (cx, base + 98), _clip(d, names, int(slot) - 6, 11, "bold"), 11, DIM, "mm", "bold")
        if t["declared"]:
            _text(d, (x1 + 34, y2 - 74), f"{t['declared']} batter(s) declared out for 6 AFK — counted in the wickets above.", 13, MUTED, "lm", "bold")
        if "target" in t:
            won = t["won_chase"]
            tint = UP if won else DOWN
            text = f"TARGET {t['target']}  •  " + ("CHASED DOWN" if won else f"FELL {t['need']} SHORT")
            _pill(d, x1 + 34, y2 - 58, text, 16, fill=_mix(tint, _INK, 0.85), fg=tint, outline=_mix(tint, _INK, 0.4), pad=20, h=38)
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  OVER BY OVER", meta.get("guild"))
    return c.image


# ========================================================================================================== matchups
def render_matchups(rows, meta):
    boxes = _boxes(1)
    c, d = _page(meta, "BATTER VS BOWLER", _subtitle(meta, "every pairing, most balls first"), boxes, [GOLD])
    x1, y1, x2, y2 = boxes[0]
    cols = {"batter": x1 + 40, "bowler": x1 + 470, "balls": x1 + 850, "runs": x1 + 960, "outs": x1 + 1070, "sr": x1 + 1180}
    for key, label in (("batter", "BATTER"), ("bowler", "BOWLER"), ("balls", "BALLS"), ("runs", "RUNS"), ("outs", "OUT"), ("sr", "STRIKE RATE")):
        _text(d, (cols[key] + (55 if key in ("batter", "bowler") else 0), y1 + 44), label, 14, MUTED, "lm" if key in ("batter", "bowler", "sr") else "mm", "head")
    shown = rows[:10]
    if not shown:
        _text(d, ((x1 + x2) // 2, (y1 + y2) // 2), "No batter-vs-bowler data: the balls have no names.", 22, MUTED, "mm", "head")
    row_h = 60
    top_runs = max([r["runs"] for r in shown] + [1])
    for i, r in enumerate(shown):
        y = y1 + 78 + i * row_h
        if i % 2 == 0:
            d.rounded_rectangle((x1 + 24, y, x2 - 24, y + row_h - 6), radius=14, fill=_mix(MUTED, _INK, 0.93))
        mid = y + (row_h - 6) // 2
        _initial(d, cols["batter"] + 18, mid, r["batter"])
        _text(d, (cols["batter"] + 55, mid), _clip(d, r["batter"], 350, 21, "head"), 21, WHITE, "lm", "head")
        _initial(d, cols["bowler"] + 18, mid, r["bowler"])
        _text(d, (cols["bowler"] + 55, mid), _clip(d, r["bowler"], 300, 21, "head"), 21, MUTED, "lm", "head")
        _text(d, (cols["balls"], mid), r["balls"], 24, WHITE, "mm", "head")
        _text(d, (cols["runs"], mid), r["runs"], 24, GOLD if r["runs"] else DIM, "mm", "head")
        if r["outs"]:
            _pill(d, cols["outs"] - 26, mid - 15, "OUT" if r["outs"] == 1 else f"OUT x{r['outs']}", 13, fill=_mix(DOWN, _INK, 0.8), fg=DOWN, pad=10, h=30)
        else:
            _text(d, (cols["outs"], mid), "-", 22, DIM, "mm", "head")
        _text(d, (cols["sr"], mid), f"{r['sr']:.0f}", 22, WHITE, "lm", "head")
        bar = int(130 * r["runs"] / top_runs)
        d.rounded_rectangle((cols["sr"] + 70, mid - 7, cols["sr"] + 70 + 130, mid + 7), radius=7, fill=_mix(MUTED, _INK, 0.85))
        if bar:
            d.rounded_rectangle((cols["sr"] + 70, mid - 7, cols["sr"] + 70 + max(10, bar), mid + 7), radius=7, fill=GOLD)
    if len(rows) > len(shown):
        _text(d, (x2 - 40, y2 - 26), f"+{len(rows) - len(shown)} more pairing(s) not shown", 13, DIM, "rm", "bold")
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  MATCHUPS", meta.get("guild"))
    return c.image


# =========================================================================================================== moments
def _big_tile(d, x, y, w, label, value, color, sub=""):
    d.rounded_rectangle((x, y, x + w, y + 104), radius=20, fill=_mix(color, _INK, 0.88), outline=_mix(color, _INK, 0.5), width=2)
    _text(d, (x + w / 2, y + 32), value, 40, color, "mm", "head")
    _text(d, (x + w / 2, y + 68), label, 13, WHITE, "mm", "head")
    if sub:
        _text(d, (x + w / 2, y + 88), sub, 11, MUTED, "mm", "bold")


def _line(d, x, y, w, label, text, color):
    d.rounded_rectangle((x, y, x + w, y + 62), radius=16, fill=_mix(MUTED, _INK, 0.92))
    d.rounded_rectangle((x, y, x + 8, y + 62), radius=4, fill=color)
    _text(d, (x + 26, y + 20), label, 12, color, "lm", "head")
    _text(d, (x + 26, y + 43), _clip(d, text, w - 50, 18, "head"), 18, WHITE, "lm", "head")


def render_moments(stats, meta):
    boxes = _boxes(len(stats))
    colors = [SIDE_COLORS.get(s["innings"], BLUE) for s in stats]
    c, d = _page(meta, "MOMENTS", _subtitle(meta, "boundaries, dot balls, streaks and the big swings"), boxes, colors)
    from .ballstats import over_ball
    for s, box, color in zip(stats, boxes, colors):
        x1, y1, x2, y2 = box
        w = x2 - x1
        _text(d, (x1 + 34, y1 + 40), _clip(d, _team(meta, s["innings"]), 400, 26, "head"), 26, color, "lm", "head")
        _text(d, (x2 - 34, y1 + 40), f"{s['runs']}/{s['wickets']}", 40, WHITE, "rm", "head")
        gap = 16
        tile_w = (w - 68 - 3 * gap) // 4
        tiles = [("FOURS", s["fours"], BLUE, f"{4 * s['fours']} runs"), ("SIXES", s["sixes"], VIOLET, f"{6 * s['sixes']} runs"),
                 ("DOT BALLS", s["dots"], DOWN, f"{s['dot_pct']:.0f}% of balls"), ("BONUS BALLS", s["bonus"], GOLD, "like 3+3")]
        for i, (label, value, tone, sub) in enumerate(tiles):
            _big_tile(d, x1 + 34 + i * (tile_w + gap), y1 + 90, tile_w, label, value, tone, sub)
        lines = []
        if s["best_over"]:
            o = s["best_over"]
            lines.append(("BEST OVER", f"Over {o['over']}: {o['runs']} runs" + (f", {o['wickets']} wkt" if o["wickets"] else ""), UP))
        if s["quiet_over"]:
            o = s["quiet_over"]
            lines.append(("QUIETEST OVER", f"Over {o['over']}: {o['runs']} run(s)" + (f", {o['wickets']} wkt" if o["wickets"] else ""), BLUE))
        if s["biggest"]:
            b = s["biggest"]
            who = f"{b['batter']} off {b['bowler']}" if b["batter"] else "batter unknown"
            lines.append(("BIGGEST BALL", f"{b['runs']} runs at {over_ball(b['ball'])} ({who})", GOLD))
        if s["dot_run"]:
            lines.append(("LONGEST DOT RUN", f"{s['dot_run'][0]} balls, ending at {over_ball(s['dot_run'][1])}", DOWN))
        if s["wicket_run"]:
            lines.append(("WICKET STREAK", f"{s['wicket_run'][0]} in a row, ending at {over_ball(s['wicket_run'][1])}", DOWN))
        if not lines:
            lines.append(("QUIET INNINGS", "Nothing stands out yet: too few balls.", MUTED))
        for i, (label, text, tone) in enumerate(lines[:6]):
            _line(d, x1 + 34, y1 + 224 + i * 76, w - 68, label, text, tone)
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  MOMENTS", meta.get("guild"))
    return c.image


# ========================================================================================================= AFK impact
def render_afk(rows, meta):
    rows = [r for r in rows if r["notices"] or r["players"]] or rows
    boxes = _boxes(len(rows))
    colors = [SIDE_COLORS.get(r["innings"], BLUE) for r in rows]
    c, d = _page(meta, "AFK IMPACT", _subtitle(meta, f"3 AFKs = retired / replaced, 6 AFKs = out / banned, counted per innings"), boxes, colors)
    for r, box, color in zip(rows, boxes, colors):
        x1, y1, x2, y2 = box
        w = x2 - x1
        _text(d, (x1 + 34, y1 + 40), _clip(d, _team(meta, r["innings"]), 400, 26, "head"), 26, color, "lm", "head")
        _text(d, (x2 - 34, y1 + 40), f"{r['notices']} AFK", 40, WHITE, "rm", "head")
        secs = r["seconds_lost"]
        _text(d, (x2 - 34, y1 + 78), f"~{secs // 60}m {secs % 60:02d}s of waiting", 14, MUTED, "rm", "bold")
        gap = 14
        tile_w = (w - 68 - 2 * gap) // 3
        for i, (label, value, tone) in enumerate((("BATTER RETIRES", r["retired_batters"], GOLD), ("BOWLER REPLACED", r["retired_bowlers"], BLUE),
                                                  ("DECLARED OUT", r["declared_out"], DOWN))):
            _big_tile(d, x1 + 34 + i * (tile_w + gap), y1 + 100, tile_w, label, value, tone)
        _text(d, (x1 + 34, y1 + 238), "PLAYER", 12, MUTED, "lm", "head")
        _text(d, (x2 - 34, y1 + 238), "AFKS (MARKS AT 3 AND 6)", 12, MUTED, "rm", "head")
        if not r["players"]:
            _text(d, (x1 + w // 2, y1 + 360), "Nobody went AFK in this innings.", 20, MUTED, "mm", "head")
        bar_x1, bar_x2 = x1 + 290, x2 - 40
        for i, p in enumerate(r["players"][:8]):
            y = y1 + 268 + i * 72
            mid = y + 28
            _initial(d, x1 + 52, mid, p["name"])
            _text(d, (x1 + 82, mid - 10), _clip(d, p["name"], 190, 18, "head"), 18, WHITE, "lm", "head")
            _text(d, (x1 + 82, mid + 13), p["role"].upper(), 11, MUTED, "lm", "head")
            span = bar_x2 - bar_x1
            d.rounded_rectangle((bar_x1, mid - 9, bar_x2, mid + 9), radius=9, fill=_mix(MUTED, _INK, 0.88))
            fill = min(1.0, p["count"] / (2 * AFK_LIMIT))
            tone = UP if p["count"] < AFK_LIMIT else GOLD if p["count"] < 2 * AFK_LIMIT else DOWN
            d.rounded_rectangle((bar_x1, mid - 9, bar_x1 + max(18, int(span * fill)), mid + 9), radius=9, fill=tone)
            for mark in (AFK_LIMIT,):
                mx = bar_x1 + span * mark / (2 * AFK_LIMIT)
                d.line((mx, mid - 14, mx, mid + 14), fill=WHITE, width=2)
            _text(d, (bar_x2 - 4, mid - 22), afk_status(p["role"], p["count"]), 11, tone, "rm", "bold")
            _text(d, (bar_x1 + max(18, int(span * fill)) + 10, mid), p["count"], 18, WHITE, "lm", "head")
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  AFK IMPACT", meta.get("guild"))
    return c.image


def render_png(kind, data, meta):
    image = {"overs": render_overs, "matchups": render_matchups, "moments": render_moments, "afk": render_afk}[kind](data, meta)
    return _png(image)
