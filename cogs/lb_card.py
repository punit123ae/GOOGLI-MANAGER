"""Googli Manager leaderboard cards. Entries already carry their competition positions."""
import io

from . import teaminfo_image as ti

CATEGORY_COLORS = {
    "Batting": ti.CORAL, "Bowling": ti.VIOLET, "Fielding": ti.MINT,
    "Team Fielding": ti.MINT, "Fantasy Points": ti.GOLD,
}


def _portrait(page, entry, x, y, size, color):
    name = entry["name"]
    avatar = ti._open(entry.get("avatar"))
    logo = ti._open(entry.get("logo"))
    team = entry.get("team")
    if entry.get("is_team"):
        ti._profile_badge(page, (x, y), logo, size, color, name[:1], contain=True)
        return
    ti._profile_badge(page, (x, y), avatar, size, color, name[:1])
    if logo is not None:
        sub = size // 3
        ti._profile_badge(page, (x + size - sub + 4, y + size - sub + 4), logo,
                          sub, color, (team or name)[:1], contain=True)


def _movement(d, xy, delta):
    if delta:
        arrow, color = ("↑", ti.WIN) if delta > 0 else ("↓", ti.LOSS)
        ti._profile_text(d, xy, f"{arrow}{abs(delta)}", 79, 14, 11, color, "lm", "bold")


def _featured(page, box, entry, color):
    x, y, right, _ = box
    d = page.d
    rank = entry["rank"]
    edge = ti.GOLD if rank == 1 else color
    paper = page.image.getpixel((right - 60, y + 69))
    ti._profile_text(d, (right - 21, y + 37), f"{rank:02}", 148, 110, 36,
                     ti._mix(paper, edge, 0.16), "rt")
    ti._text(d, (x + 26, y + 28), f"RANK {rank:02}", 16, edge, "lm", "bold")
    _movement(d, (x + 108, y + 29), entry.get("delta"))
    _portrait(page, entry, x + 25, y + 50, 75, edge)
    tx = x + 123
    ti._profile_text(d, (tx, y + 55), entry["name"], right - tx - 116, 35, 20)
    if entry.get("team"):
        ti._profile_text(d, (tx, y + 101), entry["team"].upper(), right - tx - 118,
                         15, 12, ti.MUTED, kind="bold")
    ti._profile_text(d, (x + 24, y + 145), entry["value"], 170, 58, 24, color)
    stats = entry.get("support", [])
    if stats:
        slot = (right - x - 222) / len(stats)
        for i, (label, value) in enumerate(stats):
            sx = x + 205 + slot * i
            ti._profile_text(d, (sx, y + 150), value, slot - 5, 25, 16)
            ti._profile_text(d, (sx, y + 179), label, slot - 5, 13, 11, ti.MUTED, kind="bold")
    if entry.get("recent"):
        ti._profile_text(d, (x + 26, y + 211), entry["recent"], right - x - 52,
                         15, 12, ti.STEEL, kind="bold")


def _row(page, entry, y, color):
    d = page.d
    ti._profile_text(d, (83, y + 29), f"{entry['rank']:02}", 65, 26, 17, ti.STEEL, "mm")
    _movement(d, (119, y + 29), entry.get("delta"))
    _portrait(page, entry, 193, y + 7, 37, color)
    team = entry.get("team")
    ti._profile_text(d, (254, y + (18 if team else 29)), entry["name"], 372,
                     24, 16, ti.WHITE, "lm")
    if team:
        ti._profile_text(d, (254, y + 42), team, 370, 14, 12, ti.MUTED, "lm", "reg")
    for i, (label, value) in enumerate(entry.get("support", [])):
        x = 633 + i * 122
        ti._profile_text(d, (x, y + 12), value, 111, 20, 15)
        ti._profile_text(d, (x, y + 36), label, 111, 13, 11, ti.MUTED, kind="bold")
    if entry.get("recent"):
        ti._profile_text(d, (1005, y + 29), entry["recent"], 297, 15, 12, ti.STEEL, "lm", "bold")
    ti._profile_text(d, (1525, y + 29), entry["value"], 206, 30, 18, color, "rm")


def render_card(competition, category, stat_label, entries, page_number, pages, total, *, server_name="", you=None):
    """Render at the same 1600×900 size as the player and team profile cards."""
    color = CATEGORY_COLORS.get(category, ti.DEFAULT_ACCENT)
    theme = {"accent": color, "accent2": ti._lighten(color, 0.35), "bg": ti._backdrop_color(color)}
    page = ti._Page(theme)
    entries = entries[:10]
    podium = [entry for entry in entries if entry["rank"] <= 3]
    rows = [entry for entry in entries if entry["rank"] > 3]
    boxes = [(48 + i * 508, 136, 536 + i * 508, 374) for i in range(len(podium))]
    surfaces = [(box, ti._mix(color, ti.GOLD, 0.30) if entry["rank"] == 1 else color)
                for box, entry in zip(boxes, podium)]
    top = 416 if podium else 147
    step = 61 if podium else 69
    if rows or not entries:
        bottom = min(848, top + len(rows) * step + 8) if rows else 848
        surfaces.append(((48, top, 1552, bottom), None))
    ti._refined_surfaces(page, surfaces)
    ti._profile_header(page, "LEADERBOARD", competition)
    d = page.d
    ti._profile_text(d, (50, 76), stat_label.upper(), 1145, 47, 24)
    ti._profile_text(d, (1551, 93), category.upper(), 320, 17, 13, color, "rm", "bold")
    for box, entry in zip(boxes, podium):
        _featured(page, box, entry, color)

    if rows:
        title_y = top - 25 if podium else 124
        for label, x in [("POSITION", 56), ("PLAYER" if category != "Team Fielding" else "TEAM", 254),
                         ("SUPPORTING STATS", 633), ("VALUE", 1477)]:
            ti._text(d, (x, title_y), label, 14, ti.MUTED, "lt")
        for i, entry in enumerate(rows):
            y = top + 3 + i * step
            _row(page, entry, y, color)
            if i < len(rows) - 1:
                d.line((60, y + step - 1, 1540, y + step - 1), fill=ti._mix((15, 21, 31), color, 0.12))
    elif not entries:
        ti._text(d, (800, 472), "No qualifying records in this competition yet", 26, ti.MUTED, "mm")
    if server_name:
        ti._profile_text(d, (50, 875), server_name.upper(), 428, 14, 12, ti.MUTED, "lm", "bold")
    if you is not None:
        rank = you.get("rank")
        label = f"YOUR RANK  #{rank}  ·  {you['value']}" if rank else "YOUR RANK  —"
        ti._profile_text(d, (800, 875), label, 520, 15, 12, ti.WHITE, "mm", "bold")
    kind = "TEAMS" if category == "Team Fielding" else "PLAYERS"
    ranks = f"{entries[0]['rank']}–{entries[-1]['rank']} / {total} {kind}" if entries else f"0 {kind}"
    ti._text(d, (1552, 875), f"{ranks}   ·   PAGE {page_number}/{pages}", 15, ti.MUTED, "rm")
    return ti._png(page.image)
