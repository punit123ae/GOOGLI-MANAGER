"""Premium Design 6 player card for +stats (Pillow only, real database values).

The previous Design 6 ("analytics") renderer is kept unchanged in ``stats.make_stats_image_experience``
as ``stats.make_stats_image_design6_legacy`` and is used automatically if this one ever fails.

Layout (1600x900): identity card (rating, role, avatar with team-logo badge, impact bars) on the
left; four headline tiles, the batting / bowling (/ fielding) category cards, then recent
performances and the fantasy split on the right.  When fielding is disabled for the competition
the fielding card, its tile row, its split segment and its fantasy points disappear and the other
cards take over the space - there is never an empty panel or a zero catch count.
"""
import io

from PIL import Image

from . import teaminfo_image as ti

W, H = ti.W, ti.H
CORAL, VIOLET, MINT, GOLD = ti.CORAL, ti.VIOLET, ti.MINT, ti.GOLD
WHITE, MUTED, DIM, STEEL = ti.WHITE, ti.MUTED, ti.DIM, ti.STEEL
TRACK = (30, 44, 72)
DIVIDER = (36, 54, 86)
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
    return raw if raw.startswith("#") else f"#{raw}"


def _rank_pill(d, right, cy, label, accent):
    if label is None:
        return
    top3 = label[1:].isdigit() and int(label[1:]) <= 3
    width = int(d.textlength(label, font=ti.font(17))) + 26
    if top3:
        d.rounded_rectangle((right - width, cy - 15, right, cy + 15), radius=15, fill=GOLD)
        ti._text(d, (right - width / 2, cy), label, 17, (22, 28, 44), "mm")
    else:
        color = DIM if label == "NQ" else accent
        d.rounded_rectangle((right - width, cy - 15, right, cy + 15), radius=15, outline=color, width=2)
        ti._text(d, (right - width / 2, cy), label, 17, color, "mm")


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
            ("HIGH SCORE", _num(c["high"])), ("FIFTIES / 100S", f"{c['fifties']} / {c['hundreds']}" if bat else "—"),
            ("INNINGS", c["bat_inn"] if bat else "—"), ("NOT OUTS", t["not_outs"] if bat else "—")], "runs", CORAL),
        ("BOWLING", "TOTAL WICKETS", t["wickets"] if bowl else "—", f"{c['bowl_inn']} INNINGS", [
            ("AVERAGE", _num(t["bowl_avg"]) if bowl and t["wickets"] else "—"), ("ECONOMY", _num(t["economy"]) if bowl else "—"),
            ("STRIKE RATE", _num(t["bowl_sr"]) if bowl and t["wickets"] else "—"), ("BEST FIGURES", _num(c["best"])),
            ("OVERS", _num(t["overs"]) if bowl else "—"), ("3W / 5W", f"{c['three_w']} / {c['five_w']}" if bowl else "—")], "wickets", VIOLET),
    ]
    if c["fielding"]:
        seen = c["chances"] > 0
        cats.append(("FIELDING", "CATCHES TAKEN", c["caught"] if seen else "—", f"{c['chances']} CHANCES", [
            ("DROPPED", c["dropped"] if seen else "—"), ("SUCCESS RATE", f"{c['catch_rate']:.0f}%" if seen else "—"),
            ("FANTASY PTS", _num(c["field_pts"])), ("CHANCES", c["chances"] if seen else "—")], "fld_caught", MINT))
    return cats


