"""Picture cards for the ball-by-ball match analysis (`+balltrack overs / matchups / moments / afkimpact / report`).

Every render_* takes the plain data built by cogs/statistics/ballstats.py plus a `meta` dict
    meta = {"match": 3, "result": "TEAM A won by 2 wickets" | None, "teams": {"ONE": "TEAM A", "TWO": "TEAM B"}, "guild": "Server"}
and returns a PNG (bytes).
"""
import colorsys
import zlib

from cogs.rendering.report_frame import ReportCanvas, panel, report_png
from cogs.statistics.ballparse import AFK_LIMIT, afk_status
from cogs.stocks_image import BLUE, DOWN, GOLD, UP, VIOLET, _INK
from cogs.rendering.teaminfo_image import DIM, H, MUTED, W, WHITE, _clip, _fit, _mix, _pill, _text, font
from cogs.rendering.versus_image import _footer, _title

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
    c = ReportCanvas(BLUE, VIOLET)
    panel(c.image, (50, 22, 1550, 128), BLUE, featured=True, shadow=False)
    for box, color in zip(boxes, colors):
        panel(c.image, box, color, featured=True)
    d = c.d
    _title(d, (82, 52), title, 38, WHITE, "lm", "head")
    sub = subtitle
    _text(d, (82, 98), _clip(d, sub, 1100, 17, "bold"), 17, MUTED, "lm", "bold")
    _pill(d, 1550 - 30 - 150, 50, meta.get("badge") or f"MATCH #{meta['match']}", 18, fill=_mix(GOLD, _INK, 0.85), fg=GOLD, outline=_mix(GOLD, _INK, 0.4), pad=20, h=44)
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
        _text(d, (x1 + 34, y1 + 40), _clip(d, _team(meta, t["innings"]), 500, 26, "head"), 26, color, "lm", "head")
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
def _pair_rows(d, rows, box, title, color, with_matches=False, limit=8):
    """One list of batter-vs-bowler rows inside a card."""
    x1, y1, x2, y2 = box
    w = x2 - x1
    _text(d, (x1 + 34, y1 + 38), title, 24, color, "lm", "head")
    heads = [("BATTER", 34, "lm"), ("BOWLER", 34 + int(w * 0.29), "lm"), ("B", int(w * 0.67), "mm"), ("R", int(w * 0.75), "mm"),
             ("OUT", int(w * 0.83), "mm"), ("SR", int(w * 0.92), "mm")]
    for label, off, anchor in heads:
        _text(d, (x1 + off + (50 if anchor == "lm" else 0), y1 + 82), label, 13, MUTED, anchor, "head")
    shown = rows[:limit]
    if not shown:
        _text(d, ((x1 + x2) // 2, (y1 + y2) // 2), "No data yet.", 20, MUTED, "mm", "head")
    row_h = 66
    for i, r in enumerate(shown):
        y = y1 + 104 + i * row_h
        if i % 2 == 0:
            d.rounded_rectangle((x1 + 20, y, x2 - 20, y + row_h - 6), radius=14, fill=_mix(MUTED, _INK, 0.93))
        mid = y + (row_h - 6) // 2
        _initial(d, x1 + 52, mid, r["batter"], 17)
        _text(d, (x1 + 84, mid), _clip(d, r["batter"], int(w * 0.22), 19, "head"), 19, WHITE, "lm", "head")
        _initial(d, x1 + 34 + int(w * 0.29) + 18, mid, r["bowler"], 17)
        _text(d, (x1 + 34 + int(w * 0.29) + 50, mid), _clip(d, r["bowler"], int(w * 0.22), 19, "head"), 19, MUTED, "lm", "head")
        _text(d, (x1 + int(w * 0.67), mid - (8 if with_matches else 0)), r["balls"], 22, WHITE, "mm", "head")
        if with_matches:
            _text(d, (x1 + int(w * 0.67), mid + 14), f"{r['matches']} match" + ("" if r["matches"] == 1 else "es"), 10, DIM, "mm", "bold")
        _text(d, (x1 + int(w * 0.75), mid), r["runs"], 22, GOLD if r["runs"] else DIM, "mm", "head")
        if r["outs"]:
            _pill(d, x1 + int(w * 0.83) - 24, mid - 14, f"x{r['outs']}", 13, fill=_mix(DOWN, _INK, 0.8), fg=DOWN, pad=14, h=28)
        else:
            _text(d, (x1 + int(w * 0.83), mid), "-", 20, DIM, "mm", "head")
        _text(d, (x1 + int(w * 0.92), mid), f"{r['sr']:.0f}", 20, WHITE, "mm", "head")
    if len(rows) > len(shown):
        _text(d, (x2 - 34, y1 + 38), f"+{len(rows) - len(shown)} more pairing(s)", 14, MUTED, "rm", "bold")


def render_matchups(rows, meta, overall=None):
    """rows: this match's pairings. overall: the same pairings summed over every tracked match (None / one match: not drawn)."""
    two = bool(overall) and meta.get("overall_matches", 0) > 1
    boxes = _boxes(2 if two else 1)
    c, d = _page(meta, "BATTER VS BOWLER", _subtitle(meta, "most balls first" + ("  •  right side: all tracked matches" if two else "")),
                 boxes, [GOLD, VIOLET] if two else [GOLD])
    _pair_rows(d, rows, boxes[0], "THIS MATCH", GOLD, limit=8 if two else 9)
    if two:
        _pair_rows(d, overall, boxes[1], f"ALL {meta['overall_matches']} MATCHES", VIOLET, with_matches=True)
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
    c, d = _page(meta, "MOMENTS", _subtitle(meta, "boundaries, dot balls, streaks, partnerships and the stars"), boxes, colors)
    from cogs.statistics.ballstats import over_ball
    for s, box, color in zip(stats, boxes, colors):
        x1, y1, x2, y2 = box
        w = x2 - x1
        _text(d, (x1 + 34, y1 + 40), _clip(d, _team(meta, s["innings"]), 500, 26, "head"), 26, color, "lm", "head")
        _text(d, (x2 - 34, y1 + 40), f"{s['runs']}/{s['wickets']}", 40, WHITE, "rm", "head")
        gap = 16
        tile_w = (w - 68 - 3 * gap) // 4
        tiles = [("FOURS", s["fours"], BLUE, f"{4 * s['fours']} runs"), ("SIXES", s["sixes"], VIOLET, f"{6 * s['sixes']} runs"),
                 ("DOT BALLS", s["dots"], DOWN, f"{s['dot_pct']:.0f}% of balls"), ("BONUS BALLS", s["bonus"], GOLD, "like 3+3")]
        for i, (label, value, tone, sub) in enumerate(tiles):
            _big_tile(d, x1 + 34 + i * (tile_w + gap), y1 + 90, tile_w, label, value, tone, sub)
        lines = []
        if s["top_batter"]:
            b = s["top_batter"]
            lines.append(("TOP BATTER", f"{b['name']}: {b['runs']} off {b['balls']} (SR {b['sr']:.0f})", UP))
        if s["top_bowler"]:
            b = s["top_bowler"]
            lines.append(("TOP BOWLER", f"{b['name']}: {b['wickets']} wkt, {b['runs']} runs in {b['balls'] // 6}.{b['balls'] % 6} ov", BLUE))
        if s["best_over"]:
            o = s["best_over"]
            lines.append(("BEST OVER", f"Over {o['over']}: {o['runs']} runs" + (f", {o['wickets']} wkt" if o["wickets"] else ""), GOLD))
        if s["quiet_over"]:
            o = s["quiet_over"]
            lines.append(("QUIETEST OVER", f"Over {o['over']}: {o['runs']} run(s)" + (f", {o['wickets']} wkt" if o["wickets"] else ""), MUTED))
        if s["partnership"] and s["partnership"]["balls"] >= 2 and s["partnership"]["names"]:
            p = s["partnership"]
            who = " & ".join(p["names"][:2]) or "unknown pair"
            lines.append(("BEST PARTNERSHIP", f"{who}: {p['runs']} off {p['balls']}", VIOLET))
        if s["dot_run"]:
            lines.append(("LONGEST DOT RUN", f"{s['dot_run'][0]} balls, ending at {over_ball(s['dot_run'][1])}", DOWN))
        if s["wicket_run"]:
            lines.append(("WICKET STREAK", f"{s['wicket_run'][0]} in a row, ending at {over_ball(s['wicket_run'][1])}", DOWN))
        if not lines:
            lines.append(("QUIET INNINGS", "Nothing stands out yet: too few balls.", MUTED))
        for i, (label, text, tone) in enumerate(lines[:7]):
            _line(d, x1 + 34, y1 + 220 + i * 70, w - 68, label, text, tone)
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  MOMENTS", meta.get("guild"))
    return c.image


# ======================================================================================================= numbers used
OUTCOME_COLORS = {"0": (120, 140, 175), "1": (86, 211, 190), "2": BLUE, "3": VIOLET, "4": GOLD, "5": (255, 150, 90), "6": UP, "W": DOWN}


def _donut(d, cx, cy, r, width, counts, total):
    """Ring split by outcome: a thick arc per slice."""
    box = (cx - r, cy - r, cx + r, cy + r)
    d.ellipse(box, outline=_mix(MUTED, _INK, 0.85), width=width)
    if not total:
        return
    start = -90.0
    for k in OUTCOMES:
        n = counts.get(k, 0)
        if not n:
            continue
        sweep = 360.0 * n / total
        d.arc(box, start, start + sweep - (1.2 if sweep > 3 else 0), fill=OUTCOME_COLORS[k], width=width)
        start += sweep


OUTCOMES = ["0", "1", "2", "3", "4", "5", "6", "W"]


def render_usage(rows, meta, role):
    """role "bat": numbers the batters played; "bowl": what the bowlers conceded (W = the numbers matched)."""
    boxes = _boxes(len(rows))
    colors = [SIDE_COLORS.get(r["innings"], BLUE) for r in rows]
    what = "BATTING NUMBERS" if role == "bat" else "BOWLING NUMBERS"
    sub = ("how often each number was played, W = out" if role == "bat" else "what each bowler conceded, W = numbers matched")
    c, d = _page(meta, what, _subtitle(meta, sub), boxes, colors)
    for r, box, color in zip(rows, boxes, colors):
        x1, y1, x2, y2 = box
        w = x2 - x1
        team = _team(meta, r["innings"])
        if role == "bowl":
            team = f"BOWLING IN {team}"
        _text(d, (x1 + 34, y1 + 40), _clip(d, team, 470, 24, "head"), 24, color, "lm", "head")
        _text(d, (x2 - 34, y1 + 40), f"{r['balls']} BALLS", 22, WHITE, "rm", "head")
        total = r["balls"]
        cx, cy = x1 + 150, y1 + 215
        _donut(d, cx, cy, 98, 34, r["counts"], total)
        _text(d, (cx, cy - 8), total, 34, WHITE, "mm", "head")
        _text(d, (cx, cy + 24), "BALLS", 11, MUTED, "mm", "head")
        lx = x1 + 320
        for i, k in enumerate(OUTCOMES):
            y = y1 + 96 + i * 33
            n = r["counts"][k]
            pct = 100 * n / total if total else 0
            d.rounded_rectangle((lx, y + 4, lx + 20, y + 24), radius=6, fill=OUTCOME_COLORS[k])
            _text(d, (lx + 32, y + 14), "OUT" if k == "W" else k, 16, WHITE, "lm", "head")
            bar_x = lx + 92
            bar_len = (x2 - 150) - bar_x
            d.rounded_rectangle((bar_x, y + 9, bar_x + bar_len, y + 19), radius=5, fill=_mix(MUTED, _INK, 0.88))
            if n:
                d.rounded_rectangle((bar_x, y + 9, bar_x + max(8, int(bar_len * n / max(r["counts"].values()))), y + 19), radius=5, fill=OUTCOME_COLORS[k])
            _text(d, (x2 - 108, y + 14), n, 17, WHITE, "rm", "head")
            _text(d, (x2 - 34, y + 14), f"{pct:.0f}%", 15, MUTED, "rm", "bold")
        # per player table
        ty = y1 + 372
        name_w = 168
        col_w = (w - 68 - name_w) // len(OUTCOMES)
        _text(d, (x1 + 34, ty), "PLAYER", 12, MUTED, "lm", "head")
        for i, k in enumerate(OUTCOMES):
            cxk = x1 + 34 + name_w + int(col_w * (i + 0.5))
            _text(d, (cxk, ty), "OUT" if k == "W" else k, 13, OUTCOME_COLORS[k], "mm", "head")
        shown = r["players"][:5]
        if not shown:
            _text(d, (x1 + w // 2, ty + 120), "No attributed balls: batter / bowler unknown.", 17, MUTED, "mm", "head")
        for n_i, p in enumerate(shown):
            y = ty + 20 + n_i * 56
            d.rounded_rectangle((x1 + 20, y, x2 - 20, y + 50), radius=14, fill=_mix(MUTED, _INK, 0.93))
            _initial(d, x1 + 50, y + 25, p["name"], 15)
            _text(d, (x1 + 74, y + 17), _clip(d, p["name"], name_w - 50, 15, "head"), 15, WHITE, "lm", "head")
            _text(d, (x1 + 74, y + 36), f"{p['balls']} ball" + ("" if p["balls"] == 1 else "s"), 11, MUTED, "lm", "bold")
            for i, k in enumerate(OUTCOMES):
                cxk = x1 + 34 + name_w + int(col_w * (i + 0.5))
                n = p["counts"][k]
                share = n / p["balls"] if p["balls"] else 0
                if n:
                    d.rounded_rectangle((cxk - col_w // 2 + 3, y + 5, cxk + col_w // 2 - 3, y + 45), radius=10,
                                        fill=_mix(OUTCOME_COLORS[k], _INK, 0.35 + 0.5 * (1 - min(1, share * 2))))
                _text(d, (cxk, y + 20), n if n else "-", 17, WHITE if n else DIM, "mm", "head")
                if n:
                    _text(d, (cxk, y + 37), f"{share * 100:.0f}%", 10, WHITE, "mm", "bold")
        if len(r["players"]) > len(shown):
            _text(d, (x2 - 34, y2 - 20), f"+{len(r['players']) - len(shown)} more player(s)", 11, DIM, "rm", "bold")
        if r["unattributed"]:
            _text(d, (x1 + 34, y2 - 20), f"{r['unattributed']} ball(s) without a known batter or bowler are not counted", 11, DIM, "lm", "bold")
    _footer(c, f"GOOGLI MANAGER  •  BALL BY BALL  •  {what}", meta.get("guild"))
    return c.image


# ================================================================================================================ worm
def render_worm(rows, meta):
    boxes = _boxes(1)
    c, d = _page(meta, "WORM", _subtitle(meta, "runs after every ball, red dots are wickets"), boxes, [BLUE])
    x1, y1, x2, y2 = boxes[0]
    left, right, top, base = x1 + 90, x2 - 96, y1 + 150, y2 - 80
    max_balls = max([r["balls"] for r in rows] + [6])
    peak = max([r["total"] for r in rows] + [r.get("target", 0) for r in rows] + [8])
    peak = ((peak + 7) // 8) * 8
    for i in range(5):
        y = base - (base - top) * i / 4
        d.line((left, y, right, y), fill=_mix(MUTED, _INK, 0.88), width=1)
        _text(d, (left - 12, y), f"{peak * i // 4}", 13, DIM, "rm", "bold")
    step = 6 if max_balls <= 60 else 12
    for b in range(0, max_balls + 1, step):
        x = left + (right - left) * b / max_balls
        d.line((x, base, x, base + 8), fill=DIM, width=2)
        _text(d, (x, base + 24), f"{b // 6}", 13, DIM, "mm", "bold")
    _text(d, ((left + right) // 2, base + 52), "OVERS", 12, MUTED, "mm", "head")
    endpoints = []
    for k, r in enumerate(rows):
        color = SIDE_COLORS.get(r["innings"], BLUE)
        pts = [(left + (right - left) * b / max_balls, base - (base - top) * t / peak) for b, t in r["points"]]
        if "target" in r:
            ty = base - (base - top) * r["target"] / peak
            for x in range(int(left), int(right), 24):
                d.line((x, ty, x + 12, ty), fill=GOLD, width=2)
            _text(d, (right, ty - 14), f"TARGET {r['target']}", 13, GOLD, "rm", "head")
        if len(pts) > 1:
            d.line(pts, fill=color, width=5, joint="curve")
        for b, t in r["wickets"]:
            x, y = left + (right - left) * b / max_balls, base - (base - top) * t / peak
            d.ellipse((x - 9, y - 9, x + 9, y + 9), fill=DOWN, outline=WHITE, width=2)
        if pts:
            ex, ey = pts[-1]
            d.ellipse((ex - 7, ey - 7, ex + 7, ey + 7), fill=color, outline=WHITE, width=2)
            endpoints.append((ey, ex, r["total"], color))
        lx = left + k * 420
        d.rounded_rectangle((lx, y1 + 52, lx + 34, y1 + 62), radius=5, fill=color)
        wk = len(r["wickets"])
        _text(d, (lx + 46, y1 + 58), f"{_clip(d, _team(meta, r['innings']), 300, 20, 'head')}  {r['total']}/{wk}", 20, WHITE, "lm", "head")
    last_label_y = top - 36
    for ey, ex, total, color in sorted(endpoints):
        label_y = max(ey, last_label_y + 26)
        if label_y != ey:
            d.line((ex + 8, ey, ex + 19, label_y), fill=color, width=2)
        _text(d, (ex + 23, label_y), str(total), 22, WHITE, "lm", "head")
        last_label_y = label_y
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  WORM", meta.get("guild"))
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
        _text(d, (x1 + 34, y1 + 40), _clip(d, _team(meta, r["innings"]), 500, 26, "head"), 26, color, "lm", "head")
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


# ============================================================================================================== player
def _numbers_panel(d, box, counts, total, color, label):
    """Donut + legend for one set of numbers inside a panel (used by the player card)."""
    x1, y1, x2, y2 = box
    cx, cy = x1 + 150, y1 + 340
    _donut(d, cx, cy, 92, 32, counts, total)
    _text(d, (cx, cy - 8), total, 32, WHITE, "mm", "head")
    _text(d, (cx, cy + 22), label, 11, MUTED, "mm", "head")
    lx = x1 + 320
    top = max(counts.values()) if counts and total else 1
    for i, k in enumerate(OUTCOMES):
        y = y1 + 236 + i * 31
        n = counts[k]
        d.rounded_rectangle((lx, y + 4, lx + 18, y + 22), radius=6, fill=OUTCOME_COLORS[k])
        _text(d, (lx + 30, y + 13), "OUT" if k == "W" else k, 15, WHITE, "lm", "head")
        bx = lx + 84
        bl = (x2 - 150) - bx
        d.rounded_rectangle((bx, y + 8, bx + bl, y + 18), radius=5, fill=_mix(MUTED, _INK, 0.88))
        if n:
            d.rounded_rectangle((bx, y + 8, bx + max(8, int(bl * n / top)), y + 18), radius=5, fill=OUTCOME_COLORS[k])
        _text(d, (x2 - 100, y + 13), n, 16, WHITE, "rm", "head")
        _text(d, (x2 - 34, y + 13), f"{(100 * n / total) if total else 0:.0f}%", 14, MUTED, "rm", "bold")


def render_player(rec, meta):
    boxes = _boxes(2)
    meta = dict(meta, badge="CAREER")
    c, d = _page(meta, rec["name"].upper()[:26], _subtitle(meta, f"{rec['matches']} match(es) tracked  •  {rec['afk']} AFK"), boxes, [BLUE, VIOLET])
    # batting side
    x1, y1, x2, y2 = boxes[0]
    _text(d, (x1 + 34, y1 + 40), "BATTING", 26, BLUE, "lm", "head")
    _text(d, (x2 - 34, y1 + 40), f"{rec['runs']} RUNS", 34, WHITE, "rm", "head")
    gap = 14
    tw = (x2 - x1 - 68 - 3 * gap) // 4
    tiles = [("BALLS", rec["balls"], BLUE, f"{rec['innings_bat']} inn"), ("STRIKE RATE", f"{rec['sr']:.0f}", GOLD, ""),
             ("BEST", rec["best"], UP, "in an innings"), ("AVERAGE", f"{rec['avg']:.1f}" if rec["avg"] is not None else "-", VIOLET,
                                                           f"{rec['outs']} out")]
    for i, (lab, val, tone, sub) in enumerate(tiles):
        _big_tile(d, x1 + 34 + i * (tw + gap), y1 + 84, tw, lab, val, tone, sub)
    _text(d, (x1 + 34, y1 + 212), f"{rec['fours']} FOURS   •   {rec['sixes']} SIXES   •   {rec['dots']} DOT BALLS", 14, MUTED, "lm", "head")
    _numbers_panel(d, boxes[0], rec["bat_counts"], rec["balls"], BLUE, "PLAYED")
    if rec["fav_bat"] is not None:
        _text(d, (x1 + 34, y2 - 24), f"Favourite number: {rec['fav_bat']}  ({rec['bat_counts'][rec['fav_bat']]} of {rec['balls']} balls)", 14, WHITE, "lm", "head")
    # bowling side
    x1, y1, x2, y2 = boxes[1]
    _text(d, (x1 + 34, y1 + 40), "BOWLING", 26, VIOLET, "lm", "head")
    _text(d, (x2 - 34, y1 + 40), f"{rec['b_wkts']} WICKETS", 34, WHITE, "rm", "head")
    best = f"{rec['best_bowl'][0]}/{rec['best_bowl'][1]}" if rec["best_bowl"] else "-"
    tiles = [("BALLS", rec["b_balls"], BLUE, f"{rec['innings_bowl']} inn"), ("ECONOMY", f"{rec['econ']:.1f}" if rec["b_balls"] else "-", GOLD, ""),
             ("BEST", best, UP, "wkts/runs"), ("DOT BALLS", rec["b_dots"], DOWN,
                                              f"{(100 * rec['b_dots'] / rec['b_balls']) if rec['b_balls'] else 0:.0f}%")]
    for i, (lab, val, tone, sub) in enumerate(tiles):
        _big_tile(d, x1 + 34 + i * (tw + gap), y1 + 84, tw, lab, val, tone, sub)
    _text(d, (x1 + 34, y1 + 212), f"{rec['b_runs']} RUNS CONCEDED", 14, MUTED, "lm", "head")
    _numbers_panel(d, boxes[1], rec["bowl_counts"], rec["b_balls"], VIOLET, "CONCEDED")
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  PLAYER CAREER", meta.get("guild"))
    return c.image


# ================================================================================================================== tops
def render_top(boards, meta):
    quads = [(50, PANEL_TOP, 790, 490), (810, PANEL_TOP, 1550, 490), (50, 510, 790, PANEL_BOTTOM), (810, 510, 1550, PANEL_BOTTOM)]
    titles = [("runs", "MOST RUNS", GOLD), ("wickets", "MOST WICKETS", BLUE), ("strike", "BEST STRIKE RATE", UP), ("afk", "MOST AFK", DOWN)]
    meta = dict(meta, badge="ALL MATCHES")
    c, d = _page(meta, "LEADERBOARDS", _subtitle(meta, f"over {meta.get('overall_matches', 1)} tracked match(es)"), quads, [t[2] for t in titles])
    for box, (key, title, color) in zip(quads, titles):
        x1, y1, x2, y2 = box
        _text(d, (x1 + 34, y1 + 36), title, 22, color, "lm", "head")
        rows = boards.get(key) or []
        if not rows:
            _text(d, ((x1 + x2) // 2, (y1 + y2) // 2 + 10), "Nobody yet.", 18, MUTED, "mm", "head")
        for i, (name, text, _raw) in enumerate(rows[:5]):
            y = y1 + 66 + i * 52
            if i % 2 == 0:
                d.rounded_rectangle((x1 + 20, y, x2 - 20, y + 46), radius=13, fill=_mix(MUTED, _INK, 0.93))
            mid = y + 23
            _text(d, (x1 + 46, mid), f"{i + 1}", 19, color if i == 0 else MUTED, "mm", "head")
            _initial(d, x1 + 90, mid, name, 15)
            _text(d, (x1 + 118, mid), _clip(d, name, 330, 19, "head"), 19, WHITE, "lm", "head")
            _text(d, (x2 - 34, mid), text, 16, color if i == 0 else MUTED, "rm", "bold")
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  LEADERBOARDS", meta.get("guild"))
    return c.image


# ============================================================================================================ win chance
def render_winprob(w, meta):
    boxes = _boxes(1)
    chaser = _team(meta, w["innings"])
    other = _team(meta, "ONE") if (meta.get("teams") or {}).get("ONE") else "DEFENDING SIDE"
    c, d = _page(meta, "WIN PROBABILITY", _subtitle(meta, f"{chaser} chasing {w['target']} in {w['overs']} overs"), boxes, [UP])
    x1, y1, x2, y2 = boxes[0]
    left, right, top, base = x1 + 100, x2 - 70, y1 + 70, y2 - 240
    limit = w["limit"]
    for pct in (0, 25, 50, 75, 100):
        y = base - (base - top) * pct / 100
        d.line((left, y, right, y), fill=_mix(MUTED, _INK, 0.8 if pct == 50 else 0.9), width=2 if pct == 50 else 1)
        _text(d, (left - 12, y), f"{pct}%", 13, DIM, "rm", "bold")
    _text(d, (left + 8, top - 14), f"{chaser} WIN", 13, UP, "lm", "head")
    _text(d, (left + 8, base + 16), f"{other} WIN", 13, DOWN, "lm", "head")
    for b in range(0, limit + 1, 6 if limit <= 72 else 12):
        x = left + (right - left) * b / limit
        d.line((x, base, x, base + 6), fill=DIM, width=2)
        _text(d, (x, base + 40), f"{b // 6}", 12, DIM, "mm", "bold")
    _text(d, ((left + right) // 2, base + 62), "OVERS", 11, MUTED, "mm", "head")
    pts = [(left + (right - left) * b / limit, base - (base - top) * p) for b, p in w["points"]]
    for (xa, ya), (xb, yb) in zip(pts, pts[1:]):             # light fill under the line, then the line itself
        tone = UP if (ya + yb) / 2 <= (base + top) / 2 else DOWN
        d.polygon([(xa, ya), (xb, yb), (xb, base), (xa, base)], fill=_mix(tone, _INK, 0.86))
    for (xa, ya), (xb, yb) in zip(pts, pts[1:]):
        tone = UP if (ya + yb) / 2 <= (base + top) / 2 else DOWN
        d.line((xa, ya, xb, yb), fill=tone, width=5)
    for n, t in enumerate(w["turns"], 1):
        x, y = pts[t["ball"]]
        d.ellipse((x - 14, y - 14, x + 14, y + 14), fill=_INK, outline=GOLD, width=3)
        _text(d, (x, y), n, 16, GOLD, "mm", "head")
    sx, sy = pts[0]
    ex, ey = pts[-1]
    _text(d, (sx + 14, sy - 16), f"{w['start'] * 100:.0f}% at the start", 13, WHITE, "lm", "bold")
    d.ellipse((ex - 7, ey - 7, ex + 7, ey + 7), fill=UP if w["final"] >= 0.5 else DOWN, outline=WHITE, width=2)
    _text(d, (ex - 14, ey - 22 if w["final"] < 0.5 else ey + 24), f"{w['final'] * 100:.0f}%", 18, WHITE, "rm", "head")
    _text(d, (x1 + 34, base + 92), "TURNING POINTS", 14, GOLD, "lm", "head")
    from cogs.statistics.ballstats import over_ball
    for n, t in enumerate(w["turns"], 1):
        y = base + 122 + (n - 1) * 34
        who = f"{t['batter']} vs {t['bowler']}" if t["batter"] else "batter unknown"
        what = "WICKET" if t["wicket"] else f"{t['runs']} run(s)"
        side = chaser if t["delta"] > 0 else other
        d.ellipse((x1 + 34, y - 12, x1 + 58, y + 12), fill=_INK, outline=GOLD, width=2)
        _text(d, (x1 + 46, y), n, 13, GOLD, "mm", "head")
        _text(d, (x1 + 74, y), _clip(d, f"{over_ball(t['ball'])}  {what}  ({who})", 900, 16, "head"), 16, WHITE, "lm", "head")
        _text(d, (x2 - 34, y), f"{t['delta'] * 100:+.0f}% for {_clip(d, side, 260, 16, 'head')}", 16, UP if t["delta"] > 0 else DOWN, "rm", "head")
    _text(d, (x2 - 34, y2 - 20), f"estimate from {meta.get('dist_balls', 0)} tracked balls (each ball independent)", 11, DIM, "rm", "bold")
    _footer(c, "GOOGLI MANAGER  •  BALL BY BALL  •  WIN PROBABILITY", meta.get("guild"))
    return c.image


def render_png(kind, data, meta, extra=None):
    if kind == "matchups":
        image = render_matchups(data, meta, extra)
    elif kind in ("usage_bat", "usage_bowl"):
        image = render_usage(data, meta, kind.split("_")[1])
    elif kind == "player":
        image = render_player(data, meta)
    elif kind == "top":
        image = render_top(data, meta)
    elif kind == "winprob":
        image = render_winprob(data, meta)
    else:
        image = {"overs": render_overs, "moments": render_moments, "afk": render_afk, "worm": render_worm}[kind](data, meta)
    return report_png(image, "BALL-BY-BALL ANALYSIS", meta.get("guild"), BLUE)
