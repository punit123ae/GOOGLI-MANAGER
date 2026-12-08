from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Optional

import discord
from discord.ext import commands

from .utility import owner_or_whitelisted
from PIL import Image, ImageDraw, ImageFont, ImageOps

# Put mvp.py and mvp_background.png in the same cogs folder.
BACKGROUND_PATH = Path(__file__).with_name("mvp_background.png")

# Coordinates are designed for the supplied 1024 x 1536 Kashmir Titans banner.
# Coordinates for the updated tropical MVP background (1024 x 1536).
NAME_BOX = (165, 830, 860, 930)
AVATAR_BOX = (305, 416, 719, 825)
# Values sit on the template's dotted underline in each information box.
VALUE_BOXES = {
    # x1, y1, x2, underline_y. The last coordinate is the actual dotted-line
    # height, NOT the bottom edge of the coloured panel. Text bottoms align here.
    # These values are for the 1024 x 1536 mvp_background.png template.
    "runs": (105, 1065, 455, 1127),
    "wickets": (585, 1065, 925, 1127),
    "against": (95, 1256, 450, 1318),
    "awarded for": (595, 1256, 935, 1318),
}


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # Put Bangers-Regular.ttf beside mvp.py or inside cogs/fonts/ to use the requested font.
    # Bangers is a display font, so its italic appearance is built in; do not slant it again.
    candidates = [
        Path(__file__).with_name("Bangers-Regular.ttf"),
        Path(__file__).with_name("fonts") / "Bangers-Regular.ttf",
        Path(__file__).with_name("fonts") / "Bangers.ttf",
    ]
    # Readable fallbacks only if the Bangers font file has not been installed yet.
    candidates += [
        Path(r"C:\Windows\Fonts\arialbd.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/fonts-go/Go-Bold.ttf"),
    ]
    for path in candidates:
        try:
            return ImageFont.truetype(str(path), size=size)
        except OSError:
            continue
    # Avoid Pillow's tiny bitmap default font, which ignores the requested pixel size.
    raise RuntimeError("No scalable font found. Add Bangers-Regular.ttf beside mvp.py.")

def _fit_font(draw: ImageDraw.ImageDraw, text: str, max_width: int, max_height: int,
              start_size: int, minimum: int = 16) -> ImageFont.ImageFont:
    for size in range(start_size, minimum - 1, -1):
        font = _font(size)
        box = draw.textbbox((0, 0), text, font=font, stroke_width=1)
        if box[2] - box[0] <= max_width and box[3] - box[1] <= max_height:
            return font
    return _font(minimum)


def _draw_centered(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str,
                   color: tuple[int, int, int], start_size: int, min_size: int = 16, bold: bool = True,
                   bottom_padding: int = 0) -> None:
    x1, y1, x2, baseline_y = box
    max_width = x2 - x1 - 14
    max_height = baseline_y - y1 - 2
    chosen = None
    bbox = (0, 0, 0, 0)
    for size in range(start_size, min_size - 1, -1):
        candidate = _font(size, bold=bold)
        candidate_bbox = draw.textbbox((0, 0), text, font=candidate)
        if (candidate_bbox[2] - candidate_bbox[0] <= max_width
                and candidate_bbox[3] - candidate_bbox[1] <= max_height):
            chosen, bbox = candidate, candidate_bbox
            break
    if chosen is None:
        chosen = _font(min_size, bold=bold)
        bbox = draw.textbbox((0, 0), text, font=chosen)

    # Center horizontally and align the visible bottom of the letters to the dotted line.
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = x1 + ((x2 - x1) - w) / 2 - bbox[0]
    y = baseline_y - bottom_padding - h - bbox[1]

    # Small, crisp black shadow plus a very thin black edge for strong readability.
    draw.text((round(x + 2), round(y + 2)), text, font=chosen, fill=(0, 0, 0, 235))
    draw.text((round(x), round(y)), text, font=chosen, fill=(*color, 255), stroke_width=1,
              stroke_fill=(0, 0, 0, 190))

