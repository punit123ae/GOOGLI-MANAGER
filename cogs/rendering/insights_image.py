"""Images for +compareplayers, +form, +awards, +similar, +strengths, +whatif and +streaks.

All 1600x900, pure Pillow, built from the same pieces as +cxi / +wp. Data dicts come from
cogs/statistics/insights.py; players are the rated profiles of cogs/teams/xi_engine.py.
"""
from cogs.rendering import premium_image as art
from cogs.rendering.report_frame import ReportCanvas, report_png
from cogs.rendering.teaminfo_image import (
    DIM, LOSS, MUTED, W, WHITE, WIN, _clip, _fit, _open, _paste, _pill, _round_image, _tag, _text, font,
)
from cogs.rendering.versus_image import (
    BAT_COLOR, BOWL_COLOR, EDGE, FIELD_COLOR, INK, RECORD_COLOR, TRACK, _ComparisonCanvas, _draw_row, _footer,
    _hero_name, _title, _verdict, fmt_value, pick_sides, stat_row,
)
from cogs.rendering.xi_image import BOX, _badge, _rating_color

HOT, COLD = (62, 224, 140), (255, 96, 120)
GOLD = (255, 205, 70)


def _canvas(color_a, color_b=None):
    return ReportCanvas(*pick_sides(color_a, color_b)) if color_b is not None else ReportCanvas(color_a)


