"""Pillow-only image helpers for the points-table design tests (no numpy)."""
from PIL import Image, ImageChops


def changed(a, b, threshold=12):
    """Mask (mode L) of pixels that differ noticeably between two same-size images."""
    diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
    return diff.point(lambda v: 255 if v > threshold else 0)


def empty(mask, box):
    return mask.crop(box).getbbox() is None


def _groups(values):
    out, start, prev = [], values[0], values[0]
    for v in values[1:]:
        if v != prev + 1:
            out.append((start + prev) / 2)
            start = v
        prev = v
    out.append((start + prev) / 2)
    return out


def measure_grid(path):
    """(horizontal rules, vertical rules) measured from the picture: bright cyan lines spanning the table."""
    img = Image.open(path).convert("RGB").getchannel("G").point(lambda v: 255 if v > 170 else 0)
    rows = [y for y in range(250, 850) if img.crop((260, y, 1540, y + 1)).histogram()[255] / 1280 > 0.6]
    cols = [x for x in range(90, 1600) if img.crop((x, 345, x + 1, 820)).histogram()[255] / 475 > 0.6]
    return _groups(rows), _groups(cols)
