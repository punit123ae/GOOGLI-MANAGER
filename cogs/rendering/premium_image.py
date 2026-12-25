"""Shared surfaces and approved team-profile branding for new image reports."""

import io
from functools import lru_cache
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from cogs.rendering import teaminfo_image as ti

INK = (15, 22, 35)
WHITE = (249, 249, 253)
MUTED = (211, 220, 234)
DIM = (167, 182, 204)
SLATE = (108, 134, 176)
GREEN, RED = (122, 220, 164), (255, 127, 137)
BAT, BOWL, FIELD, FANTASY = (255, 128, 94), (172, 132, 255), (60, 224, 176), (255, 196, 64)
_FONTS = {"heavy": "InterDisplay-ExtraBold.otf", "italic": "InterDisplay-BlackItalic.otf",
          "label": "InterDisplay-SemiBold.otf"}
mix = ti._mix


@lru_cache(maxsize=160)
def font(size, face):
    try:
        return ImageFont.truetype(str(ti._HERE / "fonts" / _FONTS[face]), size)
    except OSError:
        return ti.font(size, "reg" if face == "label" else "head")


def put(draw, xy, value, size, color=WHITE, anchor="lt", face="label", *, width=None, minimum=16):
    value = " ".join(str(value).split())
    f = font(size, face)
    if width is not None:
        while size > minimum and draw.textlength(value, font=f) > width:
            size -= 1
            f = font(size, face)
        if draw.textlength(value, font=f) > width:
            while value and draw.textlength(value + "…", font=f) > width:
                value = value[:-1]
            value = value.rstrip() + "…"
    draw.text(xy, value, font=f, fill=color, anchor=anchor)


def caption(draw, xy, value, size=17, color=MUTED, anchor="lt", *, width=None):
    put(draw, xy, value, size, color, anchor, width=width, minimum=13)


def header(image, title, competition, accent, *, secondary=None):
    """Use the approved teaminfo lockup with accents sampled against the page."""
    left, right = ti._visible_accent(accent), ti._visible_accent(secondary or accent)
    y = round(55 * image.width / ti.W)
    left_bg = image.getpixel((round(image.width * .06), y))[:3]
    right_bg = image.getpixel((round(image.width * .94), y))[:3]
    page = SimpleNamespace(image=Image.new("RGBA", (ti.W, 60)),
                           theme={"accent2": mix(right, WHITE, .42)})
    page.d = ImageDraw.Draw(page.image)
    ti._profile_header(page, title, competition, title_color=mix(left, WHITE, .46),
                       rules=(mix(left_bg, left, .35), mix(right_bg, right, .35)))
    if image.width != ti.W:
        page.image = page.image.resize((image.width, round(60 * image.width / ti.W)), Image.Resampling.LANCZOS)
    image.paste(page.image, (0, 0), page.image)


def gradient(size, stops):
    w, h = size
    strip = Image.new("RGB", (1, h))
    pixels = []
    for y in range(h):
        t = y * (len(stops) - 1) / max(1, h - 1)
        i = min(len(stops) - 2, int(t))
        pixels.append(mix(stops[i], stops[i + 1], t - i))
    strip.putdata(pixels)
    return strip.resize((w, h), Image.Resampling.NEAREST)


def spot(image, center, radii, color, opacity):
    rx, ry = radii
    falloff = Image.radial_gradient("L").point(lambda v: round(((255 - v) / 255) ** 2.2 * opacity * 255))
    image.paste(color, (center[0] - rx, center[1] - ry),
                falloff.resize((2 * rx, 2 * ry), Image.Resampling.BICUBIC))