def _avatar(c, who, size, xy, accent):
    art.avatar(c.image, (xy[0] + size // 2 + 5, xy[1] + size // 2 + 5),
               size, who["name"], accent, who.get("avatar"))


def _name(d, text, x, y, room, size, anchor="la"):
    text = text.upper()
    s = _fit(d, text, room, size, 20, "head")
    _title(d, (x, y), _clip(d, text, room, s, "head"), s, WHITE, anchor, "head")


def _team_pill(d, x, y, team, accent, anchor="la", size=16):
    text = _clip(d, (team or "FREE AGENT").upper(), 300, size)
    width = int(d.textlength(text, font=font(size))) + 32
    _pill(d, x if anchor == "la" else x - width, y, text, size, fg=WHITE, outline=accent, pad=16, h=34)


def _f(v, dec=1):
    return None if v is None else round(v, dec)


def _role_text(p):
    return p["role"].upper()


# =========================================================================== +compareplayers

def render_compare_players(data):
    A, B = data["a"], data["b"]
    pa, pb = A["p"], B["p"]
    # The split role-colour canvas of +h2h. pick_sides also covers a player without a team colour.
    c = _ComparisonCanvas(*pick_sides(A.get("color"), B.get("color")))
    fielding = data.get("fielding_enabled", True)
    fantasy_a, fantasy_b = (p["fantasy"] if fielding else p["fantasy"] - (p["catches"] * 5 - p["drops"] * 10)
                            for p in (pa, pb))
    rows = {
        "BATTING": (BAT_COLOR, [
            stat_row("Runs", pa["runs"], pb["runs"]),
            stat_row("Average", _f(pa["bat_avg"]), _f(pb["bat_avg"]), "num1"),
            stat_row("Strike rate", _f(pa["strike_rate"]), _f(pb["strike_rate"]), "num1"),
            stat_row("Matches", pa["matches"], pb["matches"], better=None),
            stat_row("Runs / match (L5)", _f(pa["r_rpm"]), _f(pb["r_rpm"]), "num1"),
        ]),
        "BOWLING": (BOWL_COLOR, [
            stat_row("Wickets", pa["wickets"], pb["wickets"]),
            stat_row("Bowling avg", _f(pa["bowl_avg"]), _f(pb["bowl_avg"]), "num1", better="low"),
            stat_row("Economy", _f(pa["economy"]), _f(pb["economy"]), "num2", better="low"),
            stat_row("Bowling SR", _f(pa["bowl_sr"]), _f(pb["bowl_sr"]), "num1", better="low"),
            stat_row("Wkts / match (L5)", _f(pa["r_wpm"]), _f(pb["r_wpm"]), "num2"),
        ]),
    }
    if fielding:
        rows["FIELDING & FORM"] = (FIELD_COLOR, [
            stat_row("Catches", pa["catches"], pb["catches"]),
            stat_row("Catch rate", _f(pa["catch_eff"], 0), _f(pb["catch_eff"], 0), "pct"),
            stat_row("Drops", pa["drops"], pb["drops"], better="low"),
            stat_row("Fantasy pts", fantasy_a, fantasy_b),
            stat_row("Form rating", pa["form"], pb["form"], "int"),
        ])
    else:
        rows["FANTASY & FORM"] = (RECORD_COLOR, [
            stat_row("Fantasy pts", fantasy_a, fantasy_b),
            stat_row("Form rating", pa["form"], pb["form"], "int"),
        ])
    gap, left, right = 20, 50, 1550
    tw = (right - left - gap * 2) // 3
    boxes = [(left + i * (tw + gap), 392, left + i * (tw + gap) + tw, 800) for i in range(3)]
    c.card((50, 262, 1550, 372), 24)
    for box in boxes:
        c.card(box, 24)
    c.seal()
    d = c.d

    for who, left_side, accent in ((A, True, c.a), (B, False, c.b)):
        ax = 70 if left_side else W - 70 - 190
        _avatar(c, who, 190, (ax, 40), accent)
        tx = ax + 190 + 26 if left_side else ax - 26
        anchor = "la" if left_side else "ra"
        _hero_name(d, tx, 62, who["name"].upper(), 390, 52, anchor)
        _team_pill(d, tx if left_side else tx, 136, who.get("team"), accent, "la" if left_side else "ra")
        _text(d, (tx, 190), f"{_role_text(who['p'])}  •  {who['p']['style'].upper()}", 15, MUTED, anchor)
        _text(d, (tx, 214), f"{who['p']['matches']} MATCHES", 15, DIM, anchor)
    _title(d, (W // 2, 120), "VS", 44, MUTED, "mm", "head")
    big_a, big_b = pa["value"], pb["value"]
    _title(d, (W // 2 - 70, 188), f"{big_a:.0f}", 70, c.a if round(big_a) >= round(big_b) else MUTED, "rm", "head")
    _title(d, (W // 2 + 70, 188), f"{big_b:.0f}", 70, c.b if round(big_b) >= round(big_a) else MUTED, "lm", "head")
    _text(d, (W // 2, 244), "OVERALL RATING", 13, DIM, "mm")

    # rating strip: five columns, both values, winner lit
    cols = [("BATTING", "bat"), ("BOWLING", "bowl"), ("FIELDING", "field"), ("FORM", "form"), ("FANTASY", "fantasy_rating")]
    if not fielding:
        cols = [col for col in cols if col[1] != "field"]
    step = (1500 - 40) / len(cols)
    for i, (label, key) in enumerate(cols):
        cx = 70 + step * i + step / 2
        va, vb = pa.get(key), pb.get(key)
        _text(d, (cx, 290), label, 14, MUTED, "mm")
        for val, other, dx, col in ((va, vb, -62, c.a), (vb, va, 62, c.b)):
            if val is None:
                _text(d, (cx + dx, 328), "—", 34, DIM, "mm", "head")
            else:
                win = other is None or round(val) >= round(other)
                _text(d, (cx + dx, 328), f"{val:.0f}", 38, col if win else MUTED, "mm", "head")
        _text(d, (cx, 328), "|", 24, EDGE, "mm")

    wins_a = wins_b = 0
    for (label, (color, rws)), box in zip(rows.items(), boxes):
        x1, y1, x2, y2 = box
        d.ellipse((x1 + 24, y1 + 25, x1 + 36, y1 + 37), fill=color)
        _text(d, (x1 + 48, y1 + 20), label, 22, color, "la", "head")
        for i, row in enumerate(rws):
            _draw_row(d, x1, x2, y1 + 62 + i * (70 if len(rws) > 2 else 120), row, c.a, c.b, pad=24, quiet=True)
            v = _verdict(row)
            wins_a += v > 0
            wins_b += v < 0
    if wins_a == wins_b:
        text = f"EVEN  {wins_a} – {wins_b}"
    else:
        lead = A if wins_a > wins_b else B
        text = f"{lead['name'].upper()} LEADS  {max(wins_a, wins_b)} – {min(wins_a, wins_b)}"
    text = _clip(d, text, 700, 20)
    pw = int(d.textlength(text, font=font(20))) + 44
    _pill(d, W // 2 - pw // 2, 812, text, 20, fill=(c.a if wins_a > wins_b else c.b) if wins_a != wins_b else None,
          fg=INK if wins_a != wins_b else WHITE, outline=None if wins_a != wins_b else EDGE, pad=22, h=44)
    _footer(c, f"GOOGLI MANAGER  •  PLAYER COMPARISON  •  {A['name']} vs {B['name']}"[:90], data.get("guild"))
    return report_png(c.image, "PLAYER COMPARISON", data.get("guild"), c.a, secondary=c.b)


# =========================================================================== +form

def _line_chart(c, box, points, labels, baseline, color):
    """Fantasy points of the last matches (oldest -> newest) as a glowing line with an average marker."""
    from PIL import Image, ImageDraw
    d = c.d
    x1, y1, x2, y2 = box
    n = len(points)
    if not n:
        return
    lo = min(points + [baseline, 0])
    hi = max(points + [baseline, 1])
    span = (hi - lo) or 1
    xs = [x1 + (x2 - x1) * (i + 0.5) / n for i in range(n)] if n > 1 else [(x1 + x2) / 2]
    ys = [y2 - (v - lo) / span * (y2 - y1) for v in points]
    by = y2 - (baseline - lo) / span * (y2 - y1)
    for x in range(int(x1), int(x2), 14):                                   # dashed season-average line
        d.line((x, by, x + 7, by), fill=(150, 165, 195), width=2)
    _text(d, (x2, by - 18), f"SEASON AVG {baseline:.0f}", 12, MUTED, "ra", "bold")
    s = 3
    w, h = int(x2 - x1 + 80), int(y2 - y1 + 80)
    layer = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    g = ImageDraw.Draw(layer)
    pts = [((x - x1 + 40) * s, (y - y1 + 40) * s) for x, y in zip(xs, ys)]
    if len(pts) > 1:
        poly = pts + [(pts[-1][0], (y2 - y1 + 40) * s), (pts[0][0], (y2 - y1 + 40) * s)]
        g.polygon(poly, fill=color + (46,))
        g.line(pts, fill=color + (255,), width=5 * s, joint="curve")
    for x, y in pts:
        g.ellipse((x - 9 * s, y - 9 * s, x + 9 * s, y + 9 * s), fill=(10, 16, 30, 255), outline=color + (255,), width=3 * s)
    layer = layer.resize((w, h), Image.Resampling.LANCZOS)
    c.image.paste(layer, (int(x1 - 40), int(y1 - 40)), layer)
    for x, y, v, lab in zip(xs, ys, points, labels):
        _text(d, (x, y - 28), f"{v:.0f}", 20, WHITE, "mm", "head")
        _text(d, (x, y2 + 22), lab, 12, MUTED, "mm", "bold")


def render_form(data):
    from cogs.statistics.awards import _glow_text, _halo, _tile_glass
    from cogs.statistics.strengths import _ring
    who, p = data["who"], data["who"]["p"]
    c = _canvas(who.get("color"), None)
    matches = data["matches"]                      # newest first, each {team, opp, bat, bowl, field, fantasy}
    base = p["fantasy"] / max(1, p["matches"])
    delta = p.get("form_delta", 0)
    color = HOT if delta >= 12 else COLD if delta <= -12 else (150, 165, 195)
    word = "HOT" if delta >= 12 else "COLD" if delta <= -12 else "STEADY"
    mark = "▲" if delta >= 12 else "▼" if delta <= -12 else "●"
    boxes = [(50 + i * 304, 462, 50 + i * 304 + 284, 722) for i in range(5)]
    head, trend, strip = (50, 22, 1550, 232), (50, 248, 1550, 446), (50, 738, 1550, 856)
    for b in (head, trend, strip, *boxes):
        c.card(b, 26, 160 if b in (head, trend, strip) else 150)
    c.seal()
    d = c.d

    # ---- header
    _tile_glass(c, head, color)
    _halo(c, 80 + 85, 52 + 85, 85, c.a)
    _avatar(c, who, 170, (80, 52), c.a)
    _name(d, who["name"], 280, 52, 620, 54)
    _team_pill(d, 280, 124, who.get("team"), c.a)
    _text(d, (280, 174), f"{_role_text(p)}  •  {p['style'].upper()}", 16, MUTED)
    _text(d, (280, 200), f"{p['matches']} MATCHES  •  LAST {p['r_matches']} COUNTED", 14, DIM)
    gx, gy = 1340, 116
    _halo(c, gx, gy, 64, _rating_color(p["form"]))
    _ring(c, gx, gy, 64, min(100, p["form"]), _rating_color(p["form"]), width=12)
    _glow_text(c, (gx - d.textlength(f"{p['form']:.0f}", font=font(52, "head")) / 2, gy - 36), f"{p['form']:.0f}", 52,
               _rating_color(p["form"]))
    _text(d, (gx, gy + 88), "FORM RATING", 12, MUTED, "mm", "bold")
    _pill(d, 1010, 70, f"{mark} {word}", 24, fill=color, fg=INK, pad=24, h=48)
    _text(d, (1010, 132), f"{delta:+.0f} VS SEASON RATING", 14, MUTED)
    _text(d, (1010, 158), f"SEASON {base:.0f} PTS / MATCH", 14, DIM)

    # ---- trend
    _tile_glass(c, trend, color)
    d.ellipse((78, 272, 90, 284), fill=color)
    _text(d, (104, 262), "LAST 5 TREND", 24, color, "la", "head")
    _text(d, (104, 296), "FANTASY POINTS, OLDEST  →  NEWEST", 12, MUTED)
    seq = list(reversed(matches))
    _line_chart(c, (360, 330, 1380, 404), [m["fantasy"] for m in seq],
                [_clip(d, (m["opp"] or "?").upper(), 150, 12) for m in seq], base, color)

    # ---- the five matches, newest first
    for i, box in enumerate(boxes):
        x1, y1, x2, y2 = box
        if i >= len(matches):
            _text(d, ((x1 + x2) // 2, (y1 + y2) // 2), "NO MATCH", 18, DIM, "mm")
            continue
        m = matches[i]
        diff = m["fantasy"] - base
        tone = HOT if m["fantasy"] >= base * 1.15 + 1 else COLD if m["fantasy"] <= base * 0.85 - 1 else (255, 206, 90)
        _tile_glass(c, box, tone)
        room = x2 - x1 - 40
        _text(d, (x1 + 22, y1 + 22), "LATEST" if i == 0 else f"{i + 1} MATCHES AGO", 11, tone, "la", "bold")
        _text(d, (x1 + 22, y1 + 40), _clip(d, "vs " + (m["opp"] or "?").upper(), room, 20, "head"), 20, WHITE, "la", "head")
        d.line((x1 + 22, y1 + 74, x2 - 22, y1 + 74), fill=EDGE, width=1)
        lines = [("BATTING", m["bat"], BAT_COLOR), ("BOWLING", m["bowl"], BOWL_COLOR),
                 ("FIELDING", m["field"], FIELD_COLOR)]
        if not p.get("fielding", True):
            del lines[2]
        for j, (label, text, col) in enumerate(lines):
            y = y1 + 86 + j * (42 if len(lines) == 3 else 56)
            _text(d, (x1 + 22, y), label, 11, MUTED)
            _text(d, (x1 + 22, y + 14), _clip(d, text, room, 20, "head"), 20, col if text not in ("DNB", "DNF") else DIM, "la", "head")
        _glow_text(c, (x1 + 22, y1 + 206), f"{m['fantasy']:.0f}", 34, tone)
        _text(d, (x2 - 22, y1 + 214), "FANTASY", 10, MUTED, "ra")
        _text(d, (x2 - 22, y1 + 228), f"{diff:+.0f} VS AVG", 12, tone, "ra", "bold")

    # ---- season vs last 5
    _tile_glass(c, strip, c.a)
    _text(d, (80, 756), "SEASON  →  LAST 5", 14, MUTED, "la", "bold")
    tiles = [
        ("RUNS / MATCH", p["runs"] / max(1, p["matches"]) if p["bat_inn"] else None, p["r_rpm"], 1, True),
        ("BAT AVERAGE", p["bat_avg"], p["r_avg"], 1, True),
        ("WKTS / MATCH", p["wickets"] / max(1, p["matches"]) if p["balls_bowled"] >= 6 else None, p["r_wpm"], 2, True),
        ("ECONOMY", p["economy"], p["r_econ"], 2, False),
    ]
    for i, (label, season, recent, dec, high) in enumerate(tiles):
        cx = 80 + i * 360
        _text(d, (cx, 782), label, 13, MUTED)
        sv = "—" if season is None else f"{season:.{dec}f}"
        rv = "—" if recent is None else f"{recent:.{dec}f}"
        _text(d, (cx, 802), sv, 28, MUTED, "la", "head")
        sw = int(d.textlength(sv, font=font(28, "head")))
        _text(d, (cx + sw + 12, 808), "→", 22, DIM, "la", "head")
        better = None if season is None or recent is None else (recent > season if high else recent < season)
        col = WHITE if better is None else (HOT if better else COLD)
        _text(d, (cx + sw + 44, 798), rv, 34, col, "la", "head")
        if better is not None and recent != season:
            _text(d, (cx + sw + 44 + int(d.textlength(rv, font=font(34, "head"))) + 12, 818),
                  "▲" if better else "▼", 14, col, "la", "bold")
    _footer(c, f"GOOGLI MANAGER  •  PLAYER FORM  •  {who['name']}"[:90], data.get("guild"))
    return report_png(c.image, "PLAYER FORM", data.get("guild"), c.a)


# =========================================================================== +awards

def render_awards(data):
    c = _canvas((46, 134, 222), (255, 150, 80))
    awards = data["awards"][:6]
    cw, ch, gap = 480, 366, 30
    boxes = []
    for i in range(6):
        x1 = 50 + (i % 3) * (cw + gap + 10)
        y1 = 130 + (i // 3) * (ch + 20)
        boxes.append((x1, y1, x1 + cw + 10, y1 + ch))
    c.card((50, 24, 1550, 106), 24)
    for b in boxes[:len(awards)]:
        c.card(b, 24)
    c.seal()
    d = c.d
    _title(d, (80, 38), "SEASON AWARDS", 46, WHITE, "la", "head")
    _text(d, (1520, 56), f"{data['guild'].upper()}  •  MAIN TOURNAMENT", 15, MUTED, "ra")
    for a, box in zip(awards, boxes):
        x1, y1, x2, y2 = box
        col = a["color"]
        d.ellipse((x1 + 24, y1 + 25, x1 + 36, y1 + 37), fill=col)
        _text(d, (x1 + 48, y1 + 20), a["title"], 22, col, "la", "head")
        _text(d, (x1 + 24, y1 + 58), a["subtitle"].upper(), 13, MUTED)
        if a.get("who") is None:
            _text(d, ((x1 + x2) // 2, (y1 + y2) // 2 + 20), "NOT ENOUGH DATA", 18, DIM, "mm")
            continue
        who = a["who"]
        _avatar(c, who, 120, (x1 + 24, y1 + 96), col)
        _name(d, who["name"], x1 + 164, y1 + 108, x2 - x1 - 188, 34)
        _team_pill(d, x1 + 164, y1 + 154, who.get("team"), col, size=14)
        _title(d, (x1 + 24, y1 + 236), a["value"], 66, WHITE, "la", "head")
        _text(d, (x1 + 24, y1 + 316), a["extra"].upper(), 14, MUTED)
    _footer(c, "GOOGLI MANAGER  •  SEASON AWARDS", data.get("guild"))
    return report_png(c.image, "SEASON AWARDS", data.get("guild"), c.a)


# =========================================================================== +similar

def render_similar(data):
    who, p = data["who"], data["who"]["p"]
    c = _canvas(who.get("color"), None)
    c.card((50, 40, 560, 848), 26)
    for i in range(5):
        c.card((590, 40 + i * 162, 1550, 40 + i * 162 + 148), 22)
    c.seal()
    d = c.d
    _text(d, (80, 66), "PLAYERS LIKE", 16, MUTED)
    _avatar(c, who, 220, (205, 100), c.a)
    _name(d, who["name"], 305, 350, 440, 44, "ma")
    _team_pill(d, 305 - int(d.textlength(_clip(d, (who.get("team") or "FREE AGENT").upper(), 300, 16), font=font(16))) // 2 - 16,
               402, who.get("team"), c.a)
    _text(d, (305, 462), f"{_role_text(p)}  •  {p['style'].upper()}", 15, MUTED, "mm")
    for i, (label, key) in enumerate((("BAT", "bat"), ("BOWL", "bowl"), ("FIELD", "field"))):
        cx = 120 + i * 185
        v = p.get(key)
        if v is None:
            d.ellipse((cx - 36, 536, cx + 36, 608), fill=(10, 16, 30), outline=EDGE, width=3)
            _text(d, (cx, 572), "—", 24, DIM, "mm", "head")
        else:
            _badge(d, cx, 572, 36, v, 30)
        _text(d, (cx, 630), label, 13, MUTED, "mm")
    _text(d, (305, 700), "MATCHED ON", 13, DIM, "mm")
    _text(d, (305, 724), "batting, bowling, fielding", 15, MUTED, "mm")
    _text(d, (305, 746), "form and playing style", 15, MUTED, "mm")
    _text(d, (305, 800), f"{p['matches']} MATCHES PLAYED", 14, DIM, "mm")
    for i, other in enumerate(data["others"][:5]):
        y = 40 + i * 162
        o = other["who"]
        op = o["p"]
        _text(d, (622, y + 16), f"#{i + 1}", 22, c.a, "la", "head")
        _avatar(c, o, 100, (680, y + 24), c.b)
        _name(d, o["name"], 806, y + 22, 400, 34)
        _team_pill(d, 806, y + 70, o.get("team"), c.b, size=14)
        _text(d, (806, y + 112), f"{_role_text(op)}  •  {op['style'].upper()}  •  {op['matches']} MATCHES", 13, MUTED)
        for j, (label, key) in enumerate((("BAT", "bat"), ("BOWL", "bowl"), ("FIELD", "field"))):
            cx = 1280 + j * 66
            v = op.get(key)
            if v is None:
                d.ellipse((cx - 24, y + 32, cx + 24, y + 80), fill=(10, 16, 30), outline=EDGE, width=2)
                _text(d, (cx, y + 56), "—", 18, DIM, "mm", "head")
            else:
                _badge(d, cx, y + 56, 24, v, 20)
            _text(d, (cx, y + 94), label, 11, MUTED, "mm")
        _text(d, (1524, y + 16), "MATCH", 11, MUTED, "ra")
        _text(d, (1524, y + 30), f"{other['sim']:.0f}%", 28, GOLD if other["sim"] >= 90 else WHITE, "ra", "head")
        if other.get("same_team"):
            _pill(d, 1524 - 120, y + 112, "TEAMMATE", 11, fill=c.b, fg=INK, pad=10, h=22)
    _footer(c, f"GOOGLI MANAGER  •  SIMILAR PLAYERS  •  {who['name']}"[:90], data.get("guild"))
    return report_png(c.image, "PLAYER SIMILARITY", data.get("guild"), c.a)


# =========================================================================== +strengths

def render_strengths(data):
    t = data["team"]
    c = _canvas(t.get("color"), None)
    c.card((50, 24, 1550, 170), 26)
    c.card((50, 190, 940, 848), 24)
    c.card((960, 190, 1550, 500), 24)
    c.card((960, 520, 1550, 848), 24)
    c.seal()
    d = c.d
    logo = _round_image(_open(t.get("logo")), 110, ring=c.a, ring_w=4, initial=t["name"][:1])
    _paste(c.image, logo, (76, 42))
    _name(d, t["name"], 212, 48, 900, 52)
    _text(d, (212, 118), f"SCOUTING REPORT  •  {data['roster']} PLAYERS  •  XI RATING {t['overall']:.0f}", 16, MUTED)
    _pill(d, 1550 - 24 - 220, 52, data["verdict"], 18, fill=c.a, fg=INK, pad=20, h=40)

    _text(d, (84, 214), "CATEGORY STRENGTH (XI RATING, RANK IN SERVER)", 15, MUTED)
    for i, cat in enumerate(data["cats"]):
        y = 256 + i * 116
        _text(d, (84, y), cat["label"], 22, cat["color"], "la", "head")
        _text(d, (84, y + 34), cat["note"].upper(), 12, MUTED)
        d.rounded_rectangle((300, y + 10, 760, y + 32), radius=11, fill=TRACK)
        w = int(460 * min(100, cat["value"]) / 100)
        d.rounded_rectangle((300, y + 10, 300 + max(24, w), y + 32), radius=11, fill=_rating_color(cat["value"]))
        _text(d, (780, y + 8), f"{cat['value']:.0f}", 34, _rating_color(cat["value"]), "la", "head")
        tag, fill, fg = cat["tag"]
        _pill(d, 840, y + 8, tag, 14, fill=fill, fg=fg, outline=None if fill else EDGE, pad=12, h=32)
        _text(d, (780, y + 56), f"#{cat['rank']} OF {cat['of']}", 13, DIM)

    _text(d, (990, 214), "KEY-PLAYER DEPENDENCE", 15, MUTED)
    dep = data["dependence"]
    for i, (label, share, who) in enumerate(dep):
        y = 250 + i * 80
        _text(d, (990, y), label, 14, MUTED)
        col = COLD if share >= 60 else (GOLD if share >= 45 else HOT)
        _text(d, (990, y + 20), f"{share:.0f}%", 36, col, "la", "head")
        _text(d, (1100, y + 30), _clip(d, f"from {who}", 420, 15), 15, WHITE)
    _pill(d, 990, 456, data["risk"][0], 15, fill=data["risk"][1], fg=INK, pad=16, h=32)

    _text(d, (990, 540), "KEY PLAYERS", 15, MUTED)
    for i, k in enumerate(data["key"][:3]):
        y = 574 + i * 90
        _avatar(c, k["who"], 70, (990, y), c.a)
        _name(d, k["who"]["name"], 1076, y + 4, 330, 26)
        _text(d, (1076, y + 42), k["line"].upper(), 12, MUTED)
        _badge(d, 1500, y + 35, 30, k["p"]["value"], 24)
    _footer(c, f"GOOGLI MANAGER  •  SCOUTING REPORT  •  {t['name']}"[:90], data.get("guild"))
    return report_png(c.image, "TEAM STRENGTHS", data.get("guild"), c.a)


# =========================================================================== +whatif

def render_whatif(data):
    A, B = data["a"], data["b"]
    c = ReportCanvas(*pick_sides(A.get("color"), B.get("color")))   # a missing colour gets its own fallback
    c.card((50, 30, 1550, 290), 26)
    c.card((50, 310, 790, 700), 24)
    c.card((810, 310, 1550, 700), 24)
    c.card((50, 720, 1550, 848), 24)
    c.seal()
    d = c.d
    _text(d, (W // 2, 60), "WHAT IF", 16, MUTED, "mm")
    _title(d, (W // 2, 112), _clip(d, data["title"].upper(), 1300, 40, "head"), 40, WHITE, "mm", "head")
    _text(d, (W // 2, 160), data["subtitle"].upper(), 16, MUTED, "mm")
    for who, x in ((A, 400), (B, 1200)):
        pass
    pa0, pa1, pb0, pb1 = data["chance"]
    _text(d, (W // 2, 214), "WIN CHANCE IF THESE TWO MEET", 13, DIM, "mm")
    _title(d, (W // 2 - 40, 262), f"{pa0:.0f}% → {pa1:.0f}%", 36, c.a, "rm", "head")
    _title(d, (W // 2 + 40, 262), f"{pb0:.0f}% → {pb1:.0f}%", 36, c.b, "lm", "head")
    for team, box, accent, side in ((A, (50, 310, 790, 700), c.a, "a"), (B, (810, 310, 1550, 700), c.b, "b")):
        x1, y1, x2, y2 = box
        logo = _round_image(_open(team.get("logo")), 84, ring=accent, ring_w=4, initial=team["name"][:1])
        _paste(c.image, logo, (x1 + 24, y1 + 20))
        _name(d, team["name"], x1 + 126, y1 + 28, 400, 34)
        _text(d, (x1 + 126, y1 + 76), team["change"].upper(), 14, accent, "la", "bold")
        for i, (label, before, after) in enumerate(team["rows"]):
            y = y1 + 130 + i * 56
            _text(d, (x1 + 28, y), label, 16, MUTED, "la", "bold")
            diff = after - before
            col = HOT if diff > 0.4 else COLD if diff < -0.4 else WHITE
            _text(d, (x1 + 250, y - 6), f"{before:.0f}", 30, MUTED, "la", "head")
            _text(d, (x1 + 318, y - 2), "→", 24, DIM, "la", "head")
            _text(d, (x1 + 370, y - 6), f"{after:.0f}", 30, col, "la", "head")
            _text(d, (x1 + 460, y), f"{diff:+.1f}", 18, col, "la", "bold")
            d.rounded_rectangle((x1 + 540, y + 4, x2 - 28, y + 20), radius=8, fill=TRACK)
            d.rounded_rectangle((x1 + 540, y + 4, x1 + 540 + max(12, int((x2 - x1 - 568) * min(100, after) / 100)), y + 20),
                                radius=8, fill=col if col != WHITE else accent)
    _text(d, (80, 744), "WHAT IT MEANS", 14, MUTED)
    for i, line in enumerate(data["notes"][:3]):
        _text(d, (80, 772 + i * 26), "• " + _clip(d, line, 1380, 17), 17, WHITE)
    _footer(c, "GOOGLI MANAGER  •  WHAT IF  •  XI RATINGS, NOT A GUARANTEE", data.get("guild"))
    return report_png(c.image, "LINEUP SCENARIO", data.get("guild"), c.a)


# =========================================================================== +streaks

def _chip(d, x, y, streak, accent):
    kind, n = streak
    if not n:
        _text(d, (x, y), "—", 18, DIM, "lm")
        return
    col = HOT if kind == "W" else COLD
    _pill(d, x, y - 15, f"{kind}{n}", 16, fill=col, fg=INK, pad=14, h=30)


def render_streaks(data):
    c = _canvas((46, 134, 222), (255, 140, 90))
    c.card((50, 24, 1550, 100), 24)
    c.card((50, 116, 1000, 848), 24)
    c.card((1020, 116, 1550, 848), 24)
    c.seal()
    d = c.d
    _title(d, (80, 36), "STREAKS", 44, WHITE, "la", "head")
    _text(d, (1520, 56), data["guild"].upper(), 15, MUTED, "ra")
    heads = (("TEAM", 80), ("NOW", 400), ("BEST W", 520), ("WORST L", 640), ("LAST 5", 790))
    for label, x in heads:
        _text(d, (x, 138), label, 13, MUTED)
    teams = data["teams"][:12]
    step = min(52, (848 - 170 - 20) // max(1, len(teams)))
    for i, t in enumerate(teams):
        y = 186 + i * step
        if i % 2 == 0:
            d.rounded_rectangle((60, y - step // 2 + 2, 990, y + step // 2 - 2), radius=10, fill=(255, 255, 255, 14)
                                if False else BOX)
        _text(d, (80, y), _clip(d, t["name"].upper(), 290, 17), 17, WHITE, "lm", "bold")
        _chip(d, 400, y, t["now"], c.a)
        _text(d, (520, y), str(t["best_w"]) if t["best_w"] else "—", 20, HOT if t["best_w"] else DIM, "lm", "head")
        _text(d, (640, y), str(t["worst_l"]) if t["worst_l"] else "—", 20, COLD if t["worst_l"] else DIM, "lm", "head")
        for j, res in enumerate(t["last"][-5:]):
            cx = 800 + j * 38
            d.ellipse((cx - 14, y - 14, cx + 14, y + 14), fill=WIN if res == "W" else LOSS)
            _text(d, (cx, y), res, 14, INK, "mm", "head")
    if not teams:
        _text(d, (525, 400), "NO RESULTS YET", 22, DIM, "mm")
    _text(d, (1050, 138), "PLAYERS ON A RUN", 13, MUTED)
    _text(d, (1050, 158), "CONSECUTIVE MATCHES WITH 20+ RUNS OR A WICKET", 11, DIM)
    for i, row in enumerate(data["players"][:6]):
        y = 190 + i * 104
        _avatar(c, row["who"], 70, (1050, y), c.a)
        _name(d, row["who"]["name"], 1136, y + 4, 280, 24)
        _text(d, (1136, y + 40), _clip(d, (row["who"].get("team") or "").upper(), 280, 12), 12, MUTED)
        _title(d, (1510, y + 18), str(row["n"]), 50, HOT, "rm", "head")
        _text(d, (1510, y + 52), "IN A ROW", 11, MUTED, "ra")
    if not data["players"]:
        _text(d, (1285, 400), "NO ACTIVE RUNS", 20, DIM, "mm")
    _footer(c, "GOOGLI MANAGER  •  STREAKS", data.get("guild"))
    return report_png(c.image, "TEAM & PLAYER STREAKS", data.get("guild"), c.a)


# =========================================================================== +scout

def _scout_role(p):
    role = p.get("role") or "Batsman"
    return role.upper(), {"Batsman": BAT_COLOR, "Bowler": BOWL_COLOR, "All-Rounder": FIELD_COLOR}.get(role, GOLD)


def _scout_rating(d, cx, cy, value, radius=24):
    _badge(d, cx, cy, radius, value, max(16, int(radius * 0.9)))


def render_scout_list(data, page_index=0):
    """All-player scouting board, 12 players per page, sorted by overall rating."""
    players = data["players"]
    page_size = int(data.get("page_size", 12))
    total = max(1, (len(players) + page_size - 1) // page_size)
    page_index = max(0, min(int(page_index), total - 1))
    shown = players[page_index * page_size:(page_index + 1) * page_size]
    c = _canvas((46, 134, 222), (124, 104, 222))  # a whole-server board belongs to no one team
    c.card((50, 24, 1550, 112), 24)
    c.card((50, 128, 1550, 852), 26)
    c.seal()
    d = c.d
    _title(d, (80, 38), "PLAYER SCOUTING", 42, WHITE, "la", "head")
    _text(d, (1520, 58), f"{data.get('guild', 'SERVER').upper()}  •  {len(players)} PLAYERS  •  PAGE {page_index + 1}/{total}", 14, MUTED, "ra")
    _text(d, (84, 154), "RANK", 12, MUTED)
    _text(d, (150, 154), "PLAYER", 12, MUTED)
    fielding = all(w["p"].get("fielding", True) for w in players)
    skill_cols = [("BAT", 1190, "bat"), ("BOWL", 1280, "bowl"), ("FIELD", 1370, "field")]
    if not fielding:
        skill_cols = [("BAT", 1220, "bat"), ("BOWL", 1345, "bowl")]
    for label, x in [("TEAM", 700), ("ROLE", 1030)] + [c_[:2] for c_ in skill_cols] + [("RATING", 1495)]:
        _text(d, (x, 154), label, 12, MUTED, "mm" if label != "RATING" else "ra")
    row_h = 54
    for i, who in enumerate(shown):
        p = who["p"]
        y = 176 + i * row_h
        role, role_color = _scout_role(p)
        if i % 2 == 0:
            d.rounded_rectangle((68, y, 1532, y + 48), radius=12, fill=BOX)
        d.rounded_rectangle((68, y + 8, 73, y + 40), radius=2, fill=role_color)
        _text(d, (98, y + 24), str(page_index * page_size + i + 1).zfill(2), 16, c.a, "mm", "head")
        _avatar(c, who, 38, (126, y + 5), c.a)
        _text(d, (178, y + 24), _clip(d, who["name"], 470, 19, "head"), 19, WHITE, "lm", "head")
        _text(d, (700, y + 24), _clip(d, who.get("team") or "FREE AGENT", 280, 15), 15, MUTED, "mm")
        _pill(d, 1030 - int(d.textlength(role, font=font(12))) // 2 - 12, y + 11, role, 12,
              fill=None, fg=role_color, outline=role_color, pad=10, h=26)
        for label, x, key in skill_cols:
            value = p.get(key)
            _text(d, (x, y + 24), "—" if value is None else f"{value:.0f}", 17,
                  DIM if value is None else _rating_color(value), "mm", "head")
        _scout_rating(d, 1495, y + 24, p["value"], 20)
    _text(d, (80, 874), "GOOGLI MANAGER  •  ALL PLAYERS  •  RANKED BY OVERALL RATING", 12, DIM)
    _text(d, (1520, 874), f"{page_index + 1}/{total}", 12, DIM, "ra")
    return report_png(c.image, "PLAYER SCOUTING", data.get("guild"), c.a)


def render_scout_player(data):
    """Individual player scouting report using the same glass-card / team-colour system."""
    who, p = data["who"], data["who"]["p"]
    c = _canvas(who.get("color"), None)
    fielding = p.get("fielding", True)
    skill_boxes = ([(50, 258, 536, 558), (556, 258, 1042, 558), (1062, 258, 1550, 558)] if fielding
                   else [(50, 258, 790, 558), (810, 258, 1550, 558)])
    boxes = [(50, 24, 1550, 240), *skill_boxes, (50, 578, 1550, 852)]
    c.card(boxes[0], 26)
    for box in boxes[1:]:
        c.card(box, 24)
    c.seal()
    d = c.d
    accent = c.a
    _avatar(c, who, 150, (82, 56), accent)
    _name(d, who["name"], 260, 58, 720, 48)
    _team_pill(d, 260, 122, who.get("team"), accent, size=15)
    role, role_color = _scout_role(p)
    _pill(d, 260, 170, role, 13, fill=None, fg=role_color, outline=role_color, pad=12, h=28)
    _text(d, (710, 184), f"{p['matches']} MATCHES  •  {p['style'].upper()}", 14, MUTED)
    _text(d, (1480, 70), "OVERALL RATING", 14, MUTED, "ra")
    _scout_rating(d, 1450, 150, p["value"], 62)
    _text(d, (1480, 224), f"{p['value']:.1f} / 100", 15, WHITE, "ra", "bold")

    # Three skill cards.
    skills = (("BATTING", "bat", BAT_COLOR), ("BOWLING", "bowl", BOWL_COLOR), ("FIELDING", "field", FIELD_COLOR))
    for box, (label, key, col) in zip(skill_boxes, skills):
        x1, y1, x2, y2 = box
        _text(d, (x1 + 28, y1 + 22), label, 19, col, "la", "head")
        value = p.get(key)
        _text(d, (x1 + 28, y1 + 62), "—" if value is None else f"{value:.0f}", 48, DIM if value is None else _rating_color(value), "la", "head")
        _text(d, (x1 + 28, y1 + 118), "SERVER PERCENTILE RATING", 11, MUTED)
        d.rounded_rectangle((x1 + 28, y1 + 150, x2 - 28, y1 + 164), radius=7, fill=TRACK)
        if value is not None:
            d.rounded_rectangle((x1 + 28, y1 + 150, x1 + 28 + int((x2 - x1 - 56) * min(100, value) / 100),
                                 y1 + 164), radius=7, fill=col)
        if key == "bat":
            rows = [("RUNS", f"{p['runs']:,}"), ("AVG", "—" if p["bat_avg"] is None else f"{p['bat_avg']:.1f}"),
                    ("STRIKE RATE", "—" if p["strike_rate"] is None else f"{p['strike_rate']:.1f}"),
                    ("INNINGS", str(p["bat_inn"]))]
        elif key == "bowl":
            rows = [("WICKETS", str(p["wickets"])), ("ECONOMY", "—" if p["economy"] is None else f"{p['economy']:.2f}"),
                    ("BOWL AVG", "—" if p["bowl_avg"] is None else f"{p['bowl_avg']:.1f}"),
                    ("BOWL SR", "—" if p["bowl_sr"] is None else f"{p['bowl_sr']:.1f}")]
        else:
            rows = [("CATCHES", str(p["catches"])), ("DROPS", str(p["drops"])),
                    ("CATCH RATE", "—" if p["catch_eff"] is None else f"{p['catch_eff']:.0f}%"),
                    ("FANTASY", f"{p['fantasy']:.0f}")]
        for i, (name, val) in enumerate(rows):
            yy = y1 + 185 + (i // 2) * 50
            xx = x1 + 28 + (i % 2) * ((x2 - x1 - 56) / 2)
            _text(d, (xx, yy), name, 13, MUTED)
            _text(d, (xx, yy + 18), val, 24, WHITE, "la", "head")

    # Recent form strip and profile details.
    _text(d, (82, 606), "RECENT FORM  •  LAST 5 MATCHES", 17, accent, "la", "head")
    trend = p.get("trend") or []
    if trend:
        peak = max(max(trend), 1)
        for i, value in enumerate(trend[-5:]):
            x = 100 + i * 125
            h = max(6, int(74 * value / peak))
            d.rounded_rectangle((x, 752 - h, x + 54, 752), radius=8, fill=accent)
            _text(d, (x + 27, 734 - h), f"{value:.0f}", 12, WHITE, "mm", "bold")
            _text(d, (x + 27, 772), f"M{i + 1}", 11, MUTED, "mm")
    _text(d, (790, 632), "PROFILE", 13, MUTED)
    _text(d, (790, 666), f"ROLE  •  {role}", 17, WHITE, "la", "bold")
    _text(d, (790, 704), f"STYLE  •  {p['style'].upper()}  /  {p['bstyle'].upper()}", 16, WHITE)
    _text(d, (790, 742), f"FORM RATING  •  {p['form']:.0f}", 16, WHITE)
    _text(d, (790, 780), f"FANTASY POINTS  •  {p['fantasy']:.0f}", 16, WHITE)
    _text(d, (790, 818), f"PLAYER ID  •  {who['uid']}", 12, DIM)
    _footer(c, f"GOOGLI MANAGER  •  PLAYER SCOUTING  •  {who['name']}"[:90], data.get("guild"))
    return report_png(c.image, "PLAYER SCOUTING", data.get("guild"), c.a)
