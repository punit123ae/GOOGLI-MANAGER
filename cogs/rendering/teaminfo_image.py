"""Premium image pages for the team profile (+testteaminfo).

Pure Pillow, no Discord objects: the command gathers the data, this module draws it.

Image pages cover the overview, team rankings, squad cards and tournament history.

The whole colour theme is taken from the team's logo.
"""
import colorsys
import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps
from cogs.shared.paths import ASSETS_DIR, PROJECT_ROOT

W, H = 1600, 900
ROWS_PER_SQUAD_PAGE = 10      # roster/test pages
CARDS_PER_SQUAD_PAGE = 4
STAGES_PER_HISTORY_PAGE = 3
DEFAULT_ACCENT = (70, 140, 255)
CORAL, VIOLET, MINT, GOLD = (255, 128, 94), (156, 128, 255), (62, 224, 172), (255, 206, 90)
WHITE, MUTED, DIM = (244, 248, 255), (150, 168, 196), (104, 124, 156)
WIN, LOSS = (62, 224, 140), (255, 96, 120)

_HERE = ASSETS_DIR
_HEAD_FONTS = [_HERE / "Agrandir-TextBold.otf", _HERE / "fonts" / "Agrandir-TextBold.otf"]
_BOLD_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf", "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
_REG_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf", "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
_font_cache = {}


def font(size, kind="bold"):
    """kind: 'head' (the bot's Agrandir), 'bold' or 'reg'. Always returns a real scalable font."""
    key = (int(size), kind)
    if key in _font_cache:
        return _font_cache[key]
    candidates = (list(_HEAD_FONTS) if kind == "head" else []) + (_REG_FONTS if kind == "reg" else _BOLD_FONTS)
    found = None
    for path in candidates:
        try:
            found = ImageFont.truetype(str(path), int(size))
            break
        except OSError:
            continue
    if found is None:
        try:
            found = ImageFont.load_default(int(size))
        except TypeError:
            found = ImageFont.load_default()
    _font_cache[key] = found
    return found


# --------------------------------------------------------------------------- colour helpers

def _mix(a, b, t):
    return tuple(int(round(a[i]*(1-t) + b[i]*t)) for i in range(3))


def _lighten(color, t):
    return _mix(color, (255, 255, 255), t)


def _darken(color, t):
    return _mix(color, (0, 0, 0), t)


def accent_from_logo(logo):
    """Dominant vivid colour of a logo (PIL image or None), tuned to read well on a dark page."""
    if logo is None:
        return DEFAULT_ACCENT
    try:
        small = logo.convert("RGBA").resize((48, 48), Image.Resampling.BILINEAR)
    except Exception:
        return DEFAULT_ACCENT
    bins = {}
    for r, g, b, a in small.getdata():
        if a < 140:
            continue
        h, s, v = colorsys.rgb_to_hsv(r/255, g/255, b/255)
        if s < 0.38 or v < 0.30:
            continue
        slot = int(h*24) % 24
        total = bins.setdefault(slot, [0.0, 0.0, 0.0, 0.0])
        weight = s * v
        total[0] += r*weight
        total[1] += g*weight
        total[2] += b*weight
        total[3] += weight
    if not bins:
        return DEFAULT_ACCENT
    best = max(bins.values(), key=lambda item: item[3])
    color = tuple(int(best[i]/best[3]) for i in range(3))
    h, s, v = colorsys.rgb_to_hsv(*(c/255 for c in color))
    s = max(s, 0.62)
    v = min(1.0, max(v, 0.88))                       # bright enough for a dark background
    return tuple(int(c*255) for c in colorsys.hsv_to_rgb(h, s, v))


# --------------------------------------------------------------------------- drawing helpers

def _text(d, xy, value, size, fill=WHITE, anchor="la", kind="bold"):
    d.text(xy, str(value), font=font(size, kind), fill=fill, anchor=anchor)


def _fit(d, value, max_width, start, minimum, kind="bold"):
    """Largest font size (<= start) that keeps `value` within max_width."""
    size = start
    while size > minimum and d.textlength(str(value), font=font(size, kind)) > max_width:
        size -= 2
    return size


def _clip(d, value, max_width, size, kind="bold"):
    """Shorten text with an ellipsis so it fits max_width."""
    value = str(value)
    f = font(size, kind)
    if d.textlength(value, font=f) <= max_width:
        return value
    while value and d.textlength(value + "…", font=f) > max_width:
        value = value[:-1]
    return value.rstrip() + "…"


