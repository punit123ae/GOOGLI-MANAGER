"""Googli Manager collectible portraits. Inputs are prepared by the command."""

from PIL import Image, ImageChops, ImageDraw, ImageOps

from cogs.rendering import premium_image as art, teaminfo_image as ti
from cogs.statistics.player_ratings import label as rating_label

W, H = 960, 1280
INK = (12, 19, 34)


def _portrait(image, photo, name, accent):
    x, y, width, height = 236, 112, 653, 652
    source = ti._open(photo)
    if source is None:
        art.avatar(image, (584, 427), 404, name, accent)
        return
    crop = ImageOps.fit(source, (width, height), centering=(.5, .40)).convert("RGB")
    grade = ImageOps.colorize(crop.convert("L"), INK, art.mix(accent, art.WHITE, .58))
    crop = Image.blend(crop, grade, .27)
    ramp = Image.linear_gradient("L")
    horizontal = ramp.rotate(90, expand=True).resize(crop.size).point(
        lambda v: round(255 * max(0., min(1., v / 76, (255 - v) / 23)) ** 1.25))
    vertical = ramp.resize(crop.size).point(
        lambda v: round(255 * max(0., min(1., v / 25, (255 - v) / 60))))
    image.paste(crop, (x, y), ImageChops.multiply(horizontal, vertical))


def _skills(draw, ratings, fielding, y):
    rows = [("BATTING", ratings.batting, art.BAT), ("BOWLING", ratings.bowling, art.BOWL)]
    if fielding:
        rows.append(("FIELDING", ratings.fielding, art.FIELD))
    width = 808 / len(rows)
    for i, (name, value, color) in enumerate(rows):
        x = 76 + width * i
        art.caption(draw, (x, y), name, 25, art.mix(color, art.WHITE, .22))
        art.put(draw, (x - 2, y + 44), rating_label(value), 77, art.WHITE, face="heavy")
        draw.rounded_rectangle((x, y + 117, x + width - 36, y + 123), radius=3, fill=(52, 65, 87))
        if value:
            draw.rounded_rectangle((x, y + 117, x + (width - 36) * value / 100, y + 123),
                                   radius=3, fill=color)


def render(*, name, team_name, team_color, team_logo, avatar, competition,
           ratings, totals, caught, dropped, fielding_enabled):
    """A club portrait with a left-aligned rating and a compact performance strip."""
    accent = ti._visible_accent(team_color or art.SLATE)
    tint = ti._backdrop_color(team_color or art.SLATE)
    image = art.gradient((W, H), [art.mix(INK, tint, .18), (7, 12, 23), (10, 16, 29)])
    box = (28, 64, 904, 1180)
    size = box[2:]
    edge = art.gradient(size, [art.mix(INK, accent, .66), (33, 48, 71), art.mix(INK, accent, .40)])
    face = art.gradient(size, [art.mix(INK, tint, .42), art.mix(INK, tint, .18), (13, 20, 36)])
    art.spot(face, (size[0] * 3 // 4, 210), (size[0], 860), art.mix(INK, tint, .68), .81)
    edge.paste(face, (0, 0), art.rounded(size, 36, 2))
    art.place_surface(image, box, edge, radius=38)
    art.header(image, "PLAYER CARD", None, accent)
    _portrait(image, avatar, name, accent)

    d = ImageDraw.Draw(image)
    art.caption(d, (75, 150), "OVERALL", 25, art.mix(accent, art.WHITE, .36))
    art.put(d, (66, 197), rating_label(ratings.overall), 144, art.WHITE, face="heavy", width=275, minimum=76)
    d.line((76, 320, 250, 320), fill=art.mix(INK, accent, .58), width=2)
    role = ratings.role if ratings.overall is not None else "NO RATING YET"
    art.caption(d, (76, 351), role, 25, art.mix(accent, art.WHITE, .46), width=240)
    art.caption(d, (76, 674), competition, 26, art.mix(accent, art.WHITE, .47), width=780)
    art.put(d, (70, 726), name, 69, art.WHITE, face="heavy", width=804, minimum=35)
    art.caption(d, (76, 817), team_name or "No registered team", 32, art.MUTED, width=695)
    if team_logo:
        art.avatar(image, (850, 830), 78, team_name, accent, team_logo, team=True)
    d.line((76, 896, 884, 896), fill=art.mix(INK, accent, .42))
    _skills(d, ratings, fielding_enabled, 928)

    stats = [("MATCHES", totals["matches"]), ("RUNS", totals["runs"]), ("WICKETS", totals["wickets"])]
    if fielding_enabled:
        stats.append(("CATCHES", caught if caught + dropped else "—"))
    for i, (label, value) in enumerate(stats):
        x = 76 + i * 812 / len(stats)
        art.put(d, (x, 1104), value, 38, art.WHITE, face="heavy")
        art.caption(d, (x, 1151), label, 20, art.MUTED)
    return art.png(image, compress_level=3)
