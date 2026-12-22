"""Credit stamp on every image card: <owner avatar> | .q2727.  (small, top-right corner)

Every card the bot draws is saved through Pillow, so this cog wraps `Image.save` once and stamps big pictures
(900 x 450 or larger: the cards, never avatars or icons) as they are written. A picture is stamped only once even if
it is saved again, and the owner's avatar is fetched from Discord when the bot starts (a letter badge is used until then).
"""
import io

from discord.ext import commands
from PIL import Image, ImageDraw

from cogs.rendering.teaminfo_image import font
from cogs.admin.utility import BOT_OWNER_ID

CREDIT = ".q2727."
MIN_W, MIN_H = 900, 450
_state = {"avatar": None, "stamp": None, "patched": False}


def _circle(image, size):
    image = image.convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(image, (0, 0), mask)
    return out


def build_stamp():
    """The small pill: avatar | .q2727."""
    scale = 3
    h, av, pad = 22 * scale, 16 * scale, 4 * scale
    f = font(11 * scale, "bold")
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    tw = int(probe.textlength(CREDIT, font=f))
    w = pad + av + 7 * scale + 1 * scale + 7 * scale + tw + 10 * scale
    pill = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(pill)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=(8, 12, 24, 190), outline=(255, 255, 255, 60), width=scale)
    if _state["avatar"] is not None:
        pill.alpha_composite(_circle(_state["avatar"], av), (pad, (h - av) // 2))
    else:
        d.ellipse((pad, (h - av) // 2, pad + av, (h + av) // 2), fill=(100, 185, 255, 255))
        d.text((pad + av // 2, h // 2), CREDIT[1].upper(), font=font(10 * scale, "bold"), fill=(8, 12, 24, 255), anchor="mm")
    x = pad + av + 7 * scale
    d.rectangle((x, 5 * scale, x + scale, h - 5 * scale), fill=(255, 255, 255, 110))
    d.text((x + 8 * scale, h // 2), CREDIT, font=f, fill=(255, 255, 255, 235), anchor="lm")
    return pill.resize((w // scale, h // scale), Image.LANCZOS)


def stamp(image):
    """Stamp one image in place (top-right corner). Skips small pictures and anything already stamped."""
    try:
        if image.mode not in ("RGB", "RGBA") or image.width < MIN_W or image.height < MIN_H:
            return
        if getattr(image, "_gm_stamped", False):
            return
        if _state["stamp"] is None:
            _state["stamp"] = build_stamp()
        pill = _state["stamp"]
        image.paste(pill, (image.width - pill.width - 12, 1), pill)
        image._gm_stamped = True
    except Exception as exc:                                   # a credit must never stop a card from being sent
        print(f"[watermark] skipped: {type(exc).__name__}: {exc}", flush=True)


def install():
    if _state["patched"]:
        return
    original = Image.Image.save

    def save(self, fp, format=None, **params):
        fmt = (format or "").upper()
        if fmt in ("PNG", "JPEG", "JPG", "WEBP") and isinstance(fp, (io.BytesIO, io.BufferedIOBase)):
            stamp(self)
        return original(self, fp, format, **params)

    Image.Image.save = save
    _state["patched"] = True


class Watermark(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        install()

    async def cog_load(self):
        self.bot.loop.create_task(self._fetch_avatar())

    async def _fetch_avatar(self):
        try:
            await self.bot.wait_until_ready()
            user = await self.bot.fetch_user(BOT_OWNER_ID)
            data = await user.display_avatar.replace(size=64, format="png").read()
            _state["avatar"] = Image.open(io.BytesIO(data)).convert("RGBA")
            _state["stamp"] = None                              # rebuild with the real avatar
        except Exception as exc:
            print(f"[watermark] owner avatar not loaded: {type(exc).__name__}: {exc}", flush=True)


async def setup(bot):
    await bot.add_cog(Watermark(bot))
