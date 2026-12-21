"""Premium Design 6 player card for +stats (Pillow only, real database values).

The previous Design 6 ("analytics") renderer is kept unchanged in ``stats.make_stats_image_experience``
as ``stats.make_stats_image_design6_legacy`` and is used automatically if this one ever fails.

The horizontal player profile sits above the performance cards, recent form and fantasy split.
Batting and bowling expand into the available space when fielding is disabled.
"""
import io

from PIL import Image

from . import teaminfo_image as ti

CORAL, VIOLET, MINT, GOLD = ti.CORAL, ti.VIOLET, ti.MINT, ti.GOLD
WHITE, MUTED, DIM, STEEL = ti.WHITE, ti.MUTED, ti.DIM, ti.STEEL
TIERS = [(0, (112, 132, 166)), (10, (255, 196, 87)), (30, (255, 140, 80)), (50, (255, 96, 128)), (100, (232, 120, 255))]


def _theme(team_logo, team_color):
    logo = ti._open(team_logo)
    if logo is not None and max(logo.size) > 640:
        logo = ti.ImageOps.contain(logo, (640, 640), method=ti.Image.Resampling.LANCZOS)
    raw = tuple(int(c) for c in team_color) if team_color else ti.accent_from_logo(logo)
    accent = ti._visible_accent(raw)
    return {"accent": accent, "accent2": ti._lighten(accent, 0.35), "bg": ti._backdrop_color(raw), "logo": logo}


def _tier(runs):
    color = TIERS[0][1]
    for floor, value in TIERS:
        if runs >= floor:
            color = value
    return color


def _rank_label(ranks, key):
    """'#4' for a leaderboard position, 'NQ' when not qualified, None when unknown."""
    if not key or key not in (ranks or {}):
        return None
    raw = str(ranks[key]).strip()
    if not raw or raw.upper() in {"NQ", "NA", "N/A", "NONE"}:
        return "NQ"
    position = raw.removeprefix("#")
    return f"#{int(position)}" if position.isascii() and position.isdecimal() and int(position) > 0 else None


def _competition_rank(page, box, label, color, *, size=112):
    if label is None:
        return
    x1, y1, x2, _ = box
    ti._text(page.d, (x2 - 25, y1 + 24), f"COMP. {label}", 15, MUTED, "rt")
    if label != "NQ":
        ink = ti._mix(page.image.getpixel((x2 - 47, y1 + 84)), color, 0.18)
        ti._profile_text(page.d, (x2 - 22, y1 + 51), f"{int(label[1:]):02}", min(218, (x2 - x1) * 0.39),
                         size, 30, ink, "rt")


def _num(value, digits=1):
    return "—" if value is None else (f"{value:.{digits}f}" if isinstance(value, float) else str(value))


def collect(member, rows, *, fielding_points=0, catches_caught=0, catches_dropped=0, fielding_enabled=True):
    """Every number on the card, computed once from the database rows (original fantasy formula)."""
    from . import stats as S
    t = S.totals(rows)
    bat_impact, bowl_impact = S.design2_impact_scores(rows, t)
    bat_pts, bowl_pts, _ = S.fantasy_raw_points(rows, t)
    field_pts = float(fielding_points or 0) if fielding_enabled else 0.0
    batted = [r for r in rows if r["balls_faced"] > 0 or r["runs"] > 0]
    bowled = [r for r in rows if r["balls_bowled"] > 0]
    caught, dropped = int(catches_caught or 0), int(catches_dropped or 0)
    chances = caught + dropped
    best_bowl = max(((r["wickets"], -r["runs_conceded"]) for r in bowled), default=None)
    return {
        "t": t, "bat_impact": bat_impact, "bowl_impact": bowl_impact,
        "rating": S.overall_rating(bat_impact, bowl_impact), "role": S.classify_player(t, rows),
        "bat_pts": bat_pts, "bowl_pts": bowl_pts, "field_pts": field_pts,
        "fantasy": bat_pts + bowl_pts + field_pts,
        "bat_inn": len(batted), "bowl_inn": len(bowled),
        "high": max((r["runs"] for r in batted), default=None),
        "ducks": sum(r["runs"] == 0 and not r["not_out"] for r in batted),
        "thirties": sum(r["runs"] >= 30 for r in batted),
        "fifties": sum(50 <= r["runs"] < 100 for r in rows), "hundreds": sum(r["runs"] >= 100 for r in rows),
        "three_w": sum(3 <= r["wickets"] < 5 for r in rows), "five_w": sum(r["wickets"] >= 5 for r in rows),
        "best": f"{best_bowl[0]}/{-best_bowl[1]}" if best_bowl else None,
        "caught": caught, "dropped": dropped, "chances": chances,
        "catch_rate": (100 * caught / chances) if chances else None,
        "fielding": bool(fielding_enabled),
    }


