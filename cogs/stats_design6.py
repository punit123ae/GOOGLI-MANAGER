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
    rule = ti._profile_rule(theme)
    track = ti._mix((17, 22, 34), accent, 0.14)

    page = ti._Page(theme)
    identity = (48, 70, 458, 852)
    right = 478
    edges = (right, 751, 1024, 1297)
    tile_boxes = [(x, 70, x + 255, 210) for x in edges]
    n = len(cats)
    gap = 18
    cw = (1552 - right - gap * (n - 1)) / n
    cat_boxes = [(round(right + i * (cw + gap)), 228, round(right + i * (cw + gap) + cw), 609)
                 for i in range(n)]
    surfaces = [(identity, None)] + [(box, None) for box in tile_boxes]
    surfaces.extend((box, stats[-1]) for box, stats in zip(cat_boxes, cats))
    surfaces.extend([((right, 627, 1148, 852), None), ((1166, 627, 1552, 852), None)])
    ti._profile_surfaces(page, surfaces)
    ti._profile_header(page, "PLAYER PROFILE", competition_label)
    d = page.d

    # ---------------- identity card ----------------
    ti._text(d, (76, 98), "OVERALL RATING", 15, accent2, "lt")
    rating = str(c["rating"])
    ti._text(d, (73, 128), rating, 104, WHITE, "lt", "head")
    end_rating = 73 + d.textlength(rating, font=ti.font(104, "head"))
    ti._text(d, (end_rating + 12, 199), "/ 100", 20, MUTED, "lt")
    role = str(c["role"])
    role_w = int(d.textlength(role, font=ti.font(15))) + 26
    ti._pill(d, 430 - role_w, 91, role, 15, fill=track, fg=accent2, outline=rule, pad=13, h=31)
    d.line((76, 238, 430, 238), fill=rule)
    ti._profile_badge(page, (139, 266), ti._open(avatar), 222, accent, name[:1])
    ti._profile_badge(page, (314, 433), theme["logo"], 69, accent, team[:1], contain=True)
    ti._profile_text(d, (253, 528), name, 355, 41, 23, anchor="mt")
    ti._profile_text(d, (253, 580), team, 354, 18, 14, accent2, "mt", "bold")
    d.line((76, 622, 430, 622), fill=rule)
    for i, (label, value, color) in enumerate([("BATTING IMPACT", c["bat_impact"], CORAL),
                                               ("BOWLING IMPACT", c["bowl_impact"], VIOLET)]):
        by = 659 + i * 78
        ti._text(d, (76, by), label, 15, MUTED, "lt")
        ti._text(d, (430, by - 4), round(value), 31, WHITE, "rt", "head")
        d.rounded_rectangle((76, by + 33, 430, by + 43), radius=5, fill=track)
        fill = max(10, int(354 * min(100, value) / 100)) if value > 0 else 0
        if fill:
            d.rounded_rectangle((76, by + 33, 76 + fill, by + 43), radius=5, fill=color)

    # ---------------- headline tiles ----------------
    tiles = [("MATCHES", t["matches"], WHITE, None), ("RUNS", t["runs"] if c["bat_inn"] else "—", CORAL, "runs"),
             ("WICKETS", t["wickets"] if c["bowl_inn"] else "—", VIOLET, "wickets"),
             ("FANTASY", ti._num(c["fantasy"]) if rows else "—", GOLD, "fantasy")]
    for (label, value, color, key), x in zip(tiles, edges):
        ti._text(d, (x + 24, 95), label, 16, MUTED, "lt")
        ti._profile_text(d, (x + 23, 125), value, 204, 66, 31, color)
        d.rounded_rectangle((x + 24, 187, x + 61, 190), radius=2, fill=color)
        _rank_pill(d, x + 231, 103, _rank_label(ranks, key), color)

    # ---------------- category cards ----------------
    for box, (title, hero_label, hero_value, sub, stat_rows, key, color) in zip(cat_boxes, cats):
        x1, y1, x2, y2 = box
        d.rounded_rectangle((x1 + 24, y1 + 27, x1 + 30, y1 + 43), radius=3, fill=color)
        ti._text(d, (x1 + 41, y1 + 25), title, 23, color, "lt", "head")
        ti._profile_text(d, (x2 - 24, y1 + 28), sub, 118, 14, 12, MUTED, "rt", "bold")
        ti._text(d, (x1 + 24, y1 + 73), hero_label, 15, MUTED, "lt")
        ti._profile_text(d, (x1 + 23, y1 + 100), hero_value, x2 - x1 - 135, 71, 29)
        _rank_pill(d, x2 - 24, y1 + 118, _rank_label(ranks, key), color)
        cell_w = (x2 - x1 - 48) / 2
        rows_n = (len(stat_rows) + 1) // 2
        step = (y2 - y1 - 203 - (22 if title == "FIELDING" else 0)) / rows_n
        for i, (label, value) in enumerate(stat_rows):
            cx = x1 + 24 + (i % 2) * cell_w
            cy = y1 + 178 + (i // 2) * step
            d.line((cx, cy, cx + cell_w - 16, cy), fill=rule)
            ti._profile_text(d, (cx, cy + 10), label, cell_w - 16, 14, 12, MUTED, kind="bold")
            ti._profile_text(d, (cx, cy + 31), value, cell_w - 16, 29, 17, MUTED if value == "—" else WHITE)
        if title == "FIELDING" and c["catch_rate"] is not None:
            by = y2 - 31
            d.rounded_rectangle((x1 + 24, by, x2 - 24, by + 10), radius=5, fill=track)
            fill = (x2 - x1 - 48) * c["catch_rate"] / 100
            if fill:
                d.rounded_rectangle((x1 + 24, by, x1 + 24 + max(5, fill), by + 10), radius=5, fill=MINT)

    # ---------------- recent performances ----------------
    chart = list(recent_matches or [])[:10]            # newest -> oldest, as passed by +stats
    left, chart_right = 502, 1124
    ti._text(d, (left, 653), "RECENT PERFORMANCES", 21, WHITE, "lt", "head")
    if chart:
        for x, label, color in [(952, "RUNS", CORAL), (1033, "WICKETS", VIOLET)]:
            d.ellipse((x, 659, x + 7, 666), fill=color)
            ti._text(d, (x + 13, 663), label, 13, MUTED, "lm")
        recent5 = chart[:5]
        avg = sum(int(m.get("runs", 0)) for m in recent5) / len(recent5)
        wickets = sum(int(m.get("wickets", 0)) for m in recent5)
        ti._text(d, (left, 686), f"LAST {len(recent5)}: {avg:.0f} RUNS PER INNINGS  •  {wickets} WICKETS",
                 14, STEEL, "lt")
        ti._text(d, (chart_right, 686), f"LAST {len(chart)} INNINGS", 13, MUTED, "rt")
        base_y, max_bar = 813, 92
        run_max = max(50, max(int(m.get("runs", 0)) for m in chart))
        wk_max = max(5, max(int(m.get("wickets", 0)) for m in chart))
        col_w = (chart_right - left) / len(chart)
        for y in (base_y, base_y - max_bar // 2):
            d.line((left, y, chart_right, y), fill=rule)
        for i, m in enumerate(chart):
            cx = left + col_w * (i + 0.5)
            runs_v, wk = int(m.get("runs", 0)), int(m.get("wickets", 0))
            did_bat, did_bowl = int(m.get("balls_faced", 0)) > 0, int(m.get("balls_bowled", 0)) > 0
            half = min(9, col_w / 6)
            if did_bat:
                h = max(4, round(max_bar * runs_v / run_max))
                d.rounded_rectangle((cx - half * 2 - 3, base_y - h, cx - 3, base_y), radius=3, fill=_tier(runs_v))
                ti._text(d, (cx - half - 3, base_y - h - 4), runs_v, 14, WHITE, "mb")
            if did_bowl:
                h = max(4, round(max_bar * wk / wk_max))
                d.rounded_rectangle((cx + 3, base_y - h, cx + half * 2 + 3, base_y), radius=3, fill=VIOLET if wk else track)
                ti._text(d, (cx + half + 3, base_y - h - 4), wk, 14, VIOLET if wk else MUTED, "mb")
            opp = str(m.get("opponent") or "").strip()
            words = [w for w in opp.replace("-", " ").split() if w]
            tag = ("".join(w[0] for w in words[:3]) if len(words) > 1 else opp[:3]).upper() or f"#{i + 1}"
            ti._text(d, (cx, base_y + 10), tag, 12, MUTED, "mt")
    else:
        ti._text(d, (825, 754), "NOT ENOUGH RECENT MATCH DATA", 18, MUTED, "mm")

    # ---------------- fantasy split ----------------
    parts = [("BATTING", c["bat_pts"], CORAL), ("BOWLING", c["bowl_pts"], VIOLET)]
    if c["fielding"]:
        parts.append(("FIELDING", c["field_pts"], MINT))
    bx1, bx2, by1 = 1190, 1528, 721
    ti._text(d, (bx1, 653), "FANTASY SPLIT", 21, WHITE, "lt", "head")
    ti._profile_text(d, (bx2, 649), ti._num(c["fantasy"]), 148, 34, 22, GOLD, "rt")
    d.rounded_rectangle((bx1, by1, bx2, by1 + 19), radius=9, fill=track)
    positive = [max(0.0, float(v)) for _, v, _ in parts]
    total = sum(positive)
    if total > 0:
        width = bx2 - bx1 + 1
        mask = Image.new("L", (width, 20))
        ti.ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, 19), radius=9, fill=255)
        split = Image.new("RGB", (width, 20), track)
        sd = ti.ImageDraw.Draw(split)
        cursor = 0.0
        for value, (_, _, color) in zip(positive, parts):
            end = cursor + width * value / total
            first, last = round(cursor), round(end) - 1
            if first <= last:
                sd.rectangle((first, 0, last, 19), fill=color)
                if first:
                    sd.line((first, 0, first, 19), fill=track)
            cursor = end
        page.image.paste(split, (bx1, by1), mask)
    slot = (bx2 - bx1) / len(parts)
    for i, ((label, value, color), part) in enumerate(zip(parts, positive)):
        lx = bx1 + i * slot
        d.ellipse((lx, 769, lx + 8, 777), fill=color)
        ti._profile_text(d, (lx + 15, 774), label, slot - 17, 14, 12, MUTED, "lm", "bold")
        ti._profile_text(d, (lx, 792), ti._num(value, 1), slot - 14, 27, 17)
        ti._text(d, (lx, 824), f"{(100 * part / total) if total else 0:.0f}%", 14, MUTED, "lt")

    ti._profile_text(d, (60, 875), f"{(guild_name or 'GOOGLI MANAGER').upper()}  •  PLAYER PROFILE",
                     930, 13, 12, DIM, kind="bold")
    ti._text(d, (1540, 875), "GENERATED FROM RECORDED LEAGUE STATS", 13, DIM, "rt")
    out = io.BytesIO()
    page.image.save(out, format="PNG", optimize=False, compress_level=1)
    out.seek(0)
    return out
