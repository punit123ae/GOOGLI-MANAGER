"""Shared surfaces and approved team-profile branding for new image reports."""

import io
from functools import lru_cache
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from cogs.rendering import teaminfo_image as ti

INK = (14, 13, 19)
WHITE = (248, 244, 240)
MUTED = (196, 185, 185)
DIM = (155, 145, 150)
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


def header(image, title, competition, accent):
    """Reuse the exact approved teaminfo lockup, scaled uniformly on wider canvases."""
    page = SimpleNamespace(image=Image.new("RGBA", (ti.W, 60)),
                           theme={"accent": accent, "accent2": mix(accent, WHITE, .42)})
    page.d = ImageDraw.Draw(page.image)
    ti._profile_header(page, title, competition)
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


@lru_cache(maxsize=9)
def backdrop(size, accent):
    w, h = size
    image = gradient(size, [INK, mix(INK, accent, .046), (10, 10, 15)])
    spot(image, (w * 63 // 100, h // 5), (w * 2 // 3, h * 3 // 4), mix(INK, accent, .35), .82)
    spot(image, (w // 6, h // 2), (w // 2, h * 4 // 5), mix(INK, accent, .25), .35)
    noise = Image.effect_noise(size, 13).convert("RGB")
    image = Image.blend(image, ImageChops.soft_light(image, noise), .42)
    texture = Image.new("RGBA", size)
    draw = ImageDraw.Draw(texture)
    for i in range(8):
        inset = i * 22
        draw.arc((w // 2 + inset, -h // 2 + inset, w + w // 6 - inset, h // 2 - inset),
                 18, 157, fill=accent + (17 - i,), width=1)
    return Image.alpha_composite(image.convert("RGBA"), texture).convert("RGB")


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
    top = mix((30, 27, 34), edge, .15)
    body = gradient(size, [mix(top, INK, .36), top, mix(INK, edge, .034)])
    spot(body, (int(w * .64), -45), (w, h * 2), mix(top, edge, .32), .40 if featured else .25)
    # The rim tapers into the surface instead of drawing a full-strength outline.
    layer = gradient(size, [mix(edge, WHITE, .20), mix(edge, INK, .65), mix(edge, INK, .84)])
    layer.paste(body, (0, 0), rounded(size, radius - 1, 1))
    d = ImageDraw.Draw(layer)
    if w > 74:
        d.line((37, 1, w - 37, 1), fill=mix(top, edge, .45 if featured else .27))
    return layer


def place_surface(image, box, layer, *, shadow=True, radius=22):
    x, y, w, h = box
    mask = rounded((w, h), radius)
    if shadow:
        pad = 38
        shade = Image.new("L", (w + 2 * pad, h + 2 * pad))
        shade.paste(mask, (pad, pad + 11))
        soft = shade.filter(ImageFilter.GaussianBlur(18)).point(lambda a: round(a * .58))
        image.paste((0, 0, 4), (x - pad, y - pad), soft)
    image.paste(layer, (x, y), mask)


def watermark(layer, value, accent, *, size, position):
    f = font(size, "italic")
    mask = Image.new("L", layer.size)
    ImageDraw.Draw(mask).text(position, value, font=f, anchor="rt", fill=255)
    fill = gradient(layer.size, [mix(INK, accent, .47), mix(INK, accent, .34), mix(INK, accent, .13)])
    layer.paste(fill, (0, 0), mask.point(lambda a: round(.84 * a)))
    edge = Image.new("L", layer.size)
    ImageDraw.Draw(edge).text(position, value, font=f, anchor="rt", fill=0, stroke_width=1, stroke_fill=123)
    layer.paste(mix(INK, accent, .53), (0, 0), edge)


def avatar(image, center, diameter, name, tone, photo=None, club=None, *, team=False):
    x, y = center[0] - diameter // 2, center[1] - diameter // 2
    d = ImageDraw.Draw(image)
    d.ellipse((x - 4, y, x + diameter + 4, y + diameter + 7), fill=INK)
    d.ellipse((x - 4, y - 4, x + diameter + 4, y + diameter + 4), outline=mix(INK, tone, .48))
    d.ellipse((x - 1, y - 1, x + diameter + 1, y + diameter + 1), outline=mix(tone, WHITE, .20), width=2)
    badge = ti._round_image(ti._open(club if team else photo), diameter, ring_w=0,
                            initial=ti._tag(name) if team else (name[:1] or "?").upper(),
                            fill=mix((35, 31, 41), tone, .22), contain=team)
    ti._paste(image, badge, (x, y))
    if club and not team:
        small = 40 if diameter > 85 else 20
        mark = ti._round_image(ti._open(club), small, ring=mix(tone, WHITE, .10), ring_w=2,
                               initial="", fill=INK, contain=True)
        ti._paste(image, mark, (x + diameter - small + 7, y + diameter - small + 7))


def png(image, *, compress_level=6):
    stream = io.BytesIO()
    image.save(stream, "PNG", compress_level=compress_level)
    return stream.getvalue()