def category_rows(c):
    """(title, hero label, hero value, sub, rows, rank key, colour) for each category card."""
    t = c["t"]
    bat, bowl = c["bat_inn"] > 0, c["bowl_inn"] > 0
    cats = [
        ("BATTING", "TOTAL RUNS", t["runs"] if bat else "—", f"{c['bat_inn']} INNINGS", [
            ("AVERAGE", _num(t["bat_avg"]) if bat else "—"), ("STRIKE RATE", _num(t["strike_rate"]) if bat else "—"),
            ("HIGH SCORE", _num(c["high"])), ("BALLS FACED", t["balls_faced"] if bat else "—"),
            ("NOT OUTS", t["not_outs"] if bat else "—"), ("DUCKS", c["ducks"] if bat else "—"),
            ("30+ SCORES", c["thirties"] if bat else "—"),
            ("50s / 100s", f"{c['fifties']} / {c['hundreds']}" if bat else "—")], "runs", CORAL),
        ("BOWLING", "TOTAL WICKETS", t["wickets"] if bowl else "—", f"{c['bowl_inn']} INNINGS", [
            ("AVERAGE", _num(t["bowl_avg"]) if bowl and t["wickets"] else "—"), ("ECONOMY", _num(t["economy"]) if bowl else "—"),
            ("STRIKE RATE", _num(t["bowl_sr"]) if bowl and t["wickets"] else "—"), ("BEST FIGURES", _num(c["best"])),
            ("OVERS", _num(t["overs"]) if bowl else "—"), ("RUNS CONCEDED", t["runs_conceded"] if bowl else "—"),
            ("3W / 5W", f"{c['three_w']} / {c['five_w']}" if bowl else "—")], "wickets", VIOLET),
    ]
    if c["fielding"]:
        seen = c["chances"] > 0
        cats.append(("FIELDING", "CATCHES TAKEN", c["caught"] if seen else "—", f"{c['chances']} CHANCES", [
            ("DROPPED", c["dropped"] if seen else "—"), ("CATCH RATE", f"{c['catch_rate']:.0f}%" if seen else "—"),
            ("CATCHES / MATCH", f"{c['caught'] / t['matches']:.2f}" if seen and t["matches"] else "—")], "fld_caught", MINT))
    return cats


def _identity(page, name, team, avatar, track, stats):
    d, theme = page.d, page.theme
    accent, accent2 = theme["accent"], theme["accent2"]
    ti._profile_badge(page, (76, 92), ti._open(avatar), 108, accent, name[:1])
    if theme["logo"] is not None or team != "NO TEAM CONNECTED":
        ti._profile_badge(page, (157, 162), theme["logo"], 43, accent, team[:1], contain=True)
    ti._profile_text(d, (227, 95), team, 512, 17, 14, accent2, kind="bold")
    ti._profile_text(d, (226, 124), name, 520, 53, 27)
    ti._text(d, (227, 190), stats["role"], 16, MUTED, "lt")

    ti._profile_inset(page, (768, 93, 1115, 204))
    ti._profile_cells(d, 792, 114, 312, [
        ("OVERALL RATING", f"{stats['rating']} / 100", accent2),
        ("MATCHES", stats["t"]["matches"], WHITE),
    ], size=35)
    for i, (label, value, color) in enumerate([("BATTING IMPACT", stats["bat_impact"], CORAL),
                                               ("BOWLING IMPACT", stats["bowl_impact"], VIOLET)]):
        y = 102 + i * 58
        ti._text(d, (1148, y), label, 15, MUTED, "lt")
        ti._text(d, (1527, y - 3), round(value), 23, WHITE, "rt", "head")
        d.rounded_rectangle((1148, y + 29, 1527, y + 37), radius=4, fill=track)
        length = max(8, int(379 * min(100, value) / 100)) if value > 0 else 0
        if length:
            d.rounded_rectangle((1148, y + 29, 1148 + length, y + 37), radius=4, fill=color)