@lru_cache(maxsize=3)      # ~6 MB each, about 35 ms to rebuild
def backdrop(size, accent=None, secondary=None):
    """Visible colour across the page, with darker corners for readable type."""
    w, h = size
    left = ti._visible_accent(accent or SLATE)
    right = ti._visible_accent(secondary or accent or SLATE)
    def field(color):
        return gradient(size, [mix(INK, color, .30), mix(INK, color, .18), mix(INK, color, .12)])
    image = field(left)
    if right != left:
        sweep = Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_90)
        image = Image.composite(field(right), image, sweep.resize(size, Image.Resampling.BILINEAR))
    spot(image, (w // 6, h // 3), (w * 3 // 4, h), mix(INK, left, .54), .77)
    spot(image, (w * 5 // 6, h // 2), (w * 2 // 3, h), mix(INK, right, .48), .70)
    return image


@lru_cache(maxsize=30)
def rounded(size, radius, inset=0):
    scale = 2
    mask = Image.new("L", (size[0] * scale, size[1] * scale))
    edge = inset * scale
    ImageDraw.Draw(mask).rounded_rectangle((edge, edge, mask.width - 1 - edge, mask.height - 1 - edge),
                                          radius=radius * scale, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def surface(box, edge, *, featured=False, radius=22):
    """Satin face with a fine light-facing rim and fading lower edge."""
    _, _, w, h = box
    size = w, h
    shade = mix((31, 41, 59), edge, .17)
    top = mix(shade, edge, .25 if featured else .14)
    body = gradient(size, [top, shade, mix(INK, edge, .11)])
    # The rim tapers into the surface instead of drawing a full-strength outline.
    layer = gradient(size, [mix(top, edge, .59), mix(shade, edge, .29), mix(INK, edge, .24)])
    layer.paste(body, (0, 0), rounded(size, radius - 1, 1))
    d = ImageDraw.Draw(layer)
    if w > 74:
        d.line((37, 1, w - 37, 1), fill=mix(top, edge, .45 if featured else .27))
    return layer


def place_surface(image, box, layer, *, shadow=True, radius=22):
    x, y, w, h = box
    mask = rounded((w, h), radius)
    if shadow:
        pad = 27
        shade = Image.new("L", (w + 2 * pad, h + 2 * pad))
        shade.paste(mask, (pad, pad + 8))
        soft = shade.filter(ImageFilter.GaussianBlur(13)).point(lambda a: round(a * .38))
        image.paste((0, 0, 4), (x - pad, y - pad), soft)
    image.paste(layer, (x, y), mask)


def watermark(layer, value, accent, *, size, position, depth=0.32):
    f = font(size, "italic")
    mask = Image.new("L", layer.size)
    ImageDraw.Draw(mask).text(position, value, font=f, anchor="rt", fill=255)
    shadow = Image.new("L", layer.size)
    shadow.paste(mask, (1, 4))
    layer.paste((5, 7, 13), (0, 0), shadow.filter(ImageFilter.GaussianBlur(3)).point(lambda a: a // 3))
    fill = gradient(layer.size, [mix(accent, WHITE, .18), mix(INK, accent, .57), INK])
    layer.paste(fill, (0, 0), mask.point(lambda a: round(depth * a)))
    lower = Image.new("L", layer.size)
    lower.paste(mask, (0, 1))
    edge = ImageChops.subtract(mask, lower).point(lambda a: round(depth * .8 * a))
    layer.paste(mix(accent, WHITE, .24), (0, 0), edge)


def avatar(image, center, diameter, name, tone, photo=None, *, team=False):
    """One antialiased rim. Team crests use the same frame with contained artwork."""
    x, y = center[0] - diameter // 2, center[1] - diameter // 2
    accent = ti._visible_accent(tone or SLATE)
    rim = max(1, round(diameter * .024))
    outer = diameter + 2 * rim
    mask = rounded((outer, outer), outer // 2)
    pad = max(4, diameter // 15)
    shadow = Image.new("L", (outer + 2 * pad, outer + 2 * pad))
    shadow.paste(mask, (pad, pad))
    shadow = shadow.filter(ImageFilter.GaussianBlur(pad * .48)).point(lambda a: round(a * .48))
    image.paste(INK, (x - rim - pad, y - rim - pad + rim), shadow)
    edge = gradient((outer, outer), [mix(accent, WHITE, .28), accent, mix(INK, accent, .50)])
    image.paste(edge, (x - rim, y - rim), mask)
    source = photo if isinstance(photo, Image.Image) else ti._open(photo)
    portrait = ti._round_image(source, diameter, ring_w=0,
                               initial=ti._tag(name) if team else str(name or "?").strip()[:1].upper() or "?",
                               fill=mix(INK, accent, .25), contain=team)
    ti._paste(image, portrait, (x, y))


def png(image, *, compress_level=6):
    stream = io.BytesIO()
    image.save(stream, "PNG", compress_level=compress_level)
    return stream.getvalue()
