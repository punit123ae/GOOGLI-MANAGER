"""Shared composition for informational match, team and competition reports."""

from PIL import Image, ImageDraw

from cogs.rendering import premium_image as art
from cogs.rendering.teaminfo_image import _visible_accent

BODY_SIZE = 1600, 900


def panel(image, box, accent, *, radius=17, featured=False, shadow=True):
    x1, y1, x2, y2 = box
    placement = (x1, y1, x2 - x1, y2 - y1)
    face = art.surface(placement, accent, featured=featured, radius=radius)
    art.place_surface(image, placement, face, radius=radius, shadow=shadow)


class ReportCanvas:
    """A soft two-colour page whose foreground cards keep a neutral reading surface."""

    def __init__(self, left=None, right=None):
        self.a = _visible_accent(left or art.SLATE)
        self.b = _visible_accent(right or left or art.SLATE)
        if right is not None and self.a == self.b:
            self.b = art.mix(self.a, art.WHITE if sum(self.a) < 690 else art.INK, .21)
        self.image = art.backdrop(BODY_SIZE, left, right).copy()
        self.cards = []
        self.d = ImageDraw.Draw(self.image)

    def card(self, box, radius=17, alpha=186):
        self.cards.append((box, radius, alpha))

    def seal(self):
        for box, radius, alpha in self.cards:
            balance = (box[0] + box[2]) / (BODY_SIZE[0] * 2)
            panel(self.image, box, art.mix(self.a, self.b, balance),
                  radius=min(radius, 20), featured=alpha >= 185, shadow=box[3] - box[1] >= 125)
        self.cards.clear()
        return self.d


def framed(image, label, context=None, accent=art.BOWL, *, secondary=None):
    """Reserve a full-width brand rail so existing chart labels keep their native size."""
    width = image.width
    rail = max(1, round(65 * width / BODY_SIZE[0]))
    output = Image.new("RGB", (width, image.height + rail), (11, 15, 23))
    carry = image.crop((0, 0, width, 1)).resize((width, rail))
    fade = Image.linear_gradient("L").resize((width, rail))
    output.paste(carry, (0, 0), fade)
    output.paste(image, (0, rail))
    art.header(output, label, context, accent, secondary=secondary)
    return output


def report_png(image, label, context=None, accent=art.BOWL, *, secondary=None):
    return art.png(framed(image, label, context, accent, secondary=secondary), compress_level=3)