def render(member, rows, *, avatar=None, team_logo=None, team_color=None, team_name=None, guild_name=None,
           competition_label=None, fielding_points=0, catches_caught=0, catches_dropped=0, fielding_enabled=True,
           recent_matches=None, ranks=None):
    """PNG BytesIO of the premium Design 6 card."""
    c = collect(member, rows, fielding_points=fielding_points, catches_caught=catches_caught,
                catches_dropped=catches_dropped, fielding_enabled=fielding_enabled)
    ranks = dict(ranks or {})
    t = c["t"]
    theme = _theme(team_logo, team_color)
    accent, accent2 = theme["accent"], theme["accent2"]
    name = str(getattr(member, "name", "PLAYER"))
    team = str(team_name or "NO TEAM CONNECTED").upper()
    cats = category_rows(c)

    page = ti._Page(theme)
    page.card((50, 22, 1550, 106), 24)
    page.card((50, 126, 500, 852), 26)
    for x in (520, 788, 1056, 1324):
        page.card((x, 126, x + 226, 266), 20)
    n = len(cats)
    gap = 20
    cw = (1030 - gap * (n - 1)) // n
    cat_boxes = [(520 + i * (cw + gap), 286, 520 + i * (cw + gap) + cw, 650) for i in range(n)]
    for box in cat_boxes:
        page.card(box, 24)
    page.card((520, 670, 1160, 852), 24)
    page.card((1180, 670, 1550, 852), 24)
    d = page.seal()

    # ---------------- header ----------------
    badge = ti._round_image(theme["logo"], 58, ring=accent, ring_w=3, initial=name[:1], contain=True)
    ti._paste(page.image, badge, (72, 34))
    ti._text(d, (150, 29), f"{(guild_name or 'GOOGLI MANAGER').upper()}  •  PLAYER PROFILE", 15, accent)
    ti._text(d, (150, 53), ti._clip(d, name.upper(), 900, 34, "head"), 34, WHITE, kind="head")
    if competition_label:
        ti._text(d, (1526, 62), ti._clip(d, str(competition_label).upper(), 420, 20), 20, STEEL, "rm")

    # ---------------- identity card ----------------
    ti._text(d, (84, 152), "OVERALL RATING", 15, accent)
    ti._text(d, (84, 170), c["rating"], 120, WHITE, kind="head")
    ti._text(d, (250, 250), "/ 100", 20, MUTED)
    ti._pill(d, 366, 150, c["role"], 15, fill=accent, fg=(12, 18, 32), pad=14, h=32)
    ring = ti._round_image(ti._open(avatar), 236, ring=accent, ring_w=6, initial=name[:1])
    ti._paste(page.image, ring, (70 + (360 - ring.width) // 2 + 20, 332))
    badge = ti._round_image(theme["logo"], 76, ring=(14, 24, 46), ring_w=5, initial=team[:1], contain=True)
    ti._paste(page.image, badge, (352, 502))
    ti._text(d, (84, 590), ti._clip(d, name, 380, 34, "head"), ti._fit(d, name, 380, 34, 22, "head"), WHITE, kind="head")
    ti._text(d, (84, 632), ti._clip(d, team, 380, 18), 18, MUTED)
    for i, (label, value, color) in enumerate([("BATTING IMPACT", c["bat_impact"], CORAL), ("BOWLING IMPACT", c["bowl_impact"], VIOLET)]):
        by = 690 + i * 70
        ti._text(d, (84, by), label, 14, MUTED)
        ti._text(d, (466, by - 4), round(value), 30, WHITE, "ra", "head")
        d.rounded_rectangle((84, by + 32, 466, by + 42), radius=5, fill=TRACK)
        fill = max(10, int(382 * min(100, value) / 100)) if value > 0 else 0
        if fill:
            d.rounded_rectangle((84, by + 32, 84 + fill, by + 42), radius=5, fill=color)

    # ---------------- headline tiles ----------------
    tiles = [("MATCHES", t["matches"], WHITE, None), ("RUNS", t["runs"] if c["bat_inn"] else "—", CORAL, "runs"),
             ("WICKETS", t["wickets"] if c["bowl_inn"] else "—", VIOLET, "wickets"),
             ("FANTASY", ti._num(c["fantasy"]) if rows else "—", GOLD, "fantasy")]
    for (label, value, color, key), x in zip(tiles, (520, 788, 1056, 1324)):
        ti._text(d, (x + 24, 146), label, 15, MUTED)
        d.rounded_rectangle((x + 24, 172, x + 64, 177), radius=3, fill=color)
        ti._text(d, (x + 24, 194), value, ti._fit(d, value, 180, 64, 34, "head"), color, kind="head")
        _rank_pill(d, x + 206, 152, _rank_label(ranks, key), color)

    # ---------------- category cards ----------------
    for box, (title, hero_label, hero_value, sub, stat_rows, key, color) in zip(cat_boxes, cats):
        x1, y1, x2, y2 = box
        d.rounded_rectangle((x1 + 26, y1, x2 - 26, y1 + 5), radius=3, fill=color)
        ti._text(d, (x1 + 26, y1 + 22), title, 30, color, kind="head")
        ti._text(d, (x2 - 26, y1 + 30), sub, 15, MUTED, "ra")
        ti._text(d, (x1 + 26, y1 + 72), hero_label, 15, MUTED)
        ti._text(d, (x1 + 26, y1 + 90), hero_value, 68, WHITE, kind="head")
        _rank_pill(d, x2 - 26, y1 + 118, _rank_label(ranks, key), color)
        cols = 2
        cell_w = (x2 - x1 - 52) / cols
        rows_n = (len(stat_rows) + cols - 1) // cols
        top, bottom = y1 + 182, y2 - 14
        step = (bottom - top) / rows_n
        for i, (label, value) in enumerate(stat_rows):
            cx = x1 + 26 + (i % cols) * cell_w
            cy = top + (i // cols) * step
            d.line((cx, cy - 6, cx + cell_w - 18, cy - 6), fill=DIVIDER, width=1)
            ti._text(d, (cx, cy + 4), label, 13, DIM)
            shade = DIM if value == "—" else WHITE
            ti._text(d, (cx, cy + 20), ti._clip(d, str(value), cell_w - 24, 30, "head"), 30, shade, kind="head")
        if c["fielding"] and title == "FIELDING" and c["catch_rate"] is not None:
            by = y2 - 26
            d.rounded_rectangle((x1 + 26, by, x2 - 26, by + 12), radius=6, fill=TRACK)
            d.rounded_rectangle((x1 + 26, by, x1 + 26 + max(12, int((x2 - x1 - 52) * c["catch_rate"] / 100)), by + 12), radius=6, fill=MINT)

    # ---------------- recent performances ----------------
    chart = list(recent_matches or [])[:10]            # newest -> oldest, as passed by +stats
    ti._text(d, (548, 688), "RECENT PERFORMANCES", 20, WHITE, kind="head")
    if chart:
        ti._text(d, (1136, 694), f"LAST {len(chart)} INNINGS", 13, MUTED, "ra")
        base_y, max_bar = 806, 70
        run_max = max(50, max(int(m.get("runs", 0)) for m in chart))
        wk_max = max(5, max(int(m.get("wickets", 0)) for m in chart))
        col_w = 580 / len(chart)
        d.line((548, base_y + 2, 1132, base_y + 2), fill=DIVIDER, width=2)
        for i, m in enumerate(chart):
            cx = 548 + col_w * (i + 0.5)
            runs_v, wk = int(m.get("runs", 0)), int(m.get("wickets", 0))
            did_bat, did_bowl = int(m.get("balls_faced", 0)) > 0, int(m.get("balls_bowled", 0)) > 0
            half = min(14, col_w / 2 - 3)
            if did_bat:
                h = max(4, round(max_bar * runs_v / run_max))
                d.rounded_rectangle((cx - half - 1, base_y - h, cx - 1, base_y), radius=4, fill=_tier(runs_v))
                ti._text(d, (cx - half / 2 - 1, base_y - h - 3), runs_v, 14, WHITE, "mb")
            if did_bowl:
                h = max(4, round(max_bar * wk / wk_max))
                d.rounded_rectangle((cx + 1, base_y - h, cx + half + 1, base_y), radius=4, fill=VIOLET if wk else TRACK)
                ti._text(d, (cx + half / 2 + 1, base_y - h - 3), wk, 14, VIOLET if wk else DIM, "mb")
            opp = str(m.get("opponent") or "").strip()
            words = [w for w in opp.replace("-", " ").split() if w]
            tag = ("".join(w[0] for w in words[:3]) if len(words) > 1 else opp[:3]).upper() or f"#{i + 1}"
            ti._text(d, (cx, base_y + 8), tag, 12, MUTED, "mt")
        recent5 = chart[:5]
        if recent5:
            avg = sum(int(m.get("runs", 0)) for m in recent5) / len(recent5)
            ti._text(d, (548, 718), f"LAST {len(recent5)}: {avg:.0f} RUNS PER INNINGS  •  {sum(int(m.get('wickets', 0)) for m in recent5)} WICKETS", 13, STEEL)
    else:
        ti._text(d, (840, 770), "NOT ENOUGH RECENT MATCH DATA", 18, DIM, "mm")

    # ---------------- fantasy split ----------------
    parts = [("BATTING", c["bat_pts"], CORAL), ("BOWLING", c["bowl_pts"], VIOLET)]
    if c["fielding"]:
        parts.append(("FIELDING", c["field_pts"], MINT))
    ti._text(d, (1206, 688), "FANTASY SPLIT", 20, WHITE, kind="head")
    ti._text(d, (1524, 684), ti._num(c["fantasy"]), 30, GOLD, "ra", "head")
    bx1, bx2, by1 = 1206, 1524, 738
    d.rounded_rectangle((bx1, by1, bx2, by1 + 24), radius=12, fill=TRACK)
    positive = [max(0.0, float(v)) for _, v, _ in parts]
    total = sum(positive)
    if total > 0:
        mask = Image.new("L", (W, H), 0)
        ti.ImageDraw.Draw(mask).rounded_rectangle((bx1, by1, bx2, by1 + 24), radius=12, fill=255)
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ld = ti.ImageDraw.Draw(layer)
        cursor = float(bx1)
        for value, (_, _, color) in zip(positive, parts):
            seg = (bx2 - bx1) * value / total
            x0, x1 = round(cursor), round(cursor + seg) - 2
            if value > 0 and x1 >= x0:
                ld.rectangle((x0, by1, x1, by1 + 24), fill=color + (255,))
            cursor += seg
        layer.putalpha(ti.ImageChops.multiply(layer.getchannel("A"), mask))
        page.image = Image.alpha_composite(page.image.convert("RGBA"), layer).convert("RGB")
        d = ti.ImageDraw.Draw(page.image)
    slot = (bx2 - bx1) / len(parts)
    for i, ((label, value, color), part) in enumerate(zip(parts, positive)):
        lx = bx1 + i * slot
        d.ellipse((lx, 786, lx + 11, 797), fill=color)
        ti._text(d, (lx + 17, 792), label, 13, MUTED, "lm")
        ti._text(d, (lx, 804), ti._num(value, 1), 24, WHITE, kind="head")
        ti._text(d, (lx, 834), f"{(100 * part / total) if total else 0:.0f}%", 13, DIM)

    ti._text(d, (60, 872), f"{(guild_name or 'GOOGLI MANAGER').upper()}  •  PLAYER PROFILE", 13, DIM)
    ti._text(d, (1540, 872), "GENERATED FROM RECORDED LEAGUE STATS", 13, DIM, "ra")
    out = io.BytesIO()
    page.image.save(out, format="PNG", optimize=False, compress_level=1)
    out.seek(0)
    return out