def _avatar_from_member(member: Optional[discord.Member], size: tuple[int, int]) -> Optional[Image.Image]:
    if member is None:
        return None
    try:
        with io.BytesIO() as buffer:
            # Prefer the user's actual Discord avatar; display_avatar also handles defaults.
            # The URL is fetched asynchronously before this helper is called.
            pass
        return None
    except Exception:
        return None


class MVP(commands.Cog):
    """Owner-only interactive MVP banner generator."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _ask(self, ctx: commands.Context, prompt: str) -> Optional[str]:
        await ctx.send(prompt + "\n*Type `cancel` to stop.*")

        def check(message: discord.Message) -> bool:
            return message.author.id == ctx.author.id and message.channel.id == ctx.channel.id

        try:
            message = await self.bot.wait_for("message", check=check, timeout=120)
        except TimeoutError:
            await ctx.send("MVP setup timed out. Run `+setmvp` again.")
            return None
        answer = message.content.strip()
        if answer.lower() == "cancel":
            await ctx.send("MVP setup cancelled.")
            return None
        if not answer:
            await ctx.send("That answer can't be empty. Run `+setmvp` again.")
            return None
        return answer

    def _find_member(self, guild: Optional[discord.Guild], value: str) -> Optional[discord.Member]:
        if guild is None:
            return None
        match = re.fullmatch(r"<@!?([0-9]+)>", value)
        if match:
            return guild.get_member(int(match.group(1)))
        if value.isdigit():
            member = guild.get_member(int(value))
            if member:
                return member
        lowered = value.casefold().lstrip("@")
        for member in guild.members:
            if member.name.casefold() == lowered or member.display_name.casefold() == lowered:
                return member
        return None

    async def _make_banner(self, name: str, values: dict[str, str], member: Optional[discord.Member], custom_avatar: Optional[bytes] = None, *, brand_name=None) -> io.BytesIO:
        if not BACKGROUND_PATH.exists():
            raise FileNotFoundError(f"Background image not found: {BACKGROUND_PATH}")

        image = Image.open(BACKGROUND_PATH).convert("RGBA")
        draw = ImageDraw.Draw(image, "RGBA")
        from .brand import legacy_artwork
        if not legacy_artwork(brand_name):
            name_text=(brand_name or "Tournament").upper()
            draw.rounded_rectangle((155,62,876,390),radius=22,fill=(30,125,182,255))
            title_font=_fit_font(draw,name_text,680,140,92,16)
            draw.text((512,170),name_text,font=title_font,fill=(255,255,255),anchor="mm",stroke_width=1)
            draw.text((512,301),"MVP",font=_font(112),fill=(255,224,72),anchor="mm")
            draw.rectangle((355,1400,670,1440),fill=(151,224,225,255))
            footer_font=_fit_font(draw,name_text,300,35,29,10)
            draw.text((512,1420),name_text,font=footer_font,fill=(0,80,145),anchor="mm")

        # Keep only the player name in the blue strip; no playing-for text is drawn here.
        _draw_centered(draw, NAME_BOX, name, (255, 255, 255), 70, 35, bottom_padding=2)

        # Prefer the image sent in the final prompt; otherwise use the matched Discord member avatar.
        if custom_avatar is not None or member is not None:
            try:
                avatar_bytes = custom_avatar
                if avatar_bytes is None and member is not None:
                    avatar_bytes = await member.display_avatar.replace(size=256, static_format="png").read()
                avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
                x1, y1, x2, y2 = AVATAR_BOX
                target_size = (x2 - x1, y2 - y1)
                avatar = ImageOps.fit(avatar, target_size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.35))
                mask = Image.new("L", target_size, 0)
                mask_draw = ImageDraw.Draw(mask)
                mask_draw.rounded_rectangle((0, 0, target_size[0] - 1, target_size[1] - 1), radius=28, fill=255)
                image.alpha_composite(Image.composite(avatar, Image.new("RGBA", target_size, (0, 0, 0, 0)), mask), (x1, y1))
                draw = ImageDraw.Draw(image, "RGBA")
                draw.rounded_rectangle((x1, y1, x2, y2), radius=28, outline=(255, 255, 255, 245), width=5)
            except Exception:
                # Keep the template's built-in silhouette if the avatar cannot be fetched.
                pass

        # Bangers sizes requested for this template. Long values automatically shrink
        # to fit the real panel width and height without spilling into the borders.
        value_sizes = {
            "runs": 58,
            "wickets": 56,
            "against": 46,
            "awarded for": 44,
        }
        # Match the text colour to each panel: batting blue, bowling red, opponent orange,
        # and award green. Text is bottom-aligned so the lettering meets the dotted rule.
        value_colors = {
            "runs": (0, 105, 215),       # vivid blue
            "wickets": (225, 18, 80),    # strong red/pink
            "against": (222, 112, 0),    # orange
            "awarded for": (0, 145, 65), # green
        }
        for key in ("runs", "wickets", "against", "awarded for"):
            _draw_centered(
                draw, VALUE_BOXES[key], values[key], value_colors[key],
                value_sizes[key], 20, bottom_padding=0
            )

        output = io.BytesIO()
        image.save(output, format="PNG", optimize=False, compress_level=3)
        output.seek(0)
        return output

    @commands.command(name="setmvp")
    @commands.guild_only()
    async def set_mvp(self, ctx: commands.Context) -> None:
        if not await owner_or_whitelisted(ctx, app_owner=True):
            await ctx.send("Only the bot owner or a role whitelisted for this command can use it.")
            return

        name = await self._ask(ctx, "**MVP setup — 1/5**\nEnter the player name (or mention a Discord member):")
        if name is None:
            return

        fields = [
            ("runs", "**MVP setup — 2/5**\nEnter the player's runs:"),
            ("wickets", "**MVP setup — 3/5**\nEnter the player's wickets:"),
            ("against", "**MVP setup — 4/5**\nEnter the team/player they played against:"),
            ("awarded for", "**MVP setup — 5/5**\nEnter what they were awarded for:"),
        ]
        values: dict[str, str] = {}
        for key, prompt in fields:
            answer = await self._ask(ctx, prompt)
            if answer is None:
                return
            values[key] = answer

        await ctx.send("**MVP setup — 6/6**\nUpload the avatar image you want to use as an attachment, or type `skip` to use the matched Discord member's avatar/default silhouette.\n*Type `cancel` to stop.*")
        def avatar_check(message: discord.Message) -> bool:
            return message.author.id == ctx.author.id and message.channel.id == ctx.channel.id and (bool(message.attachments) or message.content.strip().lower() in {"skip", "cancel"})
        try:
            avatar_message = await self.bot.wait_for("message", check=avatar_check, timeout=120)
        except TimeoutError:
            await ctx.send("MVP setup timed out. Run `+setmvp` again.")
            return
        if avatar_message.content.strip().lower() == "cancel":
            await ctx.send("MVP setup cancelled.")
            return
        custom_avatar = None
        if avatar_message.content.strip().lower() != "skip":
            attachment = next((a for a in avatar_message.attachments if a.content_type and a.content_type.startswith("image/")), None)
            if attachment is None:
                await ctx.send("Please upload an image attachment. Run `+setmvp` again.")
                return
            try:
                custom_avatar = await attachment.read()
                Image.open(io.BytesIO(custom_avatar)).verify()
            except Exception:
                await ctx.send("That avatar file could not be opened as an image. Run `+setmvp` again.")
                return

        member = self._find_member(ctx.guild, name)
        display_name = member.name if member is not None else name
        try:
            from .brand import display_brand
            banner = await self._make_banner(display_name, values, member, custom_avatar, brand_name=display_brand(ctx.guild))
        except FileNotFoundError as exc:
            await ctx.send(f"Couldn't find the MVP background. Put `mvp_background.png` beside `mvp.py` in the `cogs` folder.\n`{exc}`")
            return
        except Exception as exc:
            await ctx.send(f"Couldn't generate the MVP image: `{type(exc).__name__}: {exc}`")
            return

        # Final response contains only the generated image attachment.
        await ctx.send(file=discord.File(banner, filename="mvp.png"))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MVP(bot))
