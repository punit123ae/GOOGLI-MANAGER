"""Premium Design 6 player card for +stats (Pillow only, real database values).

The previous Design 6 ("analytics") renderer is kept unchanged in ``stats.make_stats_image_experience``
as ``stats.make_stats_image_design6_legacy`` and is used automatically if this one ever fails.

The horizontal player profile sits above the performance cards, recent form and fantasy split.
Batting and bowling expand into the available space when fielding is disabled.
"""
import io
from types import SimpleNamespace
from functools import lru_cache

from PIL import Image, ImageDraw

from cogs.rendering import premium_image as art, teaminfo_image as ti
from cogs.rendering.report_frame import panel

CORAL, VIOLET, MINT, GOLD = ti.CORAL, ti.VIOLET, ti.MINT, ti.GOLD
WHITE, MUTED, DIM, STEEL = ti.WHITE, ti.MUTED, ti.DIM, ti.STEEL
TIERS = [(0, (112, 132, 166)), (10, (255, 196, 87)), (30, (255, 140, 80)), (50, (255, 96, 128)), (100, (232, 120, 255))]


def _theme(team_color):
    accent = ti._visible_accent(team_color or art.SLATE)
    return {"accent": accent, "accent2": ti._lighten(accent, 0.35)}


@lru_cache(maxsize=3)
def _background(accent):
    ink = (13, 18, 31)
    color = art.mix(ti._backdrop_color(accent), ti._visible_accent(accent), .25)
    image = art.gradient((ti.W, ti.H), [art.mix(ink, color, .17), ink, (9, 14, 24)])
    art.spot(image, (220, 205), (1420, 1000), art.mix(ink, color, .52), .70)
    return image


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