def _category_card(page, box, category, ranks, stats, track):
    d = page.d
    x1, y1, x2, y2 = box
    title, label, value, context, cells, key, color = category
    ti._text(d, (x1 + 24, y1 + 21), title, 25, color, "lt", "head")
    _competition_rank(page, box, _rank_label(ranks, key), color)
    ti._profile_text(d, (x1 + 24, y1 + 61), value, (x2 - x1) * 0.52, 77, 39, WHITE)
    ti._text(d, (x1 + 24, y1 + 130), label, 16, color, "lt")
    ti._text(d, (x1 + 24 + d.textlength(label, font=ti.font(16)) + 16, y1 + 131), context, 15, MUTED, "lt")
    if title == "FIELDING":
        ti._profile_inset(page, (x1 + 19, y1 + 170, x2 - 19, y2 - 19))
        ti._profile_cells(d, x1 + 32, y1 + 192, x2 - x1 - 62,
                          [(k, v, WHITE) for k, v in cells], size=35)
        if stats["catch_rate"] is not None:
            left, right, y = x1 + 33, x2 - 33, y2 - 64
            d.rounded_rectangle((left, y, right, y + 12), radius=6, fill=track)
            fill = (right - left) * stats["catch_rate"] / 100
            if fill:
                d.rounded_rectangle((left, y, left + max(6, fill), y + 12), radius=6, fill=MINT)
        return
    for i, group in enumerate((cells[:4], cells[4:])):
        y = y1 + 171 + 78 * i
        ti._profile_inset(page, (x1 + 19, y, x2 - 19, y + 69))
        ti._profile_cells(d, x1 + 33, y + 11, x2 - x1 - 64, [(k, v, WHITE) for k, v in group], size=30)


def _recent_chart(page, chart, track):
    d = page.d
    left, right = 73, 933
    ti._text(d, (left, 644), "RECENT PERFORMANCES", 23, WHITE, "lt", "head")
    if not chart:
        ti._text(d, (503, 752), "No recent match data", 21, MUTED, "mm")
        return
    for x, label, color in [(767, "RUNS", CORAL), (843, "WICKETS", VIOLET)]:
        d.ellipse((x, 652, x + 8, 660), fill=color)
        ti._text(d, (x + 14, 656), label, 14, MUTED, "lm")
    recent5 = chart[:5]
    avg = sum(int(m.get("runs", 0)) for m in recent5) / len(recent5)
    wickets = sum(int(m.get("wickets", 0)) for m in recent5)
    ti._text(d, (left, 678), f"LAST {len(recent5)}: {avg:.0f} RUNS PER INNINGS  •  {wickets} WICKETS", 14, STEEL, "lt")
    ti._text(d, (right, 678), f"LAST {len(chart)} INNINGS", 14, MUTED, "rt")
    base_y, max_bar = 811, 92
    run_max = max(50, max(int(m.get("runs", 0)) for m in chart))
    wk_max = max(5, max(int(m.get("wickets", 0)) for m in chart))
    col_w = (right - left) / len(chart)
    for y in (base_y, base_y - max_bar // 2):
        d.line((left, y, right, y), fill=ti._profile_rule(page.theme))
    for i, m in enumerate(chart):
        cx = left + col_w * (i + 0.5)
        runs, wickets = int(m.get("runs", 0)), int(m.get("wickets", 0))
        if int(m.get("balls_faced", 0)) > 0:
            h = max(4, round(max_bar * runs / run_max))
            d.rounded_rectangle((cx - 26, base_y - h, cx - 4, base_y), radius=4, fill=_tier(runs))
            ti._text(d, (cx - 15, base_y - h - 4), runs, 15, WHITE, "mb")
        if int(m.get("balls_bowled", 0)) > 0:
            h = max(4, round(max_bar * wickets / wk_max))
            d.rounded_rectangle((cx + 4, base_y - h, cx + 26, base_y), radius=4, fill=VIOLET if wickets else track)
            ti._text(d, (cx + 15, base_y - h - 4), wickets, 15, VIOLET if wickets else MUTED, "mb")
        opp = str(m.get("opponent") or "").strip()
        words = opp.replace("-", " ").split()
        tag = ("".join(w[0] for w in words[:3]) if len(words) > 1 else opp[:3]).upper() or f"#{i + 1}"
        ti._text(d, (cx, base_y + 10), tag, 13, MUTED, "mt")


def _fantasy_card(page, box, stats, ranks, track):
    d = page.d
    x1, y1, x2, _ = box
    left, right = x1 + 25, x2 - 25
    ti._text(d, (left, y1 + 21), "FANTASY POINTS", 23, GOLD, "lt", "head")
    _competition_rank(page, box, _rank_label(ranks, "fantasy"), GOLD, size=80)
    ti._profile_text(d, (left, y1 + 53), ti._num(stats["fantasy"]), 265, 61, 31, WHITE)
    parts = [("BATTING", stats["bat_pts"], CORAL), ("BOWLING", stats["bowl_pts"], VIOLET)]
    if stats["fielding"]:
        parts.append(("FIELDING", stats["field_pts"], MINT))
    positive = [max(0.0, value) for _, value, _ in parts]
    total = sum(positive)
    width, y = right - left + 1, y1 + 118
    mask = Image.new("L", (width, 12))
    ti.ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, 11), radius=6, fill=255)
    split = Image.new("RGB", (width, 12), track)
    sd = ti.ImageDraw.Draw(split)
    cursor = 0.0
    for value, (_, _, color) in zip(positive, parts):
        end = cursor + width * value / total if total else cursor
        first, last = round(cursor), round(end) - 1
        if first <= last:
            sd.rectangle((first, 0, last, 11), fill=color)
            if first:
                sd.line((first, 0, first, 11), fill=track)
        cursor = end
    page.image.paste(split, (left, y), mask)
    slot = width / len(parts)
    for i, ((label, value, color), part) in enumerate(zip(parts, positive)):
        x = left + i * slot
        d.ellipse((x, y1 + 150, x + 8, y1 + 158), fill=color)
        ti._text(d, (x + 14, y1 + 154), label, 14, MUTED, "lm")
        ti._profile_text(d, (x, y1 + 169), ti._num(value, 1), slot - 58, 28, 17)
        ti._text(d, (x + slot - 11, y1 + 173), f"{(100 * part / total) if total else 0:.0f}%", 14, MUTED, "rt")


