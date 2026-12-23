"""Picture cards for +help: a home board with every category, and a command list per category.

home      {"guild", "avatar", "name", "total", "prefix", "categories": [(name, count)]}
category  {"guild", "name", "index", "page", "pages", "total", "count", "items": [{"name", "usage", "desc", "access"}]}
"""
from cogs.rendering.report_frame import framed
from cogs.statistics.awards import _tile_glass
from PIL import ImageDraw
from cogs.rendering.teaminfo_image import DIM, MUTED, WHITE, _clip, _fit, _mix, _open, _paste, _pill, _round_image, _text, font
from cogs.rendering.versus_image import _Canvas, _footer, _png

_INK = (12, 18, 32)
GOLD = (255, 206, 90)
UP = (62, 224, 172)
DOWN = (255, 100, 112)
BLUE = (100, 185, 255)
VIOLET = (170, 130, 255)
PINK = (255, 130, 190)
ORANGE = (255, 160, 90)
PALETTE = [BLUE, UP, GOLD, VIOLET, PINK, ORANGE]

ACCESS_STYLE = {"EVERYONE": UP, "STAFF": GOLD, "OWNER": DOWN, "CAPTAIN": BLUE, "VARIES": MUTED}


def accent_for(index):
    return PALETTE[index % len(PALETTE)]


def access_label(text):
    low = (text or "").lower()
    if low.startswith("everyone"):
        return "EVERYONE"
    if "whitelist" in low or "staff" in low:
        return "STAFF"
    if low.startswith("bot owner") or "owner" in low:
        return "OWNER"
    if "captain" in low or "team member" in low:
        return "CAPTAIN"
    return "VARIES"


def _wrap(d, text, width, size, lines=2, kind="bold"):
    words, out, cur = str(text).split(), [], ""
    f = font(size, kind)
    for w in words:
        trial = (cur + " " + w).strip()
        if d.textlength(trial, font=f) <= width or not cur:
            cur = trial
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = _clip(d, out[-1] + " …", width, size, kind)
    return [_clip(d, line, width, size, kind) for line in out]


# =========================================================================== home

