"""RPWR points-table design (1672x941 Googli Manager background, exactly 10 rows per page).

The background image is used unmodified except for the digits of the POS column
on pages after the first, which are redrawn. Pillow only; no Discord imports.
"""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import ranking

HERE = Path(__file__).resolve().parent
BACKGROUND = HERE / "points_table_rpwr_bg.png"
ROWS_PER_PAGE = 10

# Grid measured from the background (horizontal rules / vertical rules).
ROW_LINES = (334.5, 383, 433, 482, 531.5, 581, 630, 679.5, 728, 777, 827)
ROW_CENTRES = tuple(round((a + b) / 2) for a, b in zip(ROW_LINES, ROW_LINES[1:]))
POS_X, TEAM_LEFT, TEAM_RIGHT = 176, 300, 654
LOGO_X, LOGO_SIZE = 268, 34
P_X, W_X, L_X, PTS_X, RPWR_X = 724, 837, 949, 1077, 1235
FORM_LEFT, FORM_RIGHT = 1333, 1548
GROUP_LABEL = (836, 886)

WHITE, GREEN, RED, CYAN = (255, 255, 255), (46, 230, 90), (255, 64, 64), (120, 245, 255)
_FONTS = (HERE / "Agrandir-TextBold.otf", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))
_cache = {}


def font(size):
    if size not in _cache:
        for path in _FONTS:
            try:
                _cache[size] = ImageFont.truetype(str(path), size)
                break
            except OSError:
                continue
        else:
            _cache[size] = ImageFont.load_default()
    return _cache[size]


def fit(draw, text, width, start, minimum=22):
    """(font, text): shrink down to ``minimum`` then truncate with an ellipsis."""
    for size in range(start, minimum - 1, -1):
        f = font(size)
        box = draw.textbbox((0, 0), text, font=f)
        if box[2] - box[0] <= width:
            return f, text
    f = font(minimum)
    while len(text) > 1 and draw.textbbox((0, 0), text + "…", font=f)[2] > width:
        text = text[:-1]
    return f, text.rstrip() + "…"


def _cell_fill(image, y):
    """Darkest sample of the empty POS cell (away from the digits and rules)."""
    samples = [image.getpixel((x, y + dy)) for x in (132, 140, 215, 224) for dy in (-8, 0, 8)]
    return sorted(samples, key=sum)[len(samples) // 2]


def _circle_logo(data, size):
    try:
        img = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    img.putalpha(mask.resize((size, size), Image.LANCZOS))
    return img


def make_rpwr_table_image(group_name, rows, *, rank_offset=0):
    """Render one page. ``rows`` hold team_name, matches_won, matches_lost, points,
    history, rpwr (Fraction | ranking.INF | None) and optional ``logo`` bytes."""
    if len(rows) > ROWS_PER_PAGE:
        raise ValueError(f"This design holds {ROWS_PER_PAGE} teams per page.")
    image = Image.open(BACKGROUND).convert("RGB")
    draw = ImageDraw.Draw(image)
    num = font(30)
    if rank_offset:
        # Later pages: the preprinted 1-10 must not show in rows that stay empty.
        for y in ROW_CENTRES[len(rows):]:
            draw.rectangle((140, y - 19, 214, y + 19), fill=_cell_fill(image, y))
    for index, row in enumerate(rows):
        y = ROW_CENTRES[index]
        if rank_offset:
            fill = _cell_fill(image, y)
            draw.rectangle((140, y - 19, 214, y + 19), fill=fill)
            draw.text((POS_X, y), str(rank_offset + index + 1), font=font(40), fill=CYAN, anchor="mm")
        name = str(row["team_name"]).upper()
        left = TEAM_LEFT
        logo = _circle_logo(row["logo"], LOGO_SIZE) if row.get("logo") else None
        if logo is not None:
            image.paste(logo, (LOGO_X - LOGO_SIZE // 2, y - LOGO_SIZE // 2), logo)
        else:
            left = TEAM_LEFT - 34
        team_font, name = fit(draw, name, TEAM_RIGHT - left, 30)
        draw.text((left, y), name, font=team_font, fill=WHITE, anchor="lm")
        wins, losses = int(row["matches_won"]), int(row["matches_lost"])
        for x, text, colour in ((P_X, wins + losses, WHITE), (W_X, wins, GREEN), (L_X, losses, RED),
                                (PTS_X, int(row["points"]), WHITE)):
            draw.text((x, y), str(text), font=num, fill=colour, anchor="mm")
        value = row.get("rpwr")
        text = ranking.display(value)
        draw.text((RPWR_X, y), text, font=fit(draw, text, 150, 30)[0], fill=WHITE if value is not None else (140, 170, 180), anchor="mm")
        slot = (FORM_RIGHT - FORM_LEFT) / 5
        for i, result in enumerate(list(row.get("history", []))[-5:]):
            draw.text((round(FORM_LEFT + slot * (i + .5)), y), result, font=font(30),
                      fill=GREEN if result == "W" else RED, anchor="mm")
    label = str(group_name).strip()
    label = label.upper() if label.casefold().startswith("group") else f"GROUP {label.upper()}"
    draw.text(GROUP_LABEL, label, font=font(34), fill=CYAN, anchor="mm")
    out = io.BytesIO()
    image.save(out, format="PNG", compress_level=3)
    out.seek(0)
    return out


def paginate(rows):
    """[(page_index, rows)] with exactly up to 10 teams per page."""
    return [(i // ROWS_PER_PAGE, rows[i:i + ROWS_PER_PAGE]) for i in range(0, max(len(rows), 1), ROWS_PER_PAGE)]
