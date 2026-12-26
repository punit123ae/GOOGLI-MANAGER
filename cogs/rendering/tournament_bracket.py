"""Bracket-style tournament progression image for the tournament planner.

The picture is derived entirely from the plan dictionary, so it works for any
combination of league and knockout stages, subsets and qualification /
elimination routes, and it shows entrants, results and qualification as they
are recorded.  No Discord imports; Pillow only.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

from cogs.rendering import premium_image as art
from cogs.rendering.report_frame import framed
from cogs.tournaments import tournament_planner as planner
from cogs.shared.paths import ASSETS_DIR

# Brand palette shared with the points-table and leaderboard artwork.
BG = (4, 20, 33)
PANEL = (9, 38, 58)
PANEL_EDGE = (30, 82, 110)
SLOT = (16, 56, 82)
SLOT_EDGE = (36, 92, 122)
LINE = (70, 128, 156)
WHITE = (255, 255, 255)
MUTED = (140, 172, 192)
DIM = (96, 124, 142)
CYAN = (0, 229, 255)
GREEN = (46, 230, 90)
RED = (255, 64, 64)
AMBER = (255, 170, 64)
GOLD = (255, 200, 64)
ACCENTS = [CYAN, (167, 139, 250), AMBER, (255, 105, 180), (163, 230, 53), (96, 165, 250)]

HERE = ASSETS_DIR
BRAND_FONT = HERE / "Agrandir-TextBold.otf"
SYSTEM_FONTS = [
    "/usr/share/fonts/truetype/arimo/Arimo-Bold.ttf",
    "/usr/share/fonts/truetype/croscore/Arimo-Bold.ttf",
    "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/Library/Fonts/Arial Bold.ttf",
]

MARGIN = 48
HEADER_H = 138
FOOTER_H = 74
GUTTER = 168            # space between columns, holds arrows and route labels
PAD = 22
PANEL_GAP = 40
SLOT_H = 34
GROUP_W = 318
NODE_W = 262
ROUND_GAP = 62
ROW_H = 84              # vertical pitch of first-round knockout rows
PANEL_HEAD = 92
MAX_SIDE = 4800
SUPERSAMPLE_LIMIT = 2_400_000

_fonts = {}


def font(size, bold=True):
    key = (int(size), bold)
    if key not in _fonts:
        loaded = None
        for candidate in [BRAND_FONT, *map(Path, SYSTEM_FONTS)]:
            try:
                loaded = ImageFont.truetype(str(candidate), int(size))
                break
            except OSError:
                continue
        if loaded is None:
            try:
                loaded = ImageFont.load_default(int(size))
            except TypeError:
                loaded = ImageFont.load_default()
        _fonts[key] = loaded
    return _fonts[key]


class Canvas:
    """Drawing surface addressed in 1x units; supersampled when small enough."""

    def __init__(self, width, height, supersample):
        self.ss = supersample
        self.width, self.height = width, height
        self.image = art.backdrop((width, height), CYAN).resize(
            (width * self.ss, height * self.ss), Image.Resampling.BILINEAR)
        self.draw = ImageDraw.Draw(self.image, "RGBA")

    def s(self, value):
        return int(round(value * self.ss))

    def pts(self, points):
        return [(self.s(x), self.s(y)) for x, y in points]

    def rect(self, box, radius=8, fill=None, outline=None, width=1):
        self.draw.rounded_rectangle([self.s(v) for v in box], radius=self.s(radius), fill=fill,
                                    outline=outline, width=max(1, self.s(width)) if outline else 0)

    def line(self, points, fill, width=2, dashed=False):
        if not dashed:
            self.draw.line(self.pts(points), fill=fill, width=max(1, self.s(width)), joint="curve")
            return
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            length = max(abs(x2 - x1), abs(y2 - y1))
            steps = int(length // 12)
            for i in range(0, steps + 1):
                a, b = i * 12, min(length, i * 12 + 7)
                if a >= length:
                    break
                fx1 = x1 + (x2 - x1) * a / length
                fy1 = y1 + (y2 - y1) * a / length
                fx2 = x1 + (x2 - x1) * b / length
                fy2 = y1 + (y2 - y1) * b / length
                self.draw.line(self.pts([(fx1, fy1), (fx2, fy2)]), fill=fill, width=max(1, self.s(width)))

    def polygon(self, points, fill):
        self.draw.polygon(self.pts(points), fill=fill)

    def ellipse(self, box, fill=None, outline=None, width=1):
        self.draw.ellipse([self.s(v) for v in box], fill=fill, outline=outline, width=max(1, self.s(width)))

    def text_width(self, text, size):
        return self.draw.textlength(str(text), font=font(size * self.ss)) / self.ss

    def fit(self, text, size, max_width, min_size=11):
        text = str(text)
        while size > min_size and self.text_width(text, size) > max_width:
            size -= 1
        while len(text) > 1 and self.text_width(text, size) > max_width:
            text = text[:-2].rstrip() + "…"
        return text, size

    def text(self, xy, text, size, fill=WHITE, anchor="la", max_width=None, min_size=11):
        text = str(text)
        if max_width is not None:
            text, size = self.fit(text, size, max_width, min_size)
        self.draw.text((self.s(xy[0]), self.s(xy[1])), text, font=font(size * self.ss), fill=fill, anchor=anchor)

    def finish(self):
        image = self.image
        if self.ss > 1:
            image = image.resize((self.width, self.height), Image.LANCZOS)
        longest = max(image.size)
        if longest > MAX_SIDE:
            scale = MAX_SIDE / longest
            image = image.resize((max(1, int(image.width * scale)), max(1, int(image.height * scale))), Image.LANCZOS)
        return image


# ----------------------------------------------------------------- structure
def knockout_structure(n):
    """Rounds of nodes, each with two feeds, mirroring planner.activate/finish_stage.

    A feed is ("seed", index into entrants) or ("match", round index, node index).
    """
    rounds_total = (n - 1).bit_length()
    byes = (1 << rounds_total) - n
    playing = n - byes
    first = [{"feeds": [("seed", byes + i), ("seed", byes + playing - 1 - i)]} for i in range(playing // 2)]
    rounds = [first]
    advance = [("seed", k) for k in range(byes)] + [("match", 0, j) for j in range(len(first))]
    while len(advance) > 1:
        nodes = [{"feeds": [advance[j], advance[-1 - j]]} for j in range(len(advance) // 2)]
        rounds.append(nodes)
        advance = [("match", len(rounds) - 1, j) for j in range(len(nodes))]
    return rounds, byes


def round_title(index, total, size):
    remaining = total - index          # 1 for the final
    if remaining == 1:
        return "FINAL"
    if remaining == 2:
        return "SEMI-FINALS"
    if remaining == 3:
        return "QUARTER-FINALS"
    return f"ROUND OF {2 ** remaining}"


def stage_depths(plan):
    depth = []
    for stage in plan["stages"]:
        source = stage["source"]
        depth.append(depth[source[0] - 1] + 1 if isinstance(source, list) else 0)
    return depth


def stage_offsets(plan):
    offsets, total = [], 0
    for stage in plan["stages"]:
        offsets.append(total)
        total += planner.fixture_count(stage)
    return offsets


def state_signature(plan):
    """Short digest that changes whenever the picture would change."""
    body = [[(f["id"], f["winner"]) for f in s["fixtures"]] + [s["entrants"], s["qualified"], s["eliminated"],
                                                                   s["tie_orders"]] for s in plan["stages"]]
    return hashlib.sha1(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:14]


def champions(plan):
    """(competition, stage) pairs that end in a single winner, one per competition."""
    dependents = {i + 1: [] for i in range(len(plan["stages"]))}
    for stage in plan["stages"]:
        if isinstance(stage["source"], list):
            dependents[stage["source"][0]].append(stage["id"])
    result = {}
    for stage in plan["stages"]:
        if not dependents[stage["id"]]:
            result[stage["competition"].casefold()] = stage
    return [stage for stage in result.values() if stage["qualifiers"] == 1]


# -------------------------------------------------------------------- panels
class Panel:
    def __init__(self, kind, column, width, height, stage=None, label=""):
        self.kind, self.column, self.width, self.height = kind, column, width, height
        self.stage, self.label = stage, label
        self.x = self.y = 0
        self.out_y = None      # y where outgoing arrows should leave (knockout final)


def group_grid(groups):
    if groups <= 1:
        return 1
    if groups <= 4:
        return 2
    if groups <= 9:
        return 3
    return 4


def measure_league(stage):
    groups = stage["groups"]
    cols = group_grid(groups)
    sizes = planner.group_sizes(stage["count"], groups)
    block_h = 40 + max(sizes) * SLOT_H + 8
    rows = (groups + cols - 1) // cols
    width = PAD * 2 + cols * GROUP_W + (cols - 1) * 18
    height = PANEL_HEAD + rows * block_h + (rows - 1) * 16 + PAD
    return width, height, cols, block_h


def measure_knockout(stage):
    rounds, byes = knockout_structure(stage["count"])
    leaves = len(rounds[0]) + (byes if len(rounds) > 1 else 0)
    width = PAD * 2 + len(rounds) * NODE_W + (len(rounds) - 1) * ROUND_GAP
    height = PANEL_HEAD + 30 + leaves * ROW_H + PAD
    return width, height


# ------------------------------------------------------------------ drawing
def status_of(stage):
    state = planner.stage_state(stage)
    recorded = sum(f["winner"] is not None for f in stage["fixtures"])
    if state == "Waiting for entrants":
        return "UPCOMING", MUTED
    if state == "Completed":
        return "COMPLETE", GREEN
    if state == "Waiting for tie-break confirmation":
        return "TIE-BREAK", AMBER
    return ("LIVE", CYAN) if recorded else ("READY", CYAN)


def draw_slot(cv, x, y, w, name, kind, *, tag=None, right=None, rank=None):
    """kind: normal | win | lose | qual | elim | tbd | bye"""
    fill, edge, color = SLOT, SLOT_EDGE, WHITE
    stripe = None
    if kind == "win":
        fill, edge, stripe = (14, 76, 64), GREEN, GREEN
    elif kind == "qual":
        fill, edge, stripe = (14, 72, 60), (30, 130, 90), GREEN
    elif kind == "lose":
        fill, edge, color = (11, 36, 54), (28, 66, 88), DIM
    elif kind == "elim":
        fill, edge, color, stripe = (11, 36, 54), (28, 66, 88), DIM, RED
    elif kind == "tbd":
        fill, edge, color = (9, 30, 46), (24, 58, 78), DIM
    elif kind == "bye":
        fill, edge = (12, 44, 66), (36, 92, 122)
    cv.rect((x, y, x + w, y + SLOT_H - 4), radius=6, fill=fill, outline=edge, width=1)
    if stripe:
        cv.rect((x, y + 2, x + 5, y + SLOT_H - 6), radius=2, fill=stripe)
    left = x + 14
    if rank is not None:
        cv.text((left, y + (SLOT_H - 4) / 2), rank, 14, MUTED if kind != "tbd" else DIM, anchor="lm")
        left += 24
    right_w = 0
    if right:
        right_w = cv.text_width(right, 14) + 10
        cv.text((x + w - 10, y + (SLOT_H - 4) / 2), right, 14, MUTED if kind not in ("win", "qual") else GREEN, anchor="rm")
    if tag:
        tag_w = cv.text_width(tag, 11) + 12
        cv.rect((x + w - 10 - right_w - tag_w, y + 6, x + w - 10 - right_w, y + SLOT_H - 10), radius=4,
                fill=(0, 229, 255, 40), outline=CYAN, width=1)
        cv.text((x + w - 10 - right_w - tag_w / 2, y + (SLOT_H - 4) / 2), tag, 11, CYAN, anchor="mm")
        right_w += tag_w + 6
    cv.text((left, y + (SLOT_H - 4) / 2), name, 17, color, anchor="lm",
            max_width=w - (left - x) - right_w - 12, min_size=11)


def panel_header(cv, panel, accent, plan):
    stage = panel.stage
    x, y, w = panel.x, panel.y, panel.width
    cv.rect((x, y, x + w, y + panel.height), radius=14, fill=PANEL, outline=accent, width=2)
    cv.rect((x, y, x + w, y + 8), radius=4, fill=accent)
    cv.text((x + PAD, y + 24), f"{stage['competition'].upper()}  ·  STAGE {stage['id']}", 13, accent,
            max_width=w - PAD * 2 - 150)
    cv.text((x + PAD, y + 40), stage["name"], 26, WHITE, max_width=w - PAD * 2 - 150, min_size=16)
    if stage["kind"] == "league":
        detail = (f"{stage['count']} teams · {stage['groups']} group{'s' if stage['groups'] > 1 else ''} · "
                  f"{'double' if stage['legs'] == 2 else 'single'} round robin · top {stage['top']} advance"
                  f"{' per group' if stage['groups'] > 1 else ''}")
    else:
        detail = f"{stage['count']} teams · single elimination · seeded byes" if stage["count"] & (stage["count"] - 1) \
            else f"{stage['count']} teams · single elimination"
    cv.text((x + PAD, y + 74), detail, 13, MUTED, max_width=w - PAD * 2 - 150)
    label, color = status_of(stage)
    chip_w = cv.text_width(label, 12) + 22
    cv.rect((x + w - PAD - chip_w, y + 22, x + w - PAD, y + 44), radius=11, fill=color + (45,), outline=color, width=1)
    cv.text((x + w - PAD - chip_w / 2, y + 33), label, 12, color, anchor="mm")
    done = sum(f["winner"] is not None for f in stage["fixtures"])
    total = planner.fixture_count(stage)
    cv.text((x + w - PAD, y + 60), f"{done}/{total} matches", 13, MUTED, anchor="ra")
    if total:
        bar_w = 118
        cv.rect((x + w - PAD - bar_w, y + 76, x + w - PAD, y + 82), radius=3, fill=(255, 255, 255, 28))
        if done:
            cv.rect((x + w - PAD - bar_w, y + 76, x + w - PAD - bar_w + max(6, bar_w * done / total), y + 82),
                    radius=3, fill=color)


def draw_league(cv, panel, accent, plan):
    stage = panel.stage
    panel_header(cv, panel, accent, plan)
    width, height, cols, block_h = measure_league(stage)
    sizes = planner.group_sizes(stage["count"], stage["groups"])
    finished = stage["qualified"] is not None
    for g in range(1, stage["groups"] + 1):
        col, row = (g - 1) % cols, (g - 1) // cols
        bx = panel.x + PAD + col * (GROUP_W + 18)
        by = panel.y + PANEL_HEAD + row * (block_h + 16)
        cv.text((bx + 4, by + 12), f"GROUP {chr(64 + g) if g <= 26 else g}", 15, accent, anchor="lm")
        cv.text((bx + GROUP_W - 10, by + 12), "W-L   PTS", 11, MUTED, anchor="rm")
        rows = planner.standings(stage, g) if stage["entrants"] is not None else None
        any_played = bool(rows and any(r["played"] for r in rows))
        for i in range(sizes[g - 1]):
            y = by + 26 + i * SLOT_H
            if rows is None:
                draw_slot(cv, bx, y, GROUP_W, "TBD", "tbd", rank=i + 1)
                continue
            r = rows[i]
            in_zone = i < stage["top"]
            if finished:
                kind = "qual" if r["team"] in stage["qualified"] else "elim"
            elif any_played and in_zone:
                kind = "qual"
            else:
                kind = "normal"
            draw_slot(cv, bx, y, GROUP_W, r["team"], kind, rank=i + 1, right=f"{r['wins']}-{r['losses']}   {r['points']}")
        if rows is not None and not finished and any_played and stage["top"] < sizes[g - 1]:
            cut = by + 26 + stage["top"] * SLOT_H - 3
            cv.line([(bx, cut), (bx + GROUP_W, cut)], GREEN, 1, dashed=True)


def knockout_layout(stage, panel):
    """Return node/leaf geometry (centres) for a knockout panel."""
    rounds, byes = knockout_structure(stage["count"])
    total = len(rounds)
    order = [[] for _ in rounds]
    order[-1] = [0]
    leaves = None
    for r in range(total - 1, 0, -1):
        feeds = [feed for j in order[r] for feed in rounds[r][j]["feeds"]]
        if r > 1:
            order[r - 1] = [feed[2] for feed in feeds]
        else:
            leaves = feeds
            order[0] = [feed[2] for feed in feeds if feed[0] == "match"]
    top = panel.y + PANEL_HEAD + 30
    seed_y, node_y = {}, {}
    if total == 1:
        node_y[(0, 0)] = top + ROW_H / 2
    else:
        for k, feed in enumerate(leaves):
            y = top + (k + 0.5) * ROW_H
            if feed[0] == "seed":
                seed_y[feed[1]] = y
            else:
                node_y[(0, feed[2])] = y
        for r in range(1, total):
            for j, node in enumerate(rounds[r]):
                ys = [seed_y[f[1]] if f[0] == "seed" else node_y[(f[1], f[2])] for f in node["feeds"]]
                node_y[(r, j)] = sum(ys) / 2
    return rounds, byes, seed_y, node_y


def draw_knockout(cv, panel, accent, plan, offset):
    stage = panel.stage
    panel_header(cv, panel, accent, plan)
    rounds, byes, seed_y, node_y = knockout_layout(stage, panel)
    total = len(rounds)
    entrants = stage["entrants"]
    fixtures = {}
    for f in sorted(stage["fixtures"], key=lambda f: (f["round"], int(f["id"].split("-M")[-1]))):
        fixtures.setdefault(f["round"], []).append(f)
    numbers = []
    running = offset
    for r in range(total):
        numbers.append(running)
        running += len(rounds[r])
    col_x = [panel.x + PAD + r * (NODE_W + ROUND_GAP) for r in range(total)]
    for r in range(total):
        cv.text((col_x[r] + NODE_W / 2, panel.y + PANEL_HEAD + 10), round_title(r, total, 0), 14, accent, anchor="mm")

    def node_state(r, j):
        """(name_a, name_b, winner, decided) with names resolved from fixtures or feeds."""
        fx = fixtures.get(r + 1, [])
        if j < len(fx):
            f = fx[j]
            return f["a"], f["b"], f["winner"]
        names = []
        for feed in rounds[r][j]["feeds"]:
            if feed[0] == "seed":
                names.append(entrants[feed[1]] if entrants else None)
            else:
                names.append(node_state(feed[1], feed[2])[2])
        return names[0], names[1], None

    def placeholder(r, j, side):
        feed = rounds[r][j]["feeds"][side]
        return f"Winner M{numbers[feed[1]] + feed[2] + 1}" if feed[0] == "match" else "TBD"

    # connectors first so boxes sit on top
    for r in range(1, total):
        for j, node in enumerate(rounds[r]):
            ny = node_y[(r, j)]
            nx = col_x[r]
            for side, feed in enumerate(node["feeds"]):
                if feed[0] == "seed":
                    fy = seed_y[feed[1]]
                    fx_right = col_x[0] + NODE_W
                    won = True
                else:
                    fy = node_y[(feed[1], feed[2])]
                    fx_right = col_x[feed[1]] + NODE_W
                    won = node_state(feed[1], feed[2])[2] is not None
                target_y = ny - 14 if side == 0 else ny + 14
                mid = nx - ROUND_GAP / 2
                cv.line([(fx_right, fy), (mid, fy), (mid, target_y), (nx, target_y)],
                        GREEN if won else LINE, 2)
    for k, feed_y in seed_y.items():
        name = entrants[k] if entrants else "TBD"
        draw_slot(cv, col_x[0], feed_y - SLOT_H / 2 + 2, NODE_W, name, "bye" if entrants else "tbd", tag="BYE")
    for r in range(total):
        for j in range(len(rounds[r])):
            a, b, winner = node_state(r, j)
            cy = node_y[(r, j)]
            x0, y0 = col_x[r], cy - SLOT_H
            cv.rect((x0 - 4, y0 - 4, x0 + NODE_W + 4, y0 + SLOT_H * 2 + 2), radius=9, fill=(4, 20, 33, 120),
                    outline=SLOT_EDGE if winner is None else (30, 130, 90), width=1)
            for side, name in enumerate((a, b)):
                if name is None:
                    draw_slot(cv, x0, y0 + side * SLOT_H, NODE_W, placeholder(r, j, side), "tbd")
                else:
                    kind = "normal" if winner is None else ("win" if winner == name else "lose")
                    draw_slot(cv, x0, y0 + side * SLOT_H, NODE_W, name, kind)
            cv.text((x0 + 2, y0 - 12), f"M{numbers[r] + j + 1}", 11, MUTED, anchor="lm")


def crown_cup(cv, cx, cy, color):
    cv.polygon([(cx - 15, cy - 16), (cx + 15, cy - 16), (cx + 11, cy + 2), (cx - 11, cy + 2)], color)
    cv.ellipse((cx - 26, cy - 14, cx - 11, cy + 1), outline=color, width=3)
    cv.ellipse((cx + 11, cy - 14, cx + 26, cy + 1), outline=color, width=3)
    cv.polygon([(cx - 3, cy + 2), (cx + 3, cy + 2), (cx + 4, cy + 12), (cx - 4, cy + 12)], color)
    cv.rect((cx - 12, cy + 12, cx + 12, cy + 18), radius=2, fill=color)


def draw_champion(cv, panel, name):
    x, y, w, h = panel.x, panel.y, panel.width, panel.height
    known = name is not None
    edge = GOLD if known else (110, 96, 60)
    cv.rect((x, y, x + w, y + h), radius=14, fill=(40, 34, 12, 140) if known else (14, 28, 40), outline=edge, width=3)
    crown_cup(cv, x + w / 2, y + 36, GOLD if known else (110, 96, 60))
    cv.text((x + w / 2, y + 72), "CHAMPION", 15, GOLD if known else DIM, anchor="mm")
    cv.text((x + w / 2, y + 90), panel.label.upper(), 11, MUTED, anchor="mm", max_width=w - 24)
    cv.text((x + w / 2, y + 116), name if known else "TO BE DECIDED", 22 if known else 15,
            WHITE if known else DIM, anchor="mm", max_width=w - 28, min_size=12)


def draw_entry(cv, panel):
    x, y, w, h = panel.x, panel.y, panel.width, panel.height
    cv.rect((x, y, x + w, y + h), radius=h / 2, fill=(0, 229, 255, 26), outline=CYAN, width=2)
    cv.text((x + w / 2, y + h / 2 - 8), panel.label[0], 22, WHITE, anchor="mm", max_width=w - 20)
    cv.text((x + w / 2, y + h / 2 + 14), panel.label[1], 12, CYAN, anchor="mm", max_width=w - 20)


def arrowhead(cv, x, y, color):
    cv.polygon([(x, y), (x - 12, y - 6), (x - 12, y + 6)], color)


def label_pill(cv, cx, cy, text, color):
    width = cv.text_width(text, 12) + 18
    cv.rect((cx - width / 2, cy - 11, cx + width / 2, cy + 11), radius=11, fill=(4, 20, 33, 235), outline=color, width=1)
    cv.text((cx, cy), text, 12, color, anchor="mm")


# -------------------------------------------------------------------- driver
def render_bracket(plan, brand=None, now=None):
    stages = plan["stages"]
    depth = stage_depths(plan)
    offsets = stage_offsets(plan)
    competitions = list(dict.fromkeys(s["competition"].casefold() for s in stages))
    accent = {c: ACCENTS[i % len(ACCENTS)] for i, c in enumerate(competitions)}
    max_depth = max(depth)
    champs = champions(plan)

    panels = []
    by_stage = {}
    for stage, d in zip(stages, depth):
        if stage["kind"] == "league":
            width, height, _, _ = measure_league(stage)
        else:
            width, height = measure_knockout(stage)
        panel = Panel(stage["kind"], d + 1, width, height, stage)
        panels.append(panel)
        by_stage[stage["id"]] = panel
    entries = []
    for stage in stages:
        source = stage["source"]
        if isinstance(source, list):
            continue
        label = (f"{stage['count']} TEAMS", "ALL TEAMS" if source == "all" else "SELECTED TEAMS")
        entry = Panel("entry", 0, 150, 64, stage, label)
        entries.append(entry)
    champion_panels = []
    champion_column = max_depth + 2
    for stage in champs:
        panel = Panel("champion", champion_column, 250, 140, stage, stage["competition"])
        champion_panels.append(panel)

    columns = {}
    for panel in panels + entries + champion_panels:
        columns.setdefault(panel.column, []).append(panel)
    column_width = {c: max(p.width for p in items) for c, items in columns.items()}

    # Edges between stage panels (and entry / champion pseudo panels).
    edges = []
    for stage in stages:
        source = stage["source"]
        panel = by_stage[stage["id"]]
        if isinstance(source, list):
            prev = stages[source[0] - 1]
            count = prev["qualifiers"] if source[1] == "qualified" else prev["count"] - prev["qualifiers"]
            ready = prev["qualified"] is not None
            edges.append({"src": by_stage[prev["id"]], "dst": panel, "label": f"{source[1].upper()} · {count}",
                          "color": GREEN if source[1] == "qualified" else RED, "solid": ready,
                          "final": source[1] == "qualified"})
    for entry in entries:
        edges.append({"src": entry, "dst": by_stage[entry.stage["id"]], "label": None, "color": CYAN, "solid": True,
                      "final": False})
    for panel in champion_panels:
        edges.append({"src": by_stage[panel.stage["id"]], "dst": panel, "label": "WINNER",
                      "color": GOLD, "solid": panel.stage["qualified"] is not None, "final": True})

    # Reserve a lane band above the panels for arrows that skip columns.
    skips = [e for e in edges if e["dst"].column - e["src"].column > 1]
    band = 24 + 18 * len(skips) if skips else 0

    xs = {}
    cursor = MARGIN
    for c in sorted(columns):
        xs[c] = cursor
        cursor += column_width[c] + GUTTER
    total_w = cursor - GUTTER + MARGIN

    top = HEADER_H + band
    heights = {}
    for c, items in columns.items():
        if c in (0, champion_column) and any(p.kind in ("entry", "champion") for p in items):
            continue
        heights[c] = sum(p.height for p in items) + PANEL_GAP * (len(items) - 1)
    content_h = max(heights.values())
    for c, items in columns.items():
        if c not in heights:
            continue
        y = top + (content_h - heights[c]) / 2
        for panel in sorted(items, key=lambda p: p.stage["id"]):
            panel.x = xs[c] + (column_width[c] - panel.width) / 2
            panel.y = y
            y += panel.height + PANEL_GAP
    for panel in panels:
        if panel.kind == "knockout":
            rounds, _, _, node_y = knockout_layout(panel.stage, panel)
            panel.out_y = node_y[(len(rounds) - 1, 0)]
    # Pseudo panels align with their stage panel.
    for entry in entries:
        target = by_stage[entry.stage["id"]]
        entry.x = xs[0]
        entry.y = target.y + target.height / 2 - entry.height / 2
    placed = []
    for panel in sorted(champion_panels, key=lambda p: by_stage[p.stage["id"]].y):
        source = by_stage[panel.stage["id"]]
        wanted = (source.out_y if source.out_y is not None else source.y + source.height / 2) - panel.height / 2
        if placed:
            wanted = max(wanted, placed[-1].y + placed[-1].height + PANEL_GAP)
        panel.x = xs[champion_column] + (column_width[champion_column] - panel.width) / 2
        panel.y = wanted
        placed.append(panel)
    bottom = max(p.y + p.height for p in panels + entries + champion_panels)
    total_h = int(bottom + FOOTER_H + 20)
    total_w = int(total_w)

    supersample = 2 if total_w * total_h <= SUPERSAMPLE_LIMIT else 1
    cv = Canvas(total_w, total_h, supersample)

    # Header.
    cv.rect((MARGIN, 10, total_w - MARGIN, HEADER_H - 24), radius=16, fill=(20, 31, 46))
    cv.line(((MARGIN + 24, HEADER_H - 24), (total_w - MARGIN - 24, HEADER_H - 24)), (53, 97, 115), width=1)
    brand_name = str(brand or "Googli Manager").upper()
    cv.text((MARGIN + 24, 39), plan["name"], 40, WHITE, max_width=total_w - MARGIN * 2 - 360, min_size=22)
    fixtures_total = sum(planner.fixture_count(s) for s in stages)
    recorded = sum(f["winner"] is not None for s in stages for f in s["fixtures"])
    cv.text((MARGIN + 24, 96), f"{len(plan['teams'])} teams  ·  {len(stages)} stage{'s' if len(stages) != 1 else ''}"
                          f"  ·  {recorded}/{fixtures_total} matches played", 17, MUTED, max_width=total_w - MARGIN * 2)
    cv.text((total_w - MARGIN - 24, 52), "TOURNAMENT BRACKET", 17, WHITE, anchor="ra")
    cv.text((total_w - MARGIN - 24, 78), "LIVE PROGRESSION", 13, CYAN, anchor="ra")

    # Edges below panels. First give every arrow its own lane in each gutter it uses.
    lanes = {}
    def reserve(gutter, key):
        lanes.setdefault(gutter, [])
        if key not in lanes[gutter]:
            lanes[gutter].append(key)
    for e in edges:
        reserve(e["src"].column, id(e))
        if e["dst"].column - e["src"].column > 1:
            reserve(e["dst"].column - 1, id(e))

    def lane_x(gutter, key):
        left = xs[gutter] + column_width[gutter]
        slots = len(lanes[gutter])
        return left + 26 + (lanes[gutter].index(key) + 0.5) * (GUTTER - 52) / slots

    ports_out, ports_in = {}, {}
    for e in edges:
        ports_out.setdefault(id(e["src"]), []).append(e)
        ports_in.setdefault(id(e["dst"]), []).append(e)
    for group in list(ports_out.values()) + list(ports_in.values()):
        group.sort(key=lambda e: (e["dst"].y, e["src"].y, e["label"] or ""))
    skip_index = {id(e): i for i, e in enumerate(skips)}
    arrows = []
    for e in edges:
        src, dst = e["src"], e["dst"]
        outs, ins = ports_out[id(src)], ports_in[id(dst)]
        if e["final"] and src.out_y is not None:
            sy = src.out_y
        else:
            sy = src.y + src.height * (outs.index(e) + 1) / (len(outs) + 1)
        ty = dst.y + dst.height * (ins.index(e) + 1) / (len(ins) + 1)
        sx, tx = src.x + src.width, dst.x
        first = lane_x(src.column, id(e))
        pts = [(sx, sy), (first, sy)]
        label_at = ((sx + first) / 2, sy - 16)
        if dst.column - src.column > 1:
            band_y = HEADER_H + 12 + 18 * skip_index[id(e)]
            second = lane_x(dst.column - 1, id(e))
            pts += [(first, band_y), (second, band_y), (second, ty)]
            label_at = ((first + second) / 2, band_y)
        else:
            pts += [(first, ty)]
        pts += [(tx - 12, ty)]
        arrows.append((e, pts, (tx, ty), label_at))
    for e, pts, (tx, ty), label_at in arrows:
        cv.line(pts, e["color"], 3, dashed=not e["solid"])
        arrowhead(cv, tx, ty, e["color"])
    # Panels.
    for panel in panels:
        colour = accent[panel.stage["competition"].casefold()]
        if panel.kind == "league":
            draw_league(cv, panel, colour, plan)
        else:
            draw_knockout(cv, panel, colour, plan, offsets[panel.stage["id"] - 1])
    for entry in entries:
        draw_entry(cv, entry)
    for panel in champion_panels:
        stage = panel.stage
        draw_champion(cv, panel, stage["qualified"][0] if stage["qualified"] else None)
    for e, pts, _, label_at in arrows:
        if e["label"]:
            label_pill(cv, label_at[0], label_at[1], e["label"], e["color"])

    # Footer legend.
    fy = total_h - FOOTER_H / 2 - 6
    x = MARGIN
    for color, text in ((GREEN, "Qualified / match winner"), (RED, "Eliminated"), (CYAN, "Live stage"),
                        (GOLD, "Champion")):
        cv.rect((x, fy - 7, x + 14, fy + 7), radius=4, fill=color)
        cv.text((x + 22, fy), text, 14, MUTED, anchor="lm")
        x += 22 + cv.text_width(text, 14) + 34
    stamp = (now or datetime.now(ZoneInfo("Asia/Kolkata"))).strftime("%d %b %Y · %H:%M IST")
    cv.text((total_w - MARGIN, fy), f"Updated {stamp}  ·  {brand_name}", 13, DIM, anchor="rm")

    output = BytesIO()
    image = framed(cv.finish(), "TOURNAMENT BRACKET", brand, CYAN)
    image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    image.save(output, format="PNG", compress_level=4)
    output.seek(0)
    return output
