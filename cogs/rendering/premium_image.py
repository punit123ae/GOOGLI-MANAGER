"""Shared surfaces and approved team-profile branding for new image reports."""

import io
import random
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


# The one page background used by every image report: deep navy ink with the report's
# colour lit from the top. Comparisons pass two colours and get one on each side.
PAGE_TOP, PAGE_MIDDLE, PAGE_BOTTOM = (14, 17, 30), (11, 14, 25), (8, 10, 18)
CARD = (22, 26, 40)
CARD_FOOT = (15, 18, 29)


@lru_cache(maxsize=1)
def _dither_tile():
    """A fixed -1/0/+1 grain that stops gradients banding without looking textured."""
    values = random.Random(7).choices((127, 128, 129), k=256 * 256)
    return Image.frombytes("L", (256, 256), bytes(values)).convert("RGB")


def _dither(image):
    tile = _dither_tile()
    noise = Image.new("RGB", image.size)
    for x in range(0, image.width, tile.width):
        for y in range(0, image.height, tile.height):
            noise.paste(tile, (x, y))
    return ImageChops.add(image, noise, 1, -128)


@lru_cache(maxsize=4)      # up to ~7 MB each, about 60 ms to rebuild
def backdrop(size, accent=None, secondary=None):
    """The shared page background. Callers must copy() before drawing on it."""
    w, h = size
    left = ti._visible_accent(accent or SLATE)
    right = ti._visible_accent(secondary or accent or SLATE)
    image = gradient(size, [PAGE_TOP, PAGE_MIDDLE, PAGE_BOTTOM])
    if right != left:
        spot(image, (w // 10, h // 6), (w * 7 // 10, h), mix(PAGE_MIDDLE, left, .50), .92)
        spot(image, (w * 9 // 10, h // 6), (w * 7 // 10, h), mix(PAGE_MIDDLE, right, .50), .92)
    else:
        spot(image, (w * 66 // 100, h // 10), (w * 2 // 3, h * 3 // 4), mix(PAGE_MIDDLE, left, .40), .88)
        spot(image, (w // 12, h * 55 // 100), (w // 2, h * 4 // 5), mix(PAGE_MIDDLE, left, .30), .50)
    arcs = Image.new("RGBA", size)
    draw = ImageDraw.Draw(arcs)
    step = max(12, w // 87)
    for i in range(8):
        inset = i * step
        draw.arc((w // 2 + inset, -h // 2 + inset, w + w // 6 - inset, h // 2 - inset),
                 18, 157, fill=right + (17 - i,), width=1)
    return _dither(Image.alpha_composite(image.convert("RGBA"), arcs).convert("RGB"))


@lru_cache(maxsize=30)
def rounded(size, radius, inset=0):
    scale = 2
    mask = Image.new("L", (size[0] * scale, size[1] * scale))
    edge = inset * scale
    ImageDraw.Draw(mask).rounded_rectangle((edge, edge, mask.width - 1 - edge, mask.height - 1 - edge),
                                          radius=radius * scale, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def surface(box, edge, *, featured=False, radius=22):
    """The shared card: a quiet navy face, colour lit from the top right, and a fine rim."""
    _, _, w, h = box
    size = w, h
    face = gradient(size, [mix(CARD, edge, .18 if featured else .12), CARD, CARD_FOOT])
    spot(face, (w * 86 // 100, 0), (max(1, w * 3 // 4), max(1, h * 5 // 4)),
         mix(CARD, edge, .28 if featured else .20), .72)
    layer = gradient(size, [mix(CARD, edge, .60), mix(CARD, edge, .32), (33, 37, 52)])
    layer.paste(face, (0, 0), rounded(size, max(1, radius - 1), 1))
    if w > 74:
        ImageDraw.Draw(layer).line((37, 1, w - 37, 1), fill=mix(CARD, edge, .74 if featured else .58))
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


def tile(image, box, color, *, radius=22):
    """The shared card for an (x1, y1, x2, y2) box, marked with its category tab."""
    x1, y1, x2, y2 = (int(value) for value in box)
    placement = (x1, y1, x2 - x1, y2 - y1)
    place_surface(image, placement, surface(placement, color, radius=radius), radius=radius)
    ImageDraw.Draw(image).rounded_rectangle((x1 + 28, y1, x1 + 100, y1 + 5), radius=2, fill=color)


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
