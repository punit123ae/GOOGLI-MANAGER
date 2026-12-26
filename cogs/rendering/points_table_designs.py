"""Points-table designs, one per ranking method (Pillow only, no Discord imports).

    tiebreak -> NORMAL  POS TEAM P W L PTS FORM
    rpwr     -> RPWR    POS TEAM P W L PTS RPWR FORM
    nrr      -> NRR     POS TEAM P W L PTS NRR FORM

Every background is a 1672x941 image with exactly 10 rows; its grid was measured
from the picture itself (``ROW_LINES`` are the horizontal rules, the column
centres come from the vertical rules). The backgrounds are used unmodified,
except that the preprinted POS digits are removed (smoothly, see
``clean_template``) on pages after the first so the real positions can be drawn.

The original ``points_table_landscape_bg.png`` / ``points table.py`` renderer and
the first RPWR-only module stay in the repository as backups: set
``CLASSIC_NORMAL = True`` to use the classic renderer for Tie Breakers again.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from cogs.standings import ranking
from cogs.shared.paths import ASSETS_DIR

HERE = ASSETS_DIR
ROWS_PER_PAGE = 10
CLASSIC_NORMAL = False          # True: Tie Breakers uses the original 1376x768 renderer again

WHITE, GREEN, RED, CYAN = (255, 255, 255), (46, 230, 90), (255, 64, 64), (120, 245, 255)
MUTED = (140, 170, 180)
TIE = (255, 206, 90)
_FONTS = (HERE / "Agrandir-TextBold.otf", Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))
_font_cache = {}


@dataclass(frozen=True)
class Design:
    key: str
    background: Path
    row_lines: tuple            # 11 horizontal rules (top of row 1 ... bottom of row 10)
    pos_x: int                  # centre of the POS column
    pos_box: tuple              # (left, right) of the empty POS cell interior
    team_left: int              # text start when the team has a logo
    team_right: int
    logo_x: int
    stat_x: tuple               # centres of P, W, L, PTS
    metric: str | None          # "rpwr" / "nrr" / None
    metric_x: int
    form: tuple                 # (left, right) span of the five FORM slots
    label_xy: tuple

    @property
    def row_centres(self):
        return tuple(round((a + b) / 2) for a, b in zip(self.row_lines, self.row_lines[1:]))


NORMAL = Design(
    "tiebreak", HERE / "points_table_normal_bg.png",
    (334.5, 382.5, 432, 481, 530, 580.5, 628, 678, 727, 775.5, 826),
    pos_x=177, pos_box=(120, 236), team_left=316, team_right=672, logo_x=282,
    stat_x=(751, 873, 997, 1163), metric=None, metric_x=0, form=(1280, 1546), label_xy=(836, 886))
RPWR = Design(
    "rpwr", HERE / "points_table_rpwr_bg.png",
    (334.5, 383, 433, 482, 531.5, 581, 630, 679.5, 728, 777, 827),
    pos_x=176, pos_box=(120, 236), team_left=300, team_right=654, logo_x=268,
    stat_x=(724, 837, 949, 1077), metric="rpwr", metric_x=1235, form=(1333, 1548), label_xy=(836, 886))
NRR = Design(
    "nrr", HERE / "points_table_nrr_bg.png",
    (334.5, 383, 432.5, 482, 531.5, 581, 629.5, 679.5, 727.5, 776.5, 827),
    pos_x=176, pos_box=(120, 236), team_left=300, team_right=654, logo_x=268,
    stat_x=(724, 837, 949, 1077), metric="nrr", metric_x=1235, form=(1333, 1548), label_xy=(836, 886))
DESIGNS = {"tiebreak": NORMAL, "rpwr": RPWR, "nrr": NRR}


def design_for(method):
    return DESIGNS[ranking.normalize(method)]


def font(size):
    if size not in _font_cache:
        for path in _FONTS:
            try:
                _font_cache[size] = ImageFont.truetype(str(path), size)
                break
            except OSError:
                continue
        else:
            _font_cache[size] = ImageFont.load_default()
    return _font_cache[size]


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


MAX_LOGO_PIXELS = 16_000_000
MAX_SAVED_LOGO_BYTES = 64 * 1024 * 1024


def logo_thumb(data, size):
    """Decode a bounded, aspect-preserving logo (EXIF orientation and alpha retained)."""
    try:
        if not data or len(data) > MAX_SAVED_LOGO_BYTES:
            return None
        with Image.open(io.BytesIO(data)) as src:
            if src.width * src.height > MAX_LOGO_PIXELS:
                return None
            src.draft("RGB", (size, size))
            ImageOps.exif_transpose(src, in_place=True)
            img = src
            # Resize before converting to RGBA to limit peak memory on large logos.
            scale = min(size / img.width, size / img.height)
            dims = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
            if img.mode in ("RGB", "RGBA", "L", "LA"):
                return img.resize(dims, Image.Resampling.LANCZOS, reducing_gap=2.0).convert("RGBA")
            return img.convert("RGBA").resize(dims, Image.Resampling.LANCZOS, reducing_gap=2.0)
    except (OSError, ValueError, TypeError, Image.DecompressionBombError):
        return None


def logo_thumbnail_bytes(data, size=68):
    img = logo_thumb(data, size)
    if img is None:
        return None
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _circle_logo(data, size):
    img = logo_thumb(data, size)
    if img is None:
        return None
    # Keep the existing round style for square marks, but don't crop rectangular
    # banners or stretch them into a square. Respect transparent source pixels.
    if img.width == img.height:
        mask = Image.new("L", (size * 4, size * 4), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
        img.putalpha(ImageChops.multiply(img.getchannel("A"), mask.resize((size, size), Image.LANCZOS)))
    canvas = Image.new("RGBA", (size, size))
    canvas.paste(img, ((size-img.width)//2, (size-img.height)//2))
    return canvas


@lru_cache(maxsize=8)
def _clean_bytes(key):
    """PNG of the design with the preprinted POS digits removed from all ten rows.

    Each row's POS cell is rebuilt by blending, left to right, the cell's own
    untouched pixels just left and right of the digits, so the glow near the
    rules and any gradient continue smoothly (no visible patch).
    """
    design = DESIGNS[key]
    image = Image.open(design.background).convert("RGB")
    left_x, right_x = design.pos_box[0] + 14, design.pos_box[1] - 14      # samples outside the digits
    width = right_x - left_x
    ramp = Image.linear_gradient("L").rotate(90).resize((width, 1))
    for top, bottom in zip(design.row_lines, design.row_lines[1:]):
        y0, y1 = int(top) + 4, int(bottom) - 3
        height = y1 - y0
        # The exact pixel columns beside the area (not an average), so the blend is continuous at both edges.
        left = image.crop((left_x - 1, y0, left_x, y1)).resize((width, height))
        right = image.crop((right_x, y0, right_x + 1, y1)).resize((width, height))
        image.paste(Image.composite(right, left, ramp.resize((width, height))), (left_x, y0))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def clean_template(design):
    return Image.open(io.BytesIO(_clean_bytes(design.key))).convert("RGB")


def on_shared_background(art_image):
    """Keep the artwork's lines and lettering; swap its own dark page for the shared one."""
    from cogs.rendering.premium_image import backdrop
    red, green, blue = art_image.split()
    peak = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = peak.point(lambda v: max(0, min(255, (v - 34) * 4)))
    return Image.composite(art_image, backdrop(art_image.size, CYAN).copy(), mask)