def _pill(d, x, y, label, size, fill=None, fg=WHITE, outline=None, pad=16, h=None, kind="bold"):
    f = font(size, kind)
    width = int(d.textlength(label, font=f)) + pad*2
    height = h or size + 18
    d.rounded_rectangle((x, y, x+width, y+height), radius=height//2, fill=fill, outline=outline, width=2 if outline else 0)
    d.text((x+width/2, y+height/2), label, font=f, fill=fg, anchor="mm")
    return width


def _open(data):
    if not data:
        return None
    try:
        return Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:
        return None


def _round_image(source, size, ring=None, ring_w=5, initial="?", fill=(20, 30, 52), contain=False):
    """Circular avatar/logo with an anti-aliased ring. `source` is a PIL image or None.

    ``contain`` keeps a whole (square, portrait or landscape) logo visible, padded, instead of
    cropping it to fill the circle like an avatar."""
    ss = 3
    total = size + 2*ring_w if ring else size
    canvas = Image.new("RGBA", (total*ss, total*ss), (0, 0, 0, 0))
    cd = ImageDraw.Draw(canvas)
    if ring:
        cd.ellipse((0, 0, total*ss-1, total*ss-1), fill=ring + (255,))
    inner = size*ss
    off = (total*ss - inner)//2
    cd.ellipse((off, off, off+inner-1, off+inner-1), fill=fill + (255,))
    if source is not None:
        if contain:
            room = int(inner * 0.84)
            logo = ImageOps.contain(source, (room, room), method=Image.Resampling.LANCZOS)
            pic = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
            pic.paste(logo, ((inner - logo.width) // 2, (inner - logo.height) // 2))
        else:
            pic = ImageOps.fit(source, (inner, inner), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", (inner, inner), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, inner-1, inner-1), fill=255)
        canvas.paste(pic, (off, off), ImageChops.multiply(mask, pic.getchannel("A")))
    else:
        cd.text((total*ss/2, total*ss/2), str(initial)[:1].upper(), font=font(int(size*0.46*ss), "head"),
                fill=WHITE, anchor="mm")
    return canvas.resize((total, total), Image.Resampling.LANCZOS)


def _paste(image, layer, xy):
    """Alpha-paste an RGBA layer onto the RGB page at xy (xy = top-left)."""
    image.paste(layer, (int(xy[0]), int(xy[1])), layer)


def _donut(size, pct, color, track, width):
    ss = 3
    layer = Image.new("RGBA", (size*ss, size*ss), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    box = (width*ss//2, width*ss//2, size*ss - width*ss//2, size*ss - width*ss//2)
    ld.arc(box, start=0, end=360, fill=track + (255,), width=width*ss)
    if pct > 0:
        ld.arc(box, start=-90, end=-90 + 360*min(1.0, pct), fill=color + (255,), width=width*ss)
    return layer.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=3)      # each cached page background is ~4 MB
def _background(accent):
    """Dark page tinted with the team colour: gradient, glows, light beams, grid, vignette."""
    accent2 = _lighten(accent, 0.35)
    base = Image.composite(
        Image.new("RGB", (W, H), _mix((10, 20, 44), accent, 0.10)),
        Image.new("RGB", (W, H), (4, 8, 18)),
        Image.linear_gradient("L").resize((W, H)),
    ).convert("RGBA")

    def glow(cx, cy, rx, ry, color, alpha, blur):
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(layer).ellipse((cx-rx, cy-ry, cx+rx, cy+ry), fill=color + (alpha,))
        return layer.filter(ImageFilter.GaussianBlur(blur))
    base = Image.alpha_composite(base, glow(1380, 40, 600, 320, accent, 135, 130))
    base = Image.alpha_composite(base, glow(80, 880, 480, 280, accent2, 70, 120))
    base = Image.alpha_composite(base, glow(800, 460, 640, 220, (40, 90, 200), 26, 110))

    beams = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(beams)
    bd.polygon([(0, 0), (190, 0), (50, H), (0, H)], fill=accent + (40,))
    bd.polygon([(235, 0), (262, 0), (126, H), (98, H)], fill=accent2 + (26,))
    bd.polygon([(1380, 0), (1600, 0), (1600, 100), (1490, H), (1410, H)], fill=accent + (20,))
    base = Image.alpha_composite(base, beams.filter(ImageFilter.GaussianBlur(8)))

    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for gx in range(0, W, 60):
        gd.line((gx, 0, gx, H), fill=(255, 255, 255, 6))
    for gy in range(0, H, 60):
        gd.line((0, gy, W, gy), fill=(255, 255, 255, 6))
    base = Image.alpha_composite(base, grid)

    vignette = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vignette.putalpha(Image.radial_gradient("L").resize((W, H)).point(lambda v: int(max(0, v-110)*1.1)))
    return Image.alpha_composite(base, vignette).convert("RGB")


class _Page:
    """One 1600x900 page: queue the glass cards first, then draw content on top."""

    def __init__(self, theme):
        self.theme = theme
        self.image = _background(theme.get("bg", theme["accent"])).copy()
        self.cards = []
        self._marked = False

    def card(self, box, radius=22, tint=None):
        self.cards.append((box, radius, tint))

    def seal(self):
        accent = self.theme["accent"]
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        edge = _mix((44, 66, 104), accent, 0.30)
        for box, radius, tint in self.cards:
            fill = (9, 16, 32, 216) if tint is None else _mix((9, 16, 32), tint, 0.18) + (222,)
            ld.rounded_rectangle(box, radius=radius, fill=fill, outline=edge, width=1)
        self.image = Image.alpha_composite(self.image.convert("RGBA"), layer).convert("RGB")
        if not self._marked:   # watermark sits above the glass but below all content
            self._marked = True
            self._watermark()
        self.d = ImageDraw.Draw(self.image)
        self.cards = []
        return self.d


    def _watermark(self):
        """Team logo exactly centred, background removed, softly translucent."""
        logo = self.theme.get("logo")
        if logo is None:
            return
        src = self.theme.get("_mark")
        if src is None:   # built once per team, reused by every page
            size = 560
            src = ImageOps.contain(_clean_mark(logo), (size, size), method=Image.Resampling.LANCZOS)
            src.putalpha(src.getchannel("A").point(lambda v: int(v*0.13)))
            self.theme["_mark"] = src
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        layer.paste(src, ((W-src.width)//2, (H-src.height)//2))
        self.image = Image.alpha_composite(self.image.convert("RGBA"), layer).convert("RGB")


def _clean_mark(logo):
    """Keep the logo exactly as uploaded, but melt its edges into the page.

    A logo saved on a solid square would otherwise show a hard-edged box. A heavily
    blurred mask fades every side smoothly into the background instead.
    """
    img = ImageOps.contain(logo.convert("RGBA"), (640, 640), method=Image.Resampling.LANCZOS)
    width, height = img.size
    side = min(width, height)
    inset = int(side * 0.2)
    fade = Image.new("L", img.size, 0)
    # a soft round spot: fully transparent long before the logo's own edges, so no box shows
    ImageDraw.Draw(fade).ellipse((inset, inset, width-inset, height-inset), fill=255)
    fade = fade.filter(ImageFilter.GaussianBlur(side * 0.1))
    fade = fade.point(lambda v: min(255, int(v * 1.25)) if v < 204 else 255)
    ImageDraw.Draw(fade).rectangle((0, 0, width-1, height-1), outline=0, width=max(2, int(side * 0.03)))
    img.putalpha(ImageChops.multiply(img.getchannel("A"), fade))
    return img


def _luma(color):
    return 0.2126*color[0] + 0.7152*color[1] + 0.0722*color[2]


def _visible_accent(color):
    """Text/badge colour that stays readable on the dark canvas.

    Dark colours are lifted (black/grey become a clean silver) while the
    background keeps the real team colour.
    """
    color = tuple(max(0, min(255, int(channel))) for channel in color)
    h, saturation, value = colorsys.rgb_to_hsv(*(channel / 255 for channel in color))
    if _luma(color) < 150:
        if saturation < 0.18:
            grey = int(min(235, 205 + _luma(color) * 0.2))
            return (grey, grey + 3, min(255, grey + 12))
        saturation = min(max(saturation, 0.55), 0.85)
        value = max(value, 0.95)
        lifted = tuple(int(round(channel * 255)) for channel in colorsys.hsv_to_rgb(h, saturation, value))
        if _luma(lifted) < 150:
            lifted = _mix(lifted, (255, 255, 255), 0.35)
        return lifted
    return color


def _backdrop_color(color):
    """Real role colour for the background, tamed only if it would glare (white/pastel)."""
    color = tuple(max(0, min(255, int(channel))) for channel in color)
    if _luma(color) > 170:
        return _mix(color, (0, 0, 0), 0.45)
    return color


def _theme(data):
    logo_bytes = data.get("logo")
    print(
        f"[teaminfo][logo:6] Renderer received bytes={len(logo_bytes) if logo_bytes else 0}",
        flush=True,
    )
    logo = _open(logo_bytes)
    if logo is not None and max(logo.size) > 640:   # nothing on the page is larger than this
        logo = ImageOps.contain(logo, (640, 640), method=Image.Resampling.LANCZOS)
    if logo is None:
        print("[teaminfo][logo:ERROR] Renderer could not open logo bytes; using fallback badge", flush=True)
    else:
        print(f"[teaminfo][logo:7] Renderer opened logo size={logo.size} mode={logo.mode}", flush=True)
    # Prefer the actual Discord team-role colour; use the logo only when no
    # usable team role colour is configured for this team. Brighten dark colours
    # so text, numbers and decorative accents remain readable on the dark canvas.
    role_color = data.get("team_color")
    raw_accent = tuple(int(channel) for channel in role_color) if role_color else accent_from_logo(logo)
    accent = _visible_accent(raw_accent)
    return {"accent": accent, "accent2": _lighten(accent, 0.35), "bg": _backdrop_color(raw_accent), "logo": logo}


def _tag(name):
    words = [w for w in str(name).replace("-", " ").split() if w]
    if len(words) >= 2:
        return "".join(w[0] for w in words[:4]).upper()
    return str(name)[:4].upper()


def _num(value, decimals=0):
    if value is None:
        return "—"
    if decimals:
        return f"{value:.{decimals}f}"
    return f"{int(round(value))}"


def _chrome(page, data, number, total, title):
    """Header (logo, team name, page chip) and footer shared by pages 2+."""
    theme, accent = page.theme, page.theme["accent"]
    page.card((50, 22, 1550, 106), 24)
    d = page.seal()
    badge = _round_image(theme["logo"], 58, ring=accent, ring_w=3, initial=data["name"][:1], contain=True)
    _paste(page.image, badge, (72, 34))
    _text(d, (150, 29), f"TEAM PROFILE  •  {title}", 15, accent, kind="bold")
    _hs = _fit(d, data["name"].upper(), 960, 36, 22, "head")
    _text(d, (150, 53), _clip(d, data["name"].upper(), 960, _hs, "head"), _hs, WHITE, kind="head")
    label = f"PAGE {number} / {total}"
    chip_w = int(d.textlength(label, font=font(20))) + 32
    _pill(d, 1550 - 24 - chip_w, 40, label, 20, fill=accent, fg=(12, 18, 32))
    return d


def _footer(page, data, number, total):
    d = page.d
    _text(d, (60, 872), f"{data.get('guild', '').upper()}  •  TEAM PROFILE", 13, DIM)
    _text(d, (1540, 872), f"{_tag(data['name'])}  •  {number}/{total}", 13, DIM, "ra")


# --------------------------------------------------------------------------- page 1: roster

def _page_roster(data, theme, avatars, total_pages):
    page = _Page(theme)
    accent = theme["accent"]
    page.card((50, 126, 1550, 852), 26)
    d = _chrome(page, data, 1, total_pages, "ROSTER")
    # Leadership cards mirror the roster-first layout of the normal +teaminfo embed.
    leadership = [
        ((76, 148, 790, 252), data.get("captain"), "CAPTAIN"),
        ((810, 148, 1524, 252), data.get("vice"), "VICE-CAPTAIN"),
    ]
    for box, who, label in leadership:
        x1, y1, x2, y2 = box
        d.rounded_rectangle(box, radius=18, fill=(18, 29, 54), outline=(40, 58, 92), width=2)
        d.rounded_rectangle((x1, y1+14, x1+8, y2-14), radius=4, fill=accent)
        _text(d, (x1+24, y1+18), label, 13, accent)
        if who:
            badge = _round_image(avatars.get(("p", who["uid"])), 58, ring=accent, ring_w=3, initial=who["name"][:1])
            _paste(page.image, badge, (x1+24, y1+39))
            _text(d, (x1+98, y1+70), _clip(d, who["name"], x2-x1-125, 25, "head"), 25, WHITE, "lm", "head")
        else:
            _text(d, (x1+24, y1+72), "NOT ASSIGNED", 20, DIM, "lm")
    players = list(data.get("players", []))
    _text(d, (82, 278), f"PLAYERS  •  {len(players)}", 17, accent, kind="bold")
    left_x, right_x = 82, 824
    row_h = 40
    start_y = 310
    for index, who in enumerate(players):
        column = 0 if index < 13 else 1
        row = index if column == 0 else index - 13
        x = left_x if column == 0 else right_x
        y = start_y + row * row_h
        d.rounded_rectangle((x, y, x+694, y+34), radius=10,
                            fill=(18, 29, 54) if row % 2 == 0 else (14, 24, 46))
        _text(d, (x+14, y+17), f"{index+1:02d}", 14, accent, "lm")
        badge = _round_image(avatars.get(("p", who["uid"])), 28, ring=None, initial=who["name"][:1])
        _paste(page.image, badge, (x+52, y+3))
        role = "  •  CAPTAIN" if who.get("role") == "C" else ("  •  VICE-CAPTAIN" if who.get("role") == "VC" else "")
        _text(d, (x+92, y+17), _clip(d, who["name"] + role, 560, 17), 17,
              accent if role else WHITE, "lm")
    if not players:
        _text(d, (800, 520), "NO PLAYERS IN THIS TEAM YET", 26, DIM, "mm")
    _footer(page, data, 1, total_pages)
    return page.image


# --------------------------------------------------------------------------- overview

METRIC_LABELS = {"rpwr": "RPWR", "nrr": "NRR"}
STEEL = (178, 192, 214)


def _record(standing):
    """(played, won, lost, tied, no_results, win_rate) - the same played count as the +points table."""
    if not standing:
        return 0, 0, 0, 0, 0, 0.0
    won, lost = standing["won"], standing["lost"]
    tied, nr = standing.get("tied", 0), standing.get("no_results", 0)
    played = won + lost + tied + nr
    counted = played - nr
    return played, won, lost, tied, nr, (won / counted if counted else 0.0)


def _form_dots(d, x, y, results, size=34, gap=10):
    colors = {"W": WIN, "L": LOSS, "T": GOLD, "NR": MUTED}
    for i, result in enumerate(results[-5:]):
        cx0 = x + i * (size + gap)
        d.ellipse((cx0, y, cx0 + size, y + size), fill=colors.get(result, MUTED))
        _text(d, (cx0 + size / 2, y + size / 2 + 1), result, 15 if len(result) == 1 else 12, (10, 16, 28), "mm")


def _profile_surfaces(page, surfaces):
    """Surfaces for the approved overview."""
    team = page.theme["bg"]
    ambient = _mix((5, 8, 14), team, 0.06)
    page.image = Image.blend(page.image, Image.new("RGB", (W, H), ambient), 0.40)
    shadow = Image.new("L", (W, H))
    sd = ImageDraw.Draw(shadow)
    for (x1, y1, x2, y2), _ in surfaces:
        sd.rounded_rectangle((x1, y1 + 8, x2, y2 + 11), radius=25, fill=186)
    page.image.paste((0, 0, 0), (0, 0, W, H), shadow.filter(ImageFilter.GaussianBlur(11)))
    for (x1, y1, x2, y2), category in surfaces:
        tint = team if category is None else _mix(team, _backdrop_color(category), 0.78)
        size = (x2 - x1 + 1, y2 - y1 + 1)
        bounds = (0, 0, size[0] - 1, size[1] - 1)
        gradient = Image.linear_gradient("L")
        panel = Image.composite(
            Image.new("RGB", size, _mix((8, 11, 19), tint, 0.09)),
            Image.new("RGB", size, _mix((16, 20, 29), tint, 0.27)),
            gradient.resize(size),
        )
        panel = Image.composite(
            Image.new("RGB", size, _mix((8, 12, 21), tint, 0.12)), panel,
            gradient.rotate(90).resize(size).point(lambda value: value // 4),
        )
        mask = Image.new("L", size)
        ImageDraw.Draw(mask).rounded_rectangle(bounds, radius=24, fill=255)
        rim = ImageDraw.Draw(panel)
        rim.rounded_rectangle(bounds, radius=24, outline=(7, 12, 22), width=1)
        rim.rounded_rectangle((1, 1, bounds[2] - 1, bounds[3] - 1), radius=23,
                              outline=_mix((32, 39, 54), tint, 0.32))
        rim.line((25, 2, bounds[2] - 25, 2), fill=_mix((49, 55, 69), tint, 0.37))
        page.image.paste(panel, (x1, y1), mask)
    page.d = ImageDraw.Draw(page.image)


def _refined_surfaces(page, surfaces):
    """A quiet graphite finish with colour near the surface edges."""
    team = page.theme["bg"]
    page.image = Image.blend(page.image, Image.new("RGB", (W, H), (6, 9, 16)), 0.59)
    shadow = Image.new("L", (W, H))
    sd = ImageDraw.Draw(shadow)
    for (x1, y1, x2, y2), _ in surfaces:
        sd.rounded_rectangle((x1, y1 + 6, x2, y2 + 8), radius=19, fill=144)
    page.image.paste((0, 0, 0), (0, 0, W, H), shadow.filter(ImageFilter.GaussianBlur(14)))

    gradient = Image.linear_gradient("L")
    across = gradient.rotate(90)
    for (x1, y1, x2, y2), category in surfaces:
        tint = team if category is None else _mix(team, category, 0.67)
        size = (x2 - x1 + 1, y2 - y1 + 1)
        w, h = size
        top = Image.composite(
            Image.new("RGB", size, _mix((21, 27, 39), tint, 0.065)),
            Image.new("RGB", size, _mix((22, 29, 42), tint, 0.15)), across.resize(size),
        )
        panel = Image.composite(Image.new("RGB", size, _mix((10, 15, 24), tint, 0.04)), top,
                                gradient.resize(size))
        mask = Image.new("L", size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=19, fill=255)
        d = ImageDraw.Draw(panel)
        edge = _mix((41, 49, 64), tint, 0.20)
        tip = _mix((63, 72, 88), tint, 0.22)
        d.rounded_rectangle((0, 0, w - 1, h - 1), radius=19, outline=edge)
        length = w - 38
        cap = Image.composite(Image.new("RGB", (length, 1), edge), Image.new("RGB", (length, 1), tip),
                              across.resize((length, 1)))
        panel.paste(cap, (19, 0))
        page.image.paste(panel, (x1, y1), mask)
    page.d = ImageDraw.Draw(page.image)


def _profile_badge(page, xy, source, size, color, initial, *, contain=False):
    x, y = xy
    rim = _mix((22, 29, 43), color, 0.52)
    fill = _mix((11, 16, 25), color, 0.13)
    badge = _round_image(source, size, ring=rim, ring_w=3, initial=initial, fill=fill, contain=contain)
    diameter = badge.width
    page.d.ellipse((x - 3, y, x + diameter + 3, y + diameter + 6), fill=(7, 12, 22))
    page.d.ellipse((x - 3, y - 3, x + diameter + 2, y + diameter + 2),
                   outline=_mix((38, 49, 68), color, 0.23))
    _paste(page.image, badge, (x, y))
    page.d.arc((x + 1, y + 1, x + diameter - 2, y + diameter - 2), 208, 315,
               fill=_mix(rim, WHITE, 0.40), width=1)


def _profile_text(d, xy, value, width, size, minimum, color=WHITE, anchor="lt", kind="head"):
    value = " ".join(str(value).split())
    size = _fit(d, value, width, size, minimum, kind)
    _text(d, xy, _clip(d, value, width, size, kind), size, color, anchor, kind)


def _profile_rule(theme):
    return _mix((40, 47, 62), theme["accent"], 0.19)


@lru_cache(maxsize=1)
def _profile_brand_logo():
    path = PROJECT_ROOT / "website" / "site" / "logo.png"
    try:
        with Image.open(path) as source:
            logo = source.convert("RGBA")
            return ImageOps.contain(logo.crop(logo.getbbox()), (40, 40), method=Image.Resampling.LANCZOS)
    except OSError:
        return None


def _profile_header(page, title, competition=None, *, title_color=MUTED, rules=None):
    d = page.d
    logo = _profile_brand_logo()
    if logo is not None:
        _paste(page.image, logo, (48, 8))
    # Separate lockup words keep the official mark distinct from the league's footer branding.
    _text(d, (100, 30), "GOOGLI", 20, WHITE, "lm", "head")
    wordmark_x = 100 + d.textlength("GOOGLI ", font=font(20, "head"))
    _text(d, (wordmark_x, 30), "MANAGER", 20, WHITE, "lm", "head")
    rule = rules[0] if rules else _profile_rule(page.theme)
    d.line((302, 20, 302, 40), fill=rule)
    _text(d, (320, 30), title, 15, title_color, "lm")
    if competition:
        _profile_text(d, (1552, 30), str(competition).upper(), 680, 17, 14, page.theme["accent2"], "rm", "bold")
    if rules and rules[0] != rules[1]:
        for x in range(48, 1553):
            d.point((x, 55), fill=_mix(*rules, (x - 48) / 1504))
    else:
        d.line((48, 55, 1552, 55), fill=rule)


def _profile_metrics(d, x, y, width, cells, size=28, label_size=14):
    """Align open statistic columns by their value and caption."""
    col = width / len(cells)
    for i, (label, value, color) in enumerate(cells):
        sx = x + i * col
        _profile_text(d, (sx, y), value, col - 9, size, 17, MUTED if value == "—" else color)
        _profile_text(d, (sx, y + size + 4), label, col - 9, label_size, 12, MUTED, kind="bold")


def _overview_player(page, box, who, label, color, avatar_img, fielding):
    x1, y1, x2, _ = box
    d = page.d
    tx = x1 + 172
    _text(d, (tx, y1 + 25), label, 15, color, "lt")
    if who is None:
        _text(d, (tx, y1 + 66), "Not assigned", 29, MUTED, "lt", "head")
        return

    _profile_badge(page, (x1 + 29, y1 + 44), avatar_img, 111, color, who["name"][:1])
    fx = x2 - 150
    _profile_text(d, (tx, y1 + 52), who["name"], fx - tx - 45, 37, 22)
    handle = "@" + str(who.get("handle") or who["name"]).lstrip("@")
    _profile_text(d, (tx, y1 + 98), handle, fx - tx - 45, 17, 15, MUTED, kind="reg")
    d.line((tx, y1 + 125, x2 - 26, y1 + 125), fill=_profile_rule(page.theme))

    stats = [("MATCHES", who["matches"] or "—"), ("RUNS", who["runs"] if who["batted"] else "—"),
             ("WICKETS", who["wickets"] if who["bowled"] else "—")]
    if fielding:
        stats.append(("CATCHES", who["catches"] if who["matches"] or who["catches"] else "—"))
    col = (x2 - tx - 24) / len(stats)
    for i, (name, value) in enumerate(stats):
        sx = tx + i * col
        _text(d, (sx, y1 + 140), name, 14, MUTED, "lt")
        _profile_text(d, (sx, y1 + 162), value, col - 16, 30, 17)

    d.line((fx - 18, y1 + 29, fx - 18, y1 + 106), fill=_profile_rule(page.theme))
    _text(d, (x2 - 26, y1 + 32), "FANTASY PTS", 14, MUTED, "rt")
    value = _overview_score(who["fantasy"]) if who["matches"] or who["fantasy"] else "—"
    _profile_text(d, (x2 - 26, y1 + 58), value, 126, 50, 23, GOLD, "rt")


def _overview_score(value):
    return f"{value:,.1f}".removesuffix(".0")


def _overview_leader(page, box, leader, avatars):
    x1, y1, x2, y2 = box
    d = page.d
    color = leader["color"]
    d.rounded_rectangle((x1 + 24, y1 + 25, x1 + 31, y1 + 40), radius=3, fill=color)
    _text(d, (x1 + 43, y1 + 26), leader["label"], 16, color, "lt")
    who = leader.get("player")
    if who is None:
        _text(d, ((x1 + x2) / 2, (y1 + y2) / 2 + 6), "No data yet", 23, MUTED, "mm", "head")
        return

    tx = x1 + 135
    width = x2 - tx - 22
    score_width = width
    rank = leader.get("rank")
    if rank is not None:
        _text(d, (x2 - 23, y1 + 27), f"COMP. #{rank}", 13, MUTED, "rt")
        rank_width = int(width * 0.43)
        rank_ink = _mix(page.image.getpixel((x2 - 43, y1 + 132)), color, 0.17)
        _profile_text(d, (x2 - 20, y1 + 98), f"{rank:02}", rank_width, 115, 28,
                      rank_ink, "rt")
        score_width -= rank_width + 8
    _profile_badge(page, (x1 + 27, y1 + 67), avatars.get(("p", who["uid"])), 83, color, who["name"][:1])
    _profile_text(d, (tx, y1 + 62), who["name"], width, 28, 18)
    _profile_text(d, (tx, y1 + 100), _overview_score(leader["value"]), score_width, 64, 26, color)
    _text(d, (tx, y1 + 158), leader["unit"], 15, MUTED, "lt")

    d.line((x1 + 24, y2 - 63, x2 - 24, y2 - 63), fill=_profile_rule(page.theme))
    stats = leader.get("stats", [])
    col = (x2 - x1 - 48) / max(1, len(stats))
    for i, (label, value) in enumerate(stats):
        x = x1 + 24 + i * col
        _text(d, (x, y2 - 47), label, 13, MUTED, "lt")
        _profile_text(d, (x, y2 - 28), value, col - 10, 19, 14)


def _page_overview(data, theme, avatars, number, total_pages):
    page = _Page(theme)
    accent, accent2 = theme["accent"], theme["accent2"]
    rule = _profile_rule(theme)
    standing = data.get("standing")
    method = data.get("ranking") or (standing or {}).get("method") or "tiebreak"
    fielding = data.get("fielding_enabled", True)
    leaders = data.get("leaders", [])
    cap_box, vice_box = (48, 345, 791, 549), (809, 345, 1552, 549)
    surfaces = [((48, 70, 1552, 326), None), (cap_box, None), (vice_box, None)]
    gap = 18
    width = (1504 - gap * (len(leaders) - 1)) / max(1, len(leaders))
    leader_boxes = [(round(48 + i * (width + gap)), 603, round(48 + i * (width + gap) + width), 852)
                    for i in range(len(leaders))]
    surfaces.extend((box, leader["color"]) for box, leader in zip(leader_boxes, leaders))
    _profile_surfaces(page, surfaces)
    _profile_header(page, "TEAM PROFILE")
    d = page.d

    # Team identity and competition context share the left side of the hero.
    _profile_badge(page, (87, 105), theme["logo"], 181, accent, data["name"][:1], contain=True)
    tx = 309
    context = [data.get("competition"), (standing or {}).get("stage"), (standing or {}).get("group")]
    context = "  •  ".join(str(c).upper() for c in dict.fromkeys(context) if c)
    _profile_text(d, (tx, 96), context or "TEAM PROFILE", 628, 17, 15, accent2, kind="bold")
    name = " ".join(data["name"].upper().split())
    words = name.split()
    if len(words) > 1 and d.textlength(name, font=font(48, "head")) > 631:
        midpoint = d.textlength(name, font=font(48, "head")) / 2
        split = min(range(1, len(words)),
                    key=lambda i: abs(d.textlength(" ".join(words[:i]), font=font(48, "head")) - midpoint))
        lines = [" ".join(words[:split]), " ".join(words[split:])]
        size = min(_fit(d, line, 631, 43, 26, "head") for line in lines)
        for i, line in enumerate(lines):
            _profile_text(d, (tx, 124 + 40 * i), line, 631, size, size)
    else:
        _profile_text(d, (tx, 131), name, 631, 72, 31)

    chips = [(f"SQUAD {data['roster_size']}/{data['roster_max']}", None, WHITE, rule)]
    if standing:
        chips.insert(0, (f"RANK #{standing['rank']} OF {standing['of']}",
                         _mix((20, 22, 33), accent, 0.22), WHITE, _mix(rule, accent, 0.35)))
        if method in METRIC_LABELS:
            value = standing.get("metric") or "N/A"
            chips.insert(1, (f"{METRIC_LABELS[method]}  {value}", None, WHITE, rule))
    else:
        chips.insert(0, ("NOT IN A GROUP YET", None, MUTED, rule))
    cx = tx
    for label, fill, fg, outline in chips:
        cx += _pill(d, cx, 212, label, 17, fill=fill, fg=fg, outline=outline, pad=13, h=34) + 10

    _text(d, (tx, 277), "RECENT FORM", 15, MUTED, "lt")
    history = (standing or {}).get("history", [])
    if history:
        _form_dots(d, tx + 127, 269, history, size=31, gap=8)
    else:
        _text(d, (tx + 130, 284), "No results yet", 17, MUTED, "lm", "reg")

    d.line((969, 94, 969, 301), fill=rule)
    played, won, lost, tied, nr, win_rate = _record(standing)
    ring = _donut(162, win_rate, accent, _mix((22, 28, 39), accent, 0.13), 11)
    _paste(page.image, ring, (1000, 110))
    _text(d, (1081, 182), f"{win_rate*100:.0f}%" if played - nr else "—", 43, WHITE, "mm", "head")
    _text(d, (1081, 214), "WIN RATE", 13, MUTED, "mm")
    points = standing["points"] if standing else 0
    grid = [("PLAYED", played, WHITE), ("WON", won, WIN), ("LOST", lost, LOSS), ("POINTS", points, accent2)]
    for i, (label, value, color) in enumerate(grid):
        gx = 1203 + (i % 2) * 163
        gy = 93 + (i // 2) * 87
        _text(d, (gx, gy), label, 15, MUTED, "lt")
        _profile_text(d, (gx, gy + 22), value if standing else "—", 146, 49, 23, color)
    if tied or nr:
        extra = "  •  ".join(x for x in (f"TIED {tied}" if tied else "", f"NO RESULT {nr}" if nr else "") if x)
        _profile_text(d, (1203, 277), extra, 322, 14, 12, MUTED, kind="bold")

    for box, key, label, color in [(cap_box, "captain", "CAPTAIN", accent),
                                   (vice_box, "vice", "VICE-CAPTAIN", accent2)]:
        who = data.get(key)
        avatar = avatars.get(("p", who["uid"])) if who else None
        _overview_player(page, box, who, label, color, avatar, fielding)

    _text(d, (49, 572), "TEAM LEADERS", 19, WHITE, "lt", "head")
    d.line((210, 579, 1550, 579), fill=rule)
    for box, leader in zip(leader_boxes, leaders):
        _overview_leader(page, box, leader, avatars)
    _footer(page, data, number, total_pages)
    return page.image


# --------------------------------------------------------------------------- team stats

def _team_page_heading(page, data, title, *, competition=True, detail=None):
    theme = page.theme
    _profile_header(page, title, data.get("competition") if competition else None)
    _profile_badge(page, (50, 78), theme["logo"], 43, theme["accent"], data["name"][:1], contain=True)
    _profile_text(page.d, (118, 83), data["name"].upper(), 1080, 42, 25)
    if detail:
        _text(page.d, (1550, 105), detail, 17, theme["accent2"], "rm")


def _team_stat_panel(page, box, section, avatars):
    d = page.d
    x1, y1, x2, y2 = box
    color = section["color"]
    left, right = x1 + 26, x2 - 26
    (label, value), *details = section["tiles"]
    _text(d, (left, y1 + 26), section["title"], 20, color, "lt", "head")
    _profile_text(d, (left - 1, y1 + 62), value, right - left, 77, 36, WHITE)
    _text(d, (left, y1 + 138), label, 16, color, "lt")
    _profile_metrics(d, left, y1 + 189, right - left, [(k, v, WHITE) for k, v in details], size=32)

    rule = _profile_rule(page.theme)
    d.line((left, y1 + 258, right, y1 + 258), fill=rule)
    _text(d, (left, y1 + 278), section["list_title"], 14, MUTED, "lt")
    top = section["top"][:5]
    if not top:
        _text(d, ((x1 + x2) / 2, y1 + 465), "No recorded player stats", 20, MUTED, "mm")
        return
    signed = any(item["value"] < 0 for item in top)
    peak = max(abs(item["value"]) for item in top) or 1
    track = _mix((27, 33, 45), color, 0.13)
    for i, item in enumerate(top):
        y = y1 + 318 + i * 73
        who = item["player"]
        _text(d, (left + 10, y + 22), f"{i + 1:02}", 17, color if i == 0 else MUTED, "mm", "head")
        _profile_badge(page, (left + 32, y + 1), avatars.get(("p", who["uid"])), 36, color, who["name"][:1])
        tx = left + 88
        value_room = min(115, max(36, d.textlength(str(item["label"]), font=font(25, "head")) + 8))
        _profile_text(d, (tx, y + 2), who["name"], right - tx - value_room - 11, 23, 16)
        _profile_text(d, (right, y + 1), item["label"], value_room, 25, 17, color if i == 0 else WHITE, "rt")
        bar_y = y + 38
        d.rounded_rectangle((tx, bar_y, right, bar_y + 3), radius=2, fill=track)
        zero = (tx + right) / 2 if signed else tx
        bar_end = zero + (right - zero) * item["value"] / peak
        if abs(bar_end - zero) >= 1:
            d.rounded_rectangle((min(zero, bar_end), bar_y, max(zero, bar_end), bar_y + 3),
                                radius=2, fill=_mix(color, track, 0.13 if i == 0 else 0.34))
        if signed:
            d.line((zero, bar_y - 2, zero, bar_y + 5), fill=MUTED)


def _page_stats(data, theme, avatars, number, total_pages):
    page = _Page(theme)
    sections = data["sections"]
    gap = 18
    width = (1504 - gap * (len(sections) - 1)) / max(1, len(sections))
    boxes = [(round(48 + i * (width + gap)), 144, round(48 + i * (width + gap) + width), 852)
             for i in range(len(sections))]
    _refined_surfaces(page, [(box, section["color"]) for box, section in zip(boxes, sections)])
    _team_page_heading(page, data, "TEAM STATS")
    for box, section in zip(boxes, sections):
        _team_stat_panel(page, box, section, avatars)
    _footer(page, data, number, total_pages)
    return page.image


# --------------------------------------------------------------------------- squad cards

def _dash(value, shown, text=None):
    return (text if text is not None else value) if shown else "—"


def _player_stat_rows(who, fielding):
    """Rows of (label, value, colour) cells for one squad card; fielding only when tracked."""
    played, batted, bowled = who["matches"] > 0, who["batted"], who["bowled"]
    rows = [
        [("MAT", _dash(who["matches"], played), WHITE), ("RUNS", _dash(who["runs"], batted), CORAL),
         ("AVG", _dash(0, batted, _num(who["bat_avg"], 1)), WHITE), ("SR", _dash(0, batted, _num(who["strike_rate"], 1)), WHITE)],
        [("WKT", _dash(who["wickets"], bowled), VIOLET), ("AVG", _dash(0, bowled and who["wickets"] > 0, _num(who.get("bowl_avg"), 1)), WHITE),
         ("ECON", _dash(0, bowled, _num(who["economy"], 1)), WHITE), ("BEST", _dash(who["best"], bowled), WHITE)],
    ]
    third = [("HS", _dash(who["hs"], batted), WHITE)]
    if fielding:
        seen = bool(who["catches"] or who["dropped"])
        third += [("CATCHES", _dash(who["catches"], seen or played), MINT),
                  ("DROPPED", _dash(who["dropped"], seen or played), WHITE)]
    rows.append(third)
    return rows


def _squad_card(page, box, who, rank, accent, avatar_img, fielding):
    x1, y1, x2, y2 = box
    d = page.d
    left, right = x1 + 25, x2 - 28
    batting, bowling, extras = _player_stat_rows(who, fielding)

    _text(d, (left + 25, y1 + 68), f"{rank:02}", 32, accent, "mm", "head")
    _text(d, (left + 25, y1 + 96), "SQUAD", 12, MUTED, "mm")
    _profile_badge(page, (left + 67, y1 + 39), avatar_img, 80, accent, who["name"][:1])
    tx = left + 174
    _profile_text(d, (tx, y1 + 43), who["name"], 239, 32, 19)
    match_label = f"{batting[0][1]} MATCHES"
    role = who.get("role")
    if role:
        label = "CAPTAIN" if role == "C" else "VICE-CAPTAIN"
        _text(d, (tx, y1 + 83), label, 15, accent, "lt")
        _text(d, (tx, y1 + 109), match_label, 14, MUTED, "lt")
    else:
        handle = "@" + str(who.get("handle") or who["name"]).lstrip("@")
        _profile_text(d, (tx, y1 + 83), handle, 238, 16, 13, MUTED, kind="reg")
        _text(d, (tx, y1 + 109), match_label, 14, MUTED, "lt")

    rule = _profile_rule(page.theme)
    d.line((x1 + 456, y1 + 35, x1 + 456, y2 - 35), fill=rule)
    metrics_x, metrics_end = x1 + 483, x2 - 174
    fielding_width = 146 if fielding else 0
    group_width = (metrics_end - metrics_x - fielding_width - 20) / 2
    groups = [("BATTING", CORAL, batting[1:] + extras[:1]), ("BOWLING", VIOLET, bowling)]
    for i, (label, color, line) in enumerate(groups):
        x = metrics_x + i * (group_width + 15)
        _text(d, (x, y1 + 38), label, 16, color, "lt", "head")
        _profile_metrics(d, x, y1 + 70, group_width, line, size=28 if fielding else 32)
    if fielding:
        x = metrics_end - fielding_width + 8
        _text(d, (x, y1 + 38), "FIELDING", 16, MINT, "lt", "head")
        _profile_metrics(d, x, y1 + 70, fielding_width - 8, extras[1:], size=30)

    fantasy = _overview_score(who["fantasy"]) if who["matches"] or who["fantasy"] else "—"
    _profile_text(d, (right, y1 + 59), fantasy, 129, 47, 23, MUTED if fantasy == "—" else GOLD, "rt")
    _text(d, (right, y1 + 109), "FANTASY PTS", 14, MUTED, "rt")


def _page_squad(data, theme, avatars, number, total_pages, players, first_rank):
    page = _Page(theme)
    accent = theme["accent"]
    fielding = data.get("fielding_enabled", True)
    boxes = [(48, 144 + i * 180, 1552, 310 + i * 180) for i in range(len(players))]
    surfaces = [(box, None) for box in boxes] if boxes else [((48, 144, 1552, 852), None)]
    _refined_surfaces(page, surfaces)
    _team_page_heading(page, data, "SQUAD", detail=f"{data['roster_size']} / {data['roster_max']} PLAYERS")
    for i, (box, who) in enumerate(zip(boxes, players)):
        _squad_card(page, box, who, first_rank + i, accent, avatars.get(("p", who["uid"])), fielding)
    if not players:
        _text(page.d, (800, 480), "No players in this squad yet", 28, MUTED, "mm")
    _footer(page, data, number, total_pages)
    return page.image


# --------------------------------------------------------------------------- tournament history

def _history_block(page, box, entry):
    x1, y1, x2, y2 = box
    d = page.d
    accent2 = page.theme["accent2"]
    lx, mx = x1 + 29, x1 + 787
    context = "  •  ".join(str(v).upper() for v in dict.fromkeys(
        (entry.get("season"), entry.get("competition_label"), entry.get("group"))) if v)
    _profile_text(d, (lx, y1 + 22), context, 713, 15, 13, accent2, kind="bold")
    _profile_text(d, (lx - 1, y1 + 49), entry.get("stage") or "Stage", 713, 39, 24)
    status = entry.get("status") or "Qualification unrecorded"
    shade = WIN if status in ("Qualified", "Stage winner") else LOSS if status == "Eliminated" else MUTED
    _profile_text(d, (lx, y1 + 96), status.upper(), 710, 15, 12, shade, kind="bold")

    rank = entry.get("rank")
    _profile_text(d, (lx, y1 + 134), f"#{rank}" if rank is not None else "—", 113, 49, 24,
                  accent2 if rank is not None else MUTED)
    _text(d, (lx + 2, y1 + 186), f"RANK OF {entry['of']}" if entry.get("of") else "RANK", 13, MUTED, "lt")
    cells = [
        ("POINTS", entry.get("points", "—"), WHITE),
        ("WON", entry["won"], WHITE), ("LOST", entry["lost"], WHITE),
    ]
    if entry.get("tied") or entry.get("no_results"):
        cells.append(("TIED / NR", f"{entry.get('tied', 0)} / {entry.get('no_results', 0)}", WHITE))
    method = entry.get("method")
    if method:
        label = METRIC_LABELS.get(method, "RANKING")
        if entry.get("legacy"):
            label = "TABLE NOW" if method == "tiebreak" else f"CURRENT {label}"
        cells.append((label, "TBS" if method == "tiebreak" else (entry.get("metric") or "N/A"), accent2))
    _profile_metrics(d, lx + 149, y1 + 146, mx - lx - 182, cells, size=31)

    d.line((mx - 16, y1 + 22, mx - 16, y2 - 22), fill=_profile_rule(page.theme))
    _text(d, (mx + 11, y1 + 25), "RECORDED MATCHES", 15, MUTED, "lt")
    matches = entry.get("matches") or []
    if not matches:
        _text(d, (mx + 11, y1 + 66), "No match results recorded", 19, MUTED, "lt", "reg")
    else:
        _text(d, (x2 - 27, y1 + 25), "FOR  /  AGAINST", 13, MUTED, "rt")
    colors = {"W": WIN, "L": LOSS, "T": GOLD, "NR": MUTED}
    for i, match in enumerate(reversed(matches[-5:])):
        cy = y1 + 62 + i * 31
        result = match["result"]
        color = colors.get(result, MUTED)
        d.ellipse((mx + 11, cy - 11, mx + 33, cy + 11), outline=_mix((33, 43, 60), color, 0.4))
        _text(d, (mx + 22, cy + 1), result, 12 if len(result) == 1 else 10, color, "mm")
        _profile_text(d, (mx + 50, cy), match["opp"], x2 - mx - 239, 20, 15, WHITE, "lm")
        own, theirs = match.get("own"), match.get("theirs")
        score = f"{own}   –   {theirs}" if own is not None and theirs is not None else "—"
        _profile_text(d, (x2 - 27, cy), score, 158, 20, 15, STEEL, "rm")


def _page_history(data, theme, avatars, number, total_pages, entries):
    page = _Page(theme)
    boxes = [(96, 144 + i * 242, 1552, 368 + i * 242) for i in range(len(entries))]
    surfaces = [(box, None) for box in boxes] if entries else [((48, 144, 1552, 852), None)]
    _refined_surfaces(page, surfaces)
    _team_page_heading(page, data, "TOURNAMENT HISTORY", competition=False)
    d, accent = page.d, theme["accent"]
    if boxes:
        x = 67
        rule = _profile_rule(theme)
        d.line((x, boxes[0][1] + 65, x, boxes[-1][1] + 65), fill=rule, width=2)
        for box, entry in zip(boxes, entries):
            cy = box[1] + 65
            d.line((x, cy, box[0], cy), fill=rule)
            d.ellipse((x - 7, cy - 7, x + 7, cy + 7), fill=(10, 15, 24), outline=accent)
            d.ellipse((x - 3, cy - 3, x + 3, cy + 3), fill=accent)
            _history_block(page, box, entry)
    else:
        _text(d, (800, 488), "No tournament stages recorded", 28, MUTED, "mm")
    _footer(page, data, number, total_pages)
    return page.image


# --------------------------------------------------------------------------- public entry points

def _squad_chunks(players):
    ranked = sorted(players, key=lambda p: (-p["fantasy"], p["name"].casefold()))
    return [ranked[i:i+CARDS_PER_SQUAD_PAGE] for i in range(0, len(ranked), CARDS_PER_SQUAD_PAGE)] or [[]]


def _history_chunks(data):
    entries = []
    for entry in data.get("history") or []:
        entry = dict(entry)
        entry.setdefault("competition_label", data.get("competition"))
        entries.append(entry)
    return [entries[i:i+STAGES_PER_HISTORY_PAGE] for i in range(0, len(entries), STAGES_PER_HISTORY_PAGE)] or [[]]


def _collect_avatars(data):
    players = list(data.get("players", []))
    avatars = {}
    for who in players:
        avatars[("p", who["uid"])] = _open(who.get("avatar_bytes"))
    for key in ("captain", "vice"):
        who = data.get(key)
        if who is not None:
            avatars.setdefault(("p", who["uid"]), _open(who.get("avatar_bytes")))
    for section in data.get("sections", []):
        for item in section["top"]:
            who = item["player"]
            avatars.setdefault(("p", who["uid"]), _open(who.get("avatar_bytes")))
    for leader in data.get("leaders", []):
        who = leader.get("player")
        if who is not None:
            avatars.setdefault(("p", who["uid"]), _open(who.get("avatar_bytes")))
    return avatars


def _png(image):
    out = io.BytesIO()
    image.save(out, format="PNG", compress_level=1)
    return out.getvalue()


def render_team_pages(data):
    """data -> roster first, then overview, team stats, squad cards and history pages."""
    theme = _theme(data)
    squads, histories = _squad_chunks(data.get("players", [])), _history_chunks(data)
    total_pages = 3 + len(squads) + len(histories)
    avatars = _collect_avatars(data)
    images = [_page_roster(data, theme, avatars, total_pages),
              _page_overview(data, theme, avatars, 2, total_pages),
              _page_stats(data, theme, avatars, 3, total_pages)]
    rank = 1
    for index, chunk in enumerate(squads):
        images.append(_page_squad(data, theme, avatars, 4 + index, total_pages, chunk, rank))
        rank += len(chunk)
    for index, chunk in enumerate(histories):
        images.append(_page_history(data, theme, avatars, 4 + len(squads) + index, total_pages, chunk))
    return [_png(image) for image in images]


class TeamPageRenderer:
    """Renders the image pages one at a time, only when somebody opens them.

    Page numbers follow the pager: 1 = overview, 2 = team stats, then the squad card pages,
    then the tournament-history pages (the roster embed before them is not an image).
    """

    def __init__(self, data):
        import threading
        self.data = data
        self.theme = _theme(data)
        self.chunks = _squad_chunks(data.get("players", []))
        self.history_chunks = _history_chunks(data)
        self.squad_pages = len(self.chunks)
        self.history_pages = len(self.history_chunks)
        self.page_count = 2 + self.squad_pages + self.history_pages
        self.total_pages = 1 + self.page_count
        self.first_squad = 3
        self.first_history = 3 + self.squad_pages
        self._avatars = None
        self._cache = {}
        self._lock = threading.Lock()

    def render(self, number):
        """PNG bytes of image page ``number`` (1-based)."""
        with self._lock:
            if number in self._cache:
                return self._cache[number]
            if self._avatars is None:
                self._avatars = _collect_avatars(self.data)
            avatars = self._avatars
            if number == 1:
                image = _page_overview(self.data, self.theme, avatars, 2, self.total_pages)
            elif number == 2:
                image = _page_stats(self.data, self.theme, avatars, 3, self.total_pages)
            elif number < self.first_history:
                index = number - self.first_squad
                rank = 1 + sum(len(c) for c in self.chunks[:index])
                image = _page_squad(self.data, self.theme, avatars, number + 1, self.total_pages,
                                    self.chunks[index], rank)
            else:
                image = _page_history(self.data, self.theme, avatars, number + 1, self.total_pages,
                                      self.history_chunks[number - self.first_history])
            self._cache[number] = _png(image)
            return self._cache[number]