def _competition_rank(page, box, label, color, *, size=110, offset=72, label_right=None):
    """Keep rank marks in the headline area, clear of the data grid."""
    if label is None:
        return
    x1, y1, x2, y2 = box
    ti._text(page.d, ((label_right or x2) - 24, y1 + 23), f"COMP. {label}", 16, MUTED, "rt")
    if label != "NQ":
        mark = f"{int(label[1:]):02}"
        mark_width = min(224, (x2 - x1) // 2)
        while page.d.textlength(mark, font=art.font(size, "italic")) > mark_width - 15 and size > 20:
            size -= 1
        right, top = x2 - 20, y1 + offset
        layer = page.image.crop((right - mark_width, top, right, top + size))
        art.watermark(layer, mark, color, size=size, position=(mark_width - 6, 4), depth=.26)
        page.image.paste(layer, (right - mark_width, top))


def _category_surface(image, box, color):
    """A satin category card with one accent edge and a graphite reading surface."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    top = art.mix((23, 29, 45), color, .15)
    edge = art.gradient((w, h), [art.mix(top, color, .50), (36, 46, 64), (26, 34, 48)])
    face = art.gradient((w, h), [top, (22, 28, 42), (14, 20, 32)])
    art.spot(face, (w * 3 // 4, 34), (w, h * 2), art.mix(top, color, .20), .57)
    edge.paste(face, (0, 0), art.rounded((w, h), 18, 1))
    ImageDraw.Draw(edge).line((28, 1, min(102, w - 28), 1), fill=art.mix(top, color, .81), width=2)
    art.place_surface(image, (x1, y1, w, h), edge, radius=19)


def _num(value, digits=1):
    return "—" if value is None else (f"{value:.{digits}f}" if isinstance(value, float) else str(value))


def collect(member, rows, *, fielding_points=0, catches_caught=0, catches_dropped=0, fielding_enabled=True):
    """Every number on the card, computed once from the database rows (original fantasy formula)."""
    from cogs.statistics import stats as S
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
        cats.append(("FIELDING", "CATCHES TAKEN", c["caught"] if seen else "—",
                     f"{c['chances']} CHANCES" if seen else "NO RECORDED CHANCES", [
            ("DROPPED", c["dropped"] if seen else "—"), ("CATCH RATE", f"{c['catch_rate']:.0f}%" if seen else "—"),
            ("CATCHES / MATCH", f"{c['caught'] / t['matches']:.2f}" if seen and t["matches"] else "—")], "fld_caught", MINT))
    return cats


def _identity(page, name, team, avatar, track, stats):
    d, theme = page.d, page.theme
    accent, accent2 = theme["accent"], theme["accent2"]
    art.avatar(page.image, (136, 149), 104, name, accent, avatar)
    ti._profile_text(d, (223, 94), name, 503, 53, 25)
    ti._profile_text(d, (225, 151), team, 512, 16, 14, accent2, kind="bold")
    matches = stats["t"]["matches"]
    match_label = f"{matches} {'MATCH' if matches == 1 else 'MATCHES'}"
    mx = 225
    if matches:
        role = stats["role"]
        ti._text(d, (225, 188), role, 16, accent2, "lt")
        mx += d.textlength(role, font=ti.font(16)) + 17
        match_label = f"·  {match_label}"
    ti._text(d, (mx, 188), match_label, 15, MUTED, "lt")

    rating = stats["rating"]
    ring = ti._donut(125, rating / 100 if matches else 0, accent, track, 6)
    ti._paste(page.image, ring, (775, 87))
    ti._profile_text(d, (837, 149), rating if matches else "—", 98, 53, 31, WHITE if matches else MUTED, "mm")
    ti._text(d, (920, 137), "OVERALL RATING", 16, WHITE, "lt")
    ti._text(d, (920, 163), "OUT OF 100", 16, MUTED, "lt")

    for i, (label, value, color) in enumerate([("BATTING IMPACT", stats["bat_impact"], CORAL),
                                               ("BOWLING IMPACT", stats["bowl_impact"], VIOLET)]):
        y = 104 + i * 57
        ti._text(d, (1134, y), label, 17, MUTED, "lt")
        ti._text(d, (1525, y - 4), round(value) if matches else "—", 25, WHITE if matches else MUTED, "rt", "head")
        d.rounded_rectangle((1134, y + 29, 1525, y + 35), radius=3, fill=track)
        length = max(6, int(391 * min(100, value) / 100)) if value > 0 else 0
        if matches and length:
            d.rounded_rectangle((1134, y + 29, 1134 + length, y + 35), radius=3, fill=color)


def _category_card(page, box, category, ranks, stats, track):
    d = page.d
    x1, y1, x2, y2 = box
    title, label, value, context, cells, key, color = category
    left = x1 + 27
    art.put(d, (left, y1 + 20), title, 24, art.mix(color, WHITE, .34), face="heavy")
    rank = _rank_label(ranks, key)
    metrics = [(k, v, WHITE) for k, v in cells]
    rule = ti._profile_rule(page.theme)
    if not stats["fielding"]:
        # Two categories can place their detail metrics beside the headline instead of stretching rows.
        boundary = x1 + 300
        _competition_rank(page, (x1, y1, boundary, y2), rank, color, size=100, offset=226, label_right=x2)
        art.put(d, (left - 3, y1 + 83), value, 110, art.mix(color, WHITE, .24),
                face="heavy", width=245, minimum=42)
        ti._text(d, (left, y1 + 181), label, 18, WHITE, "lt")
        ti._text(d, (left, y1 + 211), context, 17, MUTED, "lt")
        d.line((boundary, y1 + 73, boundary, y2 - 40), fill=rule)
        for i, group in enumerate((metrics[:4], metrics[4:])):
            ti._profile_metrics(d, boundary + 28, y1 + 92 + i * 111, x2 - boundary - 48, group, size=36, label_size=16)
        return

    _competition_rank(page, box, rank, color)
    art.put(d, (left - 3, y1 + 64), value, 94, art.mix(color, WHITE, .24),
            face="heavy", width=(x2 - x1) * .54, minimum=39)
    ti._text(d, (left, y1 + 150), label, 16, WHITE, "lt")
    tx = left + d.textlength(label, font=ti.font(16)) + 14
    ti._profile_text(d, (tx, y1 + 151), context, x2 - tx - 25, 15, 12, MUTED, kind="bold")
    d.line((left, y1 + 183, x2 - 27, y1 + 183), fill=rule)
    width = x2 - x1 - 48
    if title == "FIELDING":
        ti._profile_metrics(d, left, y1 + 207, width, metrics, size=34, label_size=16)
        if stats["catch_rate"] is not None:
            y = y2 - 63
            right = x2 - 27
            d.rounded_rectangle((left, y, right, y + 8), radius=4, fill=track)
            fill = (right - left) * stats["catch_rate"] / 100
            if fill:
                d.rounded_rectangle((left, y, left + max(4, fill), y + 8), radius=4, fill=MINT)
        return
    for i, group in enumerate((metrics[:4], metrics[4:])):
        ti._profile_metrics(d, left, y1 + 198 + 78 * i, width, group, size=33 if i == 0 else 29, label_size=16)


def _recent_chart(page, chart, track):
    d = page.d
    left, right = 73, 933
    ti._text(d, (left, 644), "RECENT PERFORMANCES", 23, WHITE, "lt", "head")
    if not chart:
        ti._text(d, (503, 752), "No recent match data", 21, MUTED, "mm")
        return
    for x, label, color in [(767, "RUNS", CORAL), (843, "WICKETS", VIOLET)]:
        d.ellipse((x, 652, x + 8, 660), fill=color)
        ti._text(d, (x + 14, 656), label, 16, MUTED, "lm")
    recent5 = chart[:5]
    # Per innings batted: a match where the player only bowled is not a scoreless innings.
    innings = [int(m.get("runs", 0)) for m in recent5 if int(m.get("balls_faced", 0)) > 0 or int(m.get("runs", 0)) > 0]
    form = f"{sum(innings) / len(innings):.0f} RUNS PER INNINGS" if innings else "NO INNINGS BATTED"
    wickets = sum(int(m.get("wickets", 0)) for m in recent5)
    ti._text(d, (left, 677), f"LAST {len(recent5)}: {form}  •  {wickets} WICKETS", 16, STEEL, "lt")
    ti._text(d, (right, 678), f"LAST {len(chart)} MATCHES", 16, MUTED, "rt")
    base_y, max_bar = 811, 92
    run_max = max(50, max(int(m.get("runs", 0)) for m in chart))
    wk_max = max(5, max(int(m.get("wickets", 0)) for m in chart))
    col_w = (right - left) / len(chart)
    d.line((left, base_y + 1, right, base_y + 1), fill=ti._profile_rule(page.theme))
    d.line((left, base_y - max_bar // 2, right, base_y - max_bar // 2), fill=track)
    for i, m in enumerate(chart):
        cx = left + col_w * (i + 0.5)
        runs, wickets = int(m.get("runs", 0)), int(m.get("wickets", 0))
        if int(m.get("balls_faced", 0)) > 0:
            h = max(4, round(max_bar * runs / run_max))
            d.rounded_rectangle((cx - 24, base_y - h, cx - 5, base_y), radius=4, fill=_tier(runs))
            ti._text(d, (cx - 15, base_y - h - 4), runs, 17, WHITE, "mb")
        if int(m.get("balls_bowled", 0)) > 0:
            h = max(4, round(max_bar * wickets / wk_max))
            d.rounded_rectangle((cx + 5, base_y - h, cx + 24, base_y), radius=4, fill=VIOLET if wickets else track)
            ti._text(d, (cx + 15, base_y - h - 4), wickets, 17, VIOLET if wickets else MUTED, "mb")
        opp = str(m.get("opponent") or "").strip()
        words = opp.replace("-", " ").split()
        tag = ("".join(w[0] for w in words[:3]) if len(words) > 1 else opp[:3]).upper() or f"#{i + 1}"
        ti._text(d, (cx, base_y + 11), tag, 15, MUTED, "mt")


def _fantasy_card(page, box, stats, ranks, track):
    d = page.d
    x1, y1, x2, _ = box
    left, right = x1 + 25, x2 - 25
    ti._text(d, (left, y1 + 24), "FANTASY POINTS", 20, GOLD, "lt", "head")
    _competition_rank(page, box, _rank_label(ranks, "fantasy"), GOLD, size=91, offset=39)
    ti._profile_text(d, (left - 1, y1 + 58), ti._num(stats["fantasy"]), 265, 64, 31)
    parts = [("BATTING", stats["bat_pts"], CORAL), ("BOWLING", stats["bowl_pts"], VIOLET)]
    if stats["fielding"]:
        parts.append(("FIELDING", stats["field_pts"], MINT))
    positive = [max(0.0, value) for _, value, _ in parts]
    total = sum(positive)
    width, y = right - left + 1, y1 + 126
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
        ti._profile_text(d, (x, y1 + 154), ti._num(value, 1), slot - 16, 31, 17)
        share = f"{(100 * part / total) if total else 0:.0f}%"
        ti._profile_text(d, (x, y1 + 189), f"{label}  ·  {share}", slot - 12, 16, 12, color, kind="bold")


def render(member, rows, *, avatar=None, team_logo=None, team_color=None, team_name=None, guild_name=None,
           competition_label=None, fielding_points=0, catches_caught=0, catches_dropped=0, fielding_enabled=True,
           recent_matches=None, ranks=None):
    """PNG BytesIO of Design 6. The legacy team_logo argument is ignored."""
    stats = collect(member, rows, fielding_points=fielding_points, catches_caught=catches_caught,
                    catches_dropped=catches_dropped, fielding_enabled=fielding_enabled)
    theme = _theme(team_color)
    track = ti._mix((17, 22, 34), theme["accent"], 0.14)
    cats = category_rows(stats)
    if stats["fielding"]:
        boxes = [(48, 244, 574, 604), (592, 244, 1118, 604), (1136, 244, 1552, 604)]
    else:
        boxes = [(48, 244, 791, 604), (809, 244, 1552, 604)]
    fantasy_box = (975, 622, 1552, 852)
    image = _background(team_color or art.SLATE).copy()
    page = SimpleNamespace(image=image, theme=theme)
    surfaces = [((48, 70, 1552, 226), None), ((48, 622, 957, 852), None), (fantasy_box, GOLD)]
    for box, accent in surfaces:
        panel(image, box, ti._mix(theme["accent"], accent, .62) if accent else theme["accent"],
              radius=19, featured=accent is None)
    for box, category in zip(boxes, cats):
        _category_surface(image, box, category[-1])
    page.d = ImageDraw.Draw(image)
    art.header(page.image, "PLAYER PROFILE", competition_label, theme["accent"])
    name = str(getattr(member, "name", "PLAYER"))
    _identity(page, name, str(team_name or "NO TEAM CONNECTED").upper(), avatar, track, stats)
    for box, category in zip(boxes, cats):
        _category_card(page, box, category, ranks, stats, track)
    _recent_chart(page, list(recent_matches or [])[:10], track)
    _fantasy_card(page, fantasy_box, stats, ranks, track)

    ti._profile_text(page.d, (60, 875), f"{(guild_name or 'GOOGLI MANAGER').upper()}  •  PLAYER PROFILE",
                     930, 15, 12, STEEL, kind="bold")
    ti._text(page.d, (1540, 875), "GENERATED FROM RECORDED LEAGUE STATS", 15, STEEL, "rt")
    out = io.BytesIO()
    page.image.save(out, format="PNG", optimize=False, compress_level=1)
    out.seek(0)
    return out