@lru_cache(maxsize=2)
def _page_template(key, cleaned):
    design = DESIGNS[key]
    source = clean_template(design) if cleaned else Image.open(design.background).convert("RGB")
    return on_shared_background(source)


def render(design, group_name, rows, *, rank_offset=0):
    """One page. ``rows``: team_name, matches_won, matches_lost, points, history,
    optional ``logo`` bytes and, for RPWR/NRR designs, the metric value under its key."""
    if len(rows) > ROWS_PER_PAGE:
        raise ValueError(f"This design holds {ROWS_PER_PAGE} teams per page.")
    # Page 1 keeps the printed digits; later pages draw their own on a cleaned background.
    image = _page_template(design.key, bool(rank_offset)).copy()
    draw = ImageDraw.Draw(image)
    centres = design.row_centres
    for index, row in enumerate(rows):
        y = centres[index]
        if rank_offset:
            draw.text((design.pos_x, y), str(rank_offset + index + 1), font=font(40), fill=CYAN, anchor="mm")
        name = str(row["team_name"]).upper()
        left = design.team_left
        logo = _circle_logo(row["logo"], 34) if row.get("logo") else None
        if logo is not None:
            image.paste(logo, (design.logo_x - 17, y - 17), logo)
        else:
            left -= 34
        team_font, name = fit(draw, name, design.team_right - left, 30, 19)
        draw.text((left, y), name, font=team_font, fill=WHITE, anchor="lm")
        wins, losses = int(row["matches_won"]), int(row["matches_lost"])
        for x, text, colour in zip(design.stat_x, (wins + losses + int(row.get("matches_tied", 0)) + int(row.get("no_results", 0)), wins, losses, int(row["points"])),
                                   (WHITE, GREEN, RED, WHITE)):
            draw.text((x, y), str(text), font=font(30), fill=colour, anchor="mm")
        if design.metric:
            value = row.get(design.metric)
            text = ranking.display_metric(design.metric, value)
            if value is None:
                colour = MUTED
            elif design.metric == ranking.NRR:
                colour = GREEN if value > 0 else RED if value < 0 else WHITE
            else:
                colour = WHITE
            draw.text((design.metric_x, y), text, font=fit(draw, text, 150, 30)[0], fill=colour, anchor="mm")
        slot = (design.form[1] - design.form[0]) / 5
        for i, result in enumerate(list(row.get("history", []))[-5:]):
            draw.text((round(design.form[0] + slot * (i + .5)), y), result, font=font(30),
                      fill={"W": GREEN, "L": RED, "T": TIE}.get(result, MUTED), anchor="mm")
    label = str(group_name).strip()
    label = label.upper() if label.casefold().startswith("group") else f"GROUP {label.upper()}"
    draw.text(design.label_xy, label, font=font(34), fill=CYAN, anchor="mm")
    out = io.BytesIO()
    image.save(out, format="PNG", compress_level=3)
    out.seek(0)
    return out


def paginate(rows):
    """[(page_index, rows)] with up to 10 teams per page."""
    return [(i // ROWS_PER_PAGE, rows[i:i + ROWS_PER_PAGE]) for i in range(0, max(len(rows), 1), ROWS_PER_PAGE)]