def render(member, rows, *, avatar=None, team_logo=None, team_color=None, team_name=None, guild_name=None,
           competition_label=None, fielding_points=0, catches_caught=0, catches_dropped=0, fielding_enabled=True,
           recent_matches=None, ranks=None):
    """PNG BytesIO of the premium Design 6 card."""
    stats = collect(member, rows, fielding_points=fielding_points, catches_caught=catches_caught,
                    catches_dropped=catches_dropped, fielding_enabled=fielding_enabled)
    theme = _theme(team_logo, team_color)
    track = ti._mix((17, 22, 34), theme["accent"], 0.14)
    cats = category_rows(stats)
    gap = 18
    width = (1504 - gap * (len(cats) - 1)) / len(cats)
    boxes = [(round(48 + i * (width + gap)), 244, round(48 + i * (width + gap) + width), 604)
             for i in range(len(cats))]
    fantasy_box = (975, 622, 1552, 852)
    page = ti._Page(theme)
    surfaces = [((48, 70, 1552, 226), None), ((48, 622, 957, 852), None), (fantasy_box, GOLD)]
    surfaces.extend((box, category[-1]) for box, category in zip(boxes, cats))
    ti._profile_surfaces(page, surfaces)
    ti._profile_header(page, "PLAYER PROFILE", competition_label)
    name = str(getattr(member, "name", "PLAYER"))
    _identity(page, name, str(team_name or "NO TEAM CONNECTED").upper(), avatar, track, stats)
    for box, category in zip(boxes, cats):
        _category_card(page, box, category, ranks, stats, track)
    _recent_chart(page, list(recent_matches or [])[:10], track)
    _fantasy_card(page, fantasy_box, stats, ranks, track)

    ti._profile_text(page.d, (60, 875), f"{(guild_name or 'GOOGLI MANAGER').upper()}  •  PLAYER PROFILE",
                     930, 13, 12, DIM, kind="bold")
    ti._text(page.d, (1540, 875), "GENERATED FROM RECORDED LEAGUE STATS", 13, DIM, "rt")
    out = io.BytesIO()
    page.image.save(out, format="PNG", optimize=False, compress_level=1)
    out.seek(0)
    return out