def render_home(data):
    cats = data["categories"]
    c = _Canvas(BLUE, VIOLET)
    c.card((50, 22, 1550, 232), 28, 168)
    rows = max(1, -(-len(cats) // 6))
    gap = 14
    top = 250
    th = int((852 - top - gap * (rows - 1)) / rows)
    tw = int((1500 - gap * 5) / 6)
    boxes = []
    for i in range(len(cats)):
        x = 50 + (i % 6) * (tw + gap)
        y = top + (i // 6) * (th + gap)
        boxes.append((x, y, x + tw, y + th))
        c.card(boxes[-1], 22, 150)
    d = c.seal()
    _tile_glass(c, (50, 22, 1550, 232), BLUE)
    ring = _round_image(_open(data.get("avatar")), 130, ring=BLUE, ring_w=6, initial="G")
    _paste(c.image, ring, (96, 127 - ring.size[1] // 2))
    _text(d, (270, 78), "COMMAND GUIDE", 56, WHITE, "lm", "head")
    _text(d, (272, 126), "RUN THE LEAGUE  •  READ THE STATS  •  TRADE THE PLAYERS", 17, MUTED, "lm", "bold")
    x = 272
    for label, col in ((f"{data['total']} COMMANDS", BLUE), (f"{len(cats)} CATEGORIES", VIOLET),
                       (f"PREFIX  {data['prefix']}", GOLD)):
        x += _pill(d, x, 156, label, 15, fill=_mix(col, _INK, 0.78), fg=col, pad=18, h=34) + 12
    d.rounded_rectangle((1180, 52, 1518, 206), radius=24, fill=_mix(GOLD, _INK, 0.9), outline=_mix(GOLD, _INK, 0.5), width=2)
    _text(d, (1349, 80), "HOW TO USE", 19, GOLD, "mm", "head")
    _text(d, (1349, 116), "PICK A CATEGORY BELOW", 19, WHITE, "mm", "bold")
    _text(d, (1349, 149), f"{data['prefix']}help <command> FOR DETAILS", 16, MUTED, "mm", "bold")
    _text(d, (1349, 180), "STAFF = WHITELISTED ROLES", 14, DIM, "mm", "bold")
    for i, ((name, count), box) in enumerate(zip(cats, boxes)):
        col = accent_for(i)
        _tile_glass(c, box, col)
        x1, y1, x2, y2 = box
        _text(d, (x1 + 20, y1 + 38), f"{i + 1:02d}", 30, col, "lm", "head")
        label = name.upper()
        size = _fit(d, label, tw - 36, 21, 12, "head")
        _text(d, (x1 + 20, y1 + int(th * 0.56)), _clip(d, label, tw - 36, size, "head"), size, WHITE, "lm", "head")
        _text(d, (x1 + 20, y2 - 28), f"{count} COMMAND{'S' if count != 1 else ''}", 13, MUTED, "lm", "bold")
    _footer(c, "GOOGLI MANAGER  •  COMMAND GUIDE", None)
    return framed(c.image, "HELP", data.get("guild"), c.a, secondary=c.b)


def render_home_png(data):
    return _png(render_home(data))


# =========================================================================== one category

def render_category(data):
    accent = accent_for(data["index"])
    c = _Canvas(accent, BLUE)
    c.card((50, 22, 1550, 150), 28, 168)
    c.card((50, 166, 1550, 852), 26, 150)
    d = c.seal()
    _tile_glass(c, (50, 22, 1550, 150), accent)
    _tile_glass(c, (50, 166, 1550, 852), accent)
    name = data["name"].upper()
    size = _fit(d, name, 760, 52, 24, "head")
    _text(d, (90, 76), _clip(d, name, 760, size, "head"), size, WHITE, "lm", "head")
    _text(d, (92, 118), "COMMANDS IN THIS CATEGORY", 14, MUTED, "lm", "bold")
    x = 1518
    for label, col in ((f"PAGE {data['page'] + 1} / {data['pages']}", accent), (f"{data['count']} COMMANDS", BLUE)):
        w = int(d.textlength(label, font=font(16, "bold"))) + 40
        x -= w
        _pill(d, x, 58, label, 16, fill=_mix(col, _INK, 0.78), fg=col, pad=20, h=36)
        x -= 12
    items = data["items"]
    per = data.get("per_page", 7)
    row_h = 90
    for i, item in enumerate(items):
        y = 184 + i * (row_h + 4)
        d.rounded_rectangle((72, y, 1528, y + row_h), radius=18, fill=_mix(accent, _INK, 0.92),
                            outline=_mix(accent, _INK, 0.65), width=1)
        d.rounded_rectangle((72, y + 14, 78, y + row_h - 14), radius=3, fill=accent)
        nm = item["name"]
        _text(d, (100, y + 30), _clip(d, nm, 440, 24, "head"), 24, WHITE, "lm", "head")
        _text(d, (100, y + 62), _clip(d, item["usage"], 440, 14, "bold"), 14, accent, "lm", "bold")
        lines = _wrap(d, item["desc"], 700, 16, 2)
        for j, line in enumerate(lines):
            _text(d, (570, y + (45 if len(lines) == 1 else 32 + j * 26)), line, 16, WHITE if j == 0 else MUTED, "lm", "bold")
        label = access_label(item["access"])
        col = ACCESS_STYLE[label]
        w = int(d.textlength(label, font=font(14, "head"))) + 36
        d.rounded_rectangle((1500 - w, y + 28, 1500, y + 62), radius=17, fill=_mix(col, _INK, 0.8), outline=_mix(col, _INK, 0.4), width=1)
        _text(d, (1500 - w // 2, y + 45), label, 14, col, "mm", "head")
    if not items:
        _text(d, (800, 500), "NO COMMANDS HERE YET", 26, DIM, "mm", "head")
    _footer(c, "GOOGLI MANAGER  •  COMMAND GUIDE  •  PICK ANOTHER CATEGORY FROM THE MENU", None)
    return framed(c.image, "HELP", data.get("guild"), c.a, secondary=c.b)


def render_category_png(data):
    return _png(render_category(data))
