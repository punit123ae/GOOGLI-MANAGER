"""Googli Manager player auction: fully automatic, bid by button, `+b` or by typing a number.

Rules, storage and maths: cogs/auctioncore.py   •   Picture cards: cogs/auction_image.py
This file is the Discord layer: commands, the live lot message with buttons, and the loop that runs the auction by itself.
"""
import asyncio
import io
import logging
import re
import sqlite3
import time
from pathlib import Path

import discord
from discord.ext import commands

from cogs.utility import owner_or_whitelisted, is_bot_owner_id
from .auctioncore import OPTIONS, MONEY_OPTIONS, Engine, amount, looks_like_bid, money, short

log = logging.getLogger(__name__)
DB = Path(__file__).resolve().parent.parent / "auction.db"
GOLD, GREEN, RED, BLUE = 0xFFCE5A, 0x3EE0AC, 0xFF6470, 0x64B9FF
HELP = (
    "**Set up**\n"
    "`+auction create <name> [purse] [base] [increment] [squad]`\n"
    "`+settings` explains every setting • `+setbaseprice` `+setincrement` `+setpurse` `+setautosell` `+setautonext` `+setfirstbid` `+setsquadsize` `+setminsquad` `+setrounds` `+setrtm` • `+auction currency Name | Symbol`\n"
    "`+auction team create <name>` • `team bulk` (`Team | @captain` per line) • `team captain <team> <member>`\n"
    "`+add <@member or name>` puts players in the queue (`+add @a @b` or `+add Name1, Name2`)\n"
    "`+setsoldlogs #ch` • `+setunsoldlogs` • `+setpurselogs` • `+setsquadlogs` • `+setsummarylogs` • `+setqueuelogs` • `+setbidlogs` (each takes `#channel`, `off` or `reset`; sold/unsold post a new message per player, the rest edit one message)\n"
    "`+setsoldlogs` family also has `+sethotlogs` (most contested players and biggest buys)\n"
    "`+auction display image|embed` • `+auction theme 1|2|3` • `+auction bidding buttons|cmd|numbers|all` • `+auction how` • `+auction check`\n"
    "`+auction rename <name>` • `+auction reset` (asks to confirm) • `+brandname <text>` changes the name printed on pictures\n"
    "`+auction team color <team> #hex` • `+auction team logo <team>` (attach image) • `+auction photo <player>` (attach image)\n\n"
    "**Queue**: `+queue` see it • `+add` • `+remove <player>` • `+first <player>` • `+shuffle` • `+now` player on the block\n\n"
    "**Run**: `+auction start` starts a session in your saved server auction. The server auction stays available after a session ends. Every bid and each player result is a new message; one countdown message edits itself and live log boards update automatically. Use `+auction sessions` to view sessions.\n"
    "`pause` `resume` `skip` `sold [team]` `unsold` `next <player>` `undo` `undobid` `reauction` `end`\n\n"
    "**Bid** (captains): the buttons, `+b` (next step) / `+b 300` / `+b 2.5m`, or just type `300` in the channel.\n\n"
    "**Look**: `status` `teams` `squad [team]` `purse [team]` `players [status]` `history [player]` `top` `export`"
)


class BidView(discord.ui.View):
    """Persistent buttons under the live lot message. Handlers look the auction up by server, so they survive restarts."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Bid", style=discord.ButtonStyle.success, custom_id="auc:bid")
    async def bid(self, interaction: discord.Interaction, button):
        await self.cog.button_bid(interaction, None)

    @discord.ui.button(label="Custom bid", style=discord.ButtonStyle.primary, custom_id="auc:custom")
    async def custom(self, interaction: discord.Interaction, button):
        await interaction.response.send_modal(CustomBid(self.cog))

    @discord.ui.button(label="My purse", style=discord.ButtonStyle.secondary, custom_id="auc:purse")
    async def purse(self, interaction: discord.Interaction, button):
        await self.cog.button_purse(interaction)

    @discord.ui.button(label="Teams", style=discord.ButtonStyle.secondary, custom_id="auc:teams")
    async def teams(self, interaction: discord.Interaction, button):
        await self.cog.button_teams(interaction)


class ConfirmReset(discord.ui.View):
    """Two buttons; only the person who asked can answer."""

    def __init__(self, owner_id):
        super().__init__(timeout=30)
        self.owner_id = owner_id
        self.confirmed = False
        self.answered = False

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Only the person who ran the command can answer.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Yes, reset everything", style=discord.ButtonStyle.danger)
    async def yes(self, interaction, button):
        self.confirmed = self.answered = True
        await interaction.response.defer()
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def no(self, interaction, button):
        self.answered = True
        await interaction.response.defer()
        self.stop()


class CustomBid(discord.ui.Modal, title="Place a bid"):
    value = discord.ui.TextInput(label="Amount (100, 2.5m, 300k)", placeholder="Leave empty for the next step", required=False, max_length=20)

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.button_bid(interaction, str(self.value.value or "").strip() or None)


class RtmView(discord.ui.View):
    def __init__(self, captain_id):
        super().__init__(timeout=25)
        self.captain_id = captain_id
        self.choice = None

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.captain_id:
            await interaction.response.send_message("Only that team's captain can answer.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Use RTM", style=discord.ButtonStyle.success)
    async def yes(self, interaction: discord.Interaction, button):
        self.choice = True
        await interaction.response.defer()
        self.stop()

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button):
        self.choice = False
        await interaction.response.defer()
        self.stop()


class Auction(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = sqlite3.connect(DB, timeout=10, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.eng = Engine(self.db)
        self.loops, self.events, self.board_task, self.rtm_pending = {}, {}, {}, set()
        self.warned, self.notices, self.board_sig = {}, {}, {}

    # ================================================================================================ plumbing
    async def cog_load(self):
        self.bot.add_view(BidView(self))
        self.bot.loop.create_task(self._restore())

    def cog_unload(self):
        for t in list(self.loops.values()) + list(self.board_task.values()):
            t.cancel()
        self.db.close()

    async def _restore(self):
        await self.bot.wait_until_ready()
        for r in self.db.execute("SELECT id,current_player,auto_next FROM auctions WHERE status='live'").fetchall():
            if r["current_player"] or r["auto_next"]:
                self._ensure(r["id"], 3)

    def _event(self, aid):
        return self.events.setdefault(aid, asyncio.Event())

    def _wake(self, aid):
        self._event(aid).set()

    def _ensure(self, aid, initial=0):
        task = self.loops.get(aid)
        if task and not task.done():
            self._wake(aid)
            return
        self.loops[aid] = self.bot.loop.create_task(self._run(aid, initial))

    async def staff(self, ctx):
        return is_bot_owner_id(self.bot, ctx.author.id) or await owner_or_whitelisted(ctx, "auction")

    async def need_staff(self, ctx):
        if not ctx.guild:
            return False
        if await self.staff(ctx):
            return True
        await ctx.send("Auction staff permission required.")
        return False

    def active(self, ctx):
        # Keep one server auction available after individual sessions finish.
        return self.eng.latest(ctx.guild.id) if ctx.guild else None

    @staticmethod
    def currency_label(a):
        return (a["currency_symbol"] or "").strip() or (a["currency_name"] or "HCG").strip()

    def money(self, a, value):
        value = f"{int(value or 0):,}"
        symbol = (a["currency_symbol"] or "").strip()
        name = (a["currency_name"] or "HCG").strip()
        if symbol and not symbol.isalnum():
            return f"{symbol}{value}"
        return f"{value} {symbol or name}"

    def short_money(self, a, value):
        symbol = (a["currency_symbol"] or "").strip()
        name = (a["currency_name"] or "HCG").strip()
        text = short(value)
        if symbol and not symbol.isalnum():
            return f"{symbol}{text}"
        return f"{text} {symbol or name}"

    async def channel_of(self, a):
        cid = a["view_channel"]
        if not cid:
            return None
        ch = self.bot.get_channel(cid)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(cid)
            except discord.HTTPException:
                return None
        return ch

    async def avatar_bytes(self, guild_id, user_id):
        if not user_id:
            return None
        try:
            guild = self.bot.get_guild(guild_id)
            member = guild.get_member(user_id) if guild else None
            if member is None and guild:
                member = await guild.fetch_member(user_id)
            return await member.display_avatar.with_size(256).read() if member else None
        except Exception:
            return None

    def guild_name(self, guild_id):
        g = self.bot.get_guild(guild_id)
        return g.name if g else None

    async def render(self, fn, data):
        from . import auction_image, brand

        def run():
            brand.use(data.get("guild_id"), data.get("guild"))
            return getattr(auction_image, fn)(data)
        return await asyncio.to_thread(run)

    @staticmethod
    def team_rgb(t):
        """A team's colour as an (r, g, b) tuple, or None."""
        try:
            raw = (t["color"] or "").lstrip("#")
            return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)) if len(raw) == 6 else None
        except (ValueError, TypeError, KeyError, IndexError):
            return None

    @staticmethod
    async def read_image(ctx, arg=""):
        """Image bytes from an attachment or a link, shrunk to a small PNG. Returns (bytes, error)."""
        from PIL import Image
        raw = None
        if ctx.message.attachments:
            att = ctx.message.attachments[0]
            if att.size > 8_000_000:
                return None, "That image is too large (8 MB max)."
            raw = await att.read()
        elif arg.startswith(("http://", "https://")):
            import aiohttp
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                    async with session.get(arg) as resp:
                        if resp.status != 200:
                            return None, "Could not download that link."
                        raw = await resp.content.read(8_000_001)
            except Exception:
                return None, "Could not download that link."
            if len(raw) > 8_000_000:
                return None, "That image is too large (8 MB max)."
        if not raw:
            return None, "Attach an image or give a direct image link."
        try:
            img = Image.open(io.BytesIO(raw)).convert("RGBA")
            img.thumbnail((512, 512))
            out = io.BytesIO()
            img.save(out, format="PNG")
            return out.getvalue(), None
        except Exception:
            return None, "That file is not a picture I can read."

    @staticmethod
    def png(data, name):
        return discord.File(io.BytesIO(data), filename=name)

    # ================================================================================================ data for cards
    def team_rows(self, a):
        return [{"name": t["name"], "remaining": self.eng.remaining(t), "purse": t["purse"], "count": self.eng.count(a["id"], t["id"]), "max": a["max_squad"]} for t in self.eng.teams(a["id"])]

    @staticmethod
    def methods_text(a):
        parts = []
        if a["allow_btn"]:
            parts.append("Press the Bid button")
        if a["allow_cmd"]:
            parts.append("+b or +b <amount>")
        if a["allow_num"]:
            parts.append("type a number")
        return "  |  ".join(parts) if parts else "Bidding is closed"

    async def lot_card(self, a, p):
        n, total = self.eng.lot_number(a["id"], p)
        leader = self.eng.team_by_id(a["current_team"]) if a["current_team"] else None
        data = {"auction": a["name"], "guild_id": a["guild_id"], "theme": a["theme"] or 1, "currency_display": self.currency_label(a), "name": p["name"], "category": "", "pos": p["pos"], "base": p["base"], "prev_team": p["prev_team"],
                "lot": n, "total": total, "round": a["round"], "rounds": a["rounds"], "avatar": p["photo"] or await self.avatar_bytes(a["guild_id"], p["user_id"]),
                "upcoming": [{"name": r["name"], "base": r["base"]} for r in self.eng.upcoming(a["id"], 5)], "teams": self.team_rows(a), "guild": self.guild_name(a["guild_id"]),
                "bid": a["current_bid"] if a["current_team"] else 0, "leader": leader["name"] if leader else None, "leader_color": self.team_rgb(leader) if leader else None, "leader_logo": leader["logo"] if leader else None, "next_bid": self.eng.min_bid(a, p),
                "recent": [{"team": r["team"], "amount": r["amount"]} for r in self.eng.bids_for(a["id"], p["id"], 3)], "methods": self.methods_text(a)}
        return await self.render("render_lot", data)

    async def result_card(self, a, p, team=None, rtm=False):
        data = {"auction": a["name"], "guild_id": a["guild_id"], "theme": a["theme"] or 1, "currency_display": self.currency_label(a), "name": p["name"], "category": "", "base": p["base"], "bids": p["bids"], "rtm": rtm,
                "status": "sold" if team else "unsold", "avatar": p["photo"] or await self.avatar_bytes(a["guild_id"], p["user_id"]), "guild": self.guild_name(a["guild_id"])}
        if team:
            t = self.eng.team_by_id(team)
            data.update(team_color=self.team_rgb(t), team_logo=t["logo"], team=t["name"], price=p["price"], left=self.eng.remaining(t), count=self.eng.count(a["id"], t["id"]), max=a["max_squad"])
        return await self.render("render_result", data)

    def summary_data(self, aid, final=False):
        s = self.eng.summary(aid)
        a = s["auction"]
        teams = [{"name": t["name"], "count": t["count"], "spent": t["spent"], "remaining": t["remaining"], "purse": t["purse"], "max": a["max_squad"]} for t in s["teams"]]
        top = [{"name": r["name"], "team": r["team"], "price": r["price"], "base": r["base"]} for r in s["top"]]
        return {"auction": a["name"], "guild_id": a["guild_id"], "theme": a["theme"] or 1, "currency_display": self.currency_label(a), "teams": teams, "top": top, "sold": s["sold"], "unsold": s["unsold"], "retained": s["retained"], "total": s["total"], "avg": s["avg"],
                "war": s["war"], "multiple": s["multiple"], "left": s["left"], "final": final, "guild": self.guild_name(a["guild_id"])}

    def squad_data(self, a, t):
        squad = self.eng.squad(a["id"], t["id"])
        member = self.bot.get_guild(a["guild_id"]).get_member(t["captain"]) if t["captain"] and self.bot.get_guild(a["guild_id"]) else None
        return {"auction": a["name"], "guild_id": a["guild_id"], "theme": a["theme"] or 1, "currency_display": self.currency_label(a), "team": t["name"], "captain": member.name if member else "not set", "purse": t["purse"], "spent": t["spent"],
                "remaining": self.eng.remaining(t), "count": len(squad), "max": a["max_squad"], "rtm": t["rtm"] or 0,
                "players": [{"name": p["name"], "category": "", "price": p["price"], "retained": bool(p["retained"])} for p in squad],
                "categories": {}, "team_color": self.team_rgb(t), "guild": self.guild_name(a["guild_id"])}

    def summary_embed(self, aid):
        a = self.eng.get(aid)
        d = self.summary_data(aid)
        e = discord.Embed(title=f"🏆 {d['auction']}", color=GOLD, description=f"{d['sold']} sold • {d['unsold']} unsold • {self.short_money(a, d['total'])} spent • average {self.short_money(a, d['avg'])}")
        e.add_field(name="Teams by spend", value="\n".join(f"**{t['name']}** — {self.short_money(a, t['spent'])} spent • {self.short_money(a, t['remaining'])} left • {t['count']}/{t['max']}" for t in d["teams"][:15]) or "—", inline=False)
        if d["top"]:
            e.add_field(name="Top buys", value="\n".join(f"{i}. **{r['name']}** → {r['team']} — {self.short_money(a, r['price'])}" for i, r in enumerate(d["top"], 1)), inline=False)
        return e

    def squad_embed(self, a, t):
        d = self.squad_data(a, t)
        e = discord.Embed(title=f"{d['team']} — {d['count']}/{d['max']} players", color=BLUE,
                          description="\n".join(f"{i}. **{p['name']}** {'(retained) ' if p['retained'] else ''}— {self.short_money(a, p['price'])}" for i, p in enumerate(d["players"], 1)) or "No players bought yet.")
        e.set_footer(text=f"Captain {d['captain']} • spent {self.short_money(a, d['spent'])} • {self.short_money(a, d['remaining'])} left of {self.short_money(a, d['purse'])} • RTM {d['rtm']}")
        return e

    def how_embed(self, a):
        on = {"btn": bool(a["allow_btn"]), "cmd": bool(a["allow_cmd"]), "num": bool(a["allow_num"])}
        mark = lambda k: "✅" if on[k] else "🚫"
        step = self.money(a, a["increment"])
        e = discord.Embed(title=f"🔨 How the {a['name']} auction works", color=GOLD)
        e.add_field(name="The flow", inline=False, value=(
            f"The bot puts one player on the block at a time. The first bid can open at the base price within **{a['timer_seconds']}s** or the player goes unsold. "
            f"Every bid keeps at least **{a['bid_timer']}s** on the clock. When it runs out the player goes to the highest bidder, then the next player comes up by itself."))
        e.add_field(name="How captains bid", inline=False, value=(
            f"{mark('btn')} **Buttons** under the player message: *Bid* takes the next step, *Custom bid* lets you type an amount.\n"
            f"{mark('cmd')} **`+b`** bids the next step, `+b 300` or `+b 2.5m` bids that amount.\n"
            f"{mark('num')} **Just type a number** in this channel: `300` bids {self.money(a, 300 * a['unit'])} (a bare number counts in units of {self.money(a, a['unit'])}); `2.5m` and `300k` are read as written."))
        e.add_field(name="Rules", inline=False, value=(
            f"Purse **{self.money(a, a['purse'])}** • squad up to **{a['max_squad']}** • base price **{self.money(a, a['base'])}** for every player • bid step **{step}**\n"
            "You cannot outbid your own bid, bid more than your purse, or leave too little purse to fill your squad at base prices."
            + (f"\nRight-to-Match cards are in play: a team's earlier player can be matched at the winning price." if a["rtm_default"] else "")))
        return e

    # ================================================================================================ the live lot message
    def lot_embed(self, a, p):
        eng = self.eng
        paused = a["status"] == "paused"
        lead_rgb = self.team_rgb(eng.team_by_id(a["current_team"])) if a["current_team"] else None
        e = discord.Embed(title=f"{'⏸️' if paused else '🔨'} {p['name']}", color=0xAAAAAA if paused else (discord.Colour.from_rgb(*lead_rgb) if lead_rgb else GOLD))
        minimum = eng.min_bid(a, p)
        if a["current_team"]:
            t = eng.team_by_id(a["current_team"])
            e.add_field(name="Current bid", value=f"**{self.money(a, a['current_bid'])}**")
            e.add_field(name="Leading", value=f"**{t['name']}**")
        else:
            e.add_field(name="Opening price", value=f"**{self.money(a, p['base'])}**")
            e.add_field(name="Leading", value="No bids yet")
        e.add_field(name="Next bid", value=self.money(a, minimum))
        if paused:
            e.add_field(name="Clock", value="Paused", inline=False)
        elif a["deadline"]:
            e.add_field(name="Closes", value=f"<t:{int(a['deadline'])}:R>", inline=False)
        recent = eng.bids_for(a["id"], p["id"], 4)
        if recent:
            e.add_field(name="Recent bids", value="\n".join(f"{r['team']} — {self.money(a, r['amount'])}" for r in recent), inline=False)
        if a["display"] == "embed":
            e.description = self.player_line(a, p)
            nxt = eng.upcoming(a["id"], 3)
            if nxt:
                e.add_field(name="Up next", value=" • ".join(f"{r['name']} ({self.short_money(a, r['base'])})" for r in nxt), inline=False)
        else:
            e.set_image(url="attachment://lot.png")
        e.set_footer(text="Bid: " + (" • ".join(eng.methods_on(a)) or "closed") + " — " + self.methods_text(a))
        return e

    def player_line(self, a, p):
        n, total = self.eng.lot_number(a["id"], p)
        bits = []
        if p["pos"]:
            bits.append(f"**{p['pos']}**")
        bits.append(f"base **{self.money(a, p['base'])}**")
        if p["prev_team"]:
            bits.append(f"previous team **{p['prev_team']}**")
        return " • ".join(bits) + f"\nLot {n}/{total}" + (f" • round {a['round']}/{a['rounds']}" if a["rounds"] > 1 else "")

    def lot_view(self, a, p):
        if not a["allow_btn"]:
            return None  # a command / number auction shows no buttons at all
        view = BidView(self)
        view.bid.label = "Bid"
        view.bid.disabled = a["status"] != "live" or not a["allow_btn"]
        view.custom.disabled = view.bid.disabled
        return view

    async def post_lot(self, aid):
        a = self.eng.get(aid)
        p = self.eng.current(a)
        ch = await self.channel_of(a)
        if not p or not ch:
            return
        try:
            if a["display"] == "embed":
                msg = await ch.send(embed=self.lot_embed(a, p), view=self.lot_view(a, p))
            else:
                card = await self.lot_card(a, p)
                msg = await ch.send(embed=self.lot_embed(a, p), file=self.png(card, "lot.png"), view=self.lot_view(a, p))
            self.db.execute("UPDATE auctions SET view_message=? WHERE id=?", (msg.id, aid))
            self.db.commit()
        except discord.HTTPException:
            log.exception("could not post lot")

    async def refresh_lot_display(self, aid):
        """Refresh the current player's card after display settings such as currency change."""
        a = self.eng.get(aid)
        p = self.eng.current(a) if a else None
        if not a or not p or not a["view_message"]:
            return
        ch = await self.channel_of(a)
        if not ch:
            return
        try:
            msg = await ch.fetch_message(a["view_message"])
            embed = self.lot_embed(a, p)
            if a["display"] == "embed":
                await msg.edit(embed=embed, view=self.lot_view(a, p))
            else:
                card = await self.lot_card(a, p)
                await msg.edit(embed=embed, attachments=[self.png(card, "lot.png")], view=self.lot_view(a, p))
        except discord.HTTPException:
            log.exception("could not refresh live auction card")

    # ================================================================================================ live log boards
    def boards(self, aid):
        """Refresh every configured log board soon (several changes in a row share one edit)."""
        t = self.board_task.get(aid)
        if t and not t.done():
            return
        self.board_task[aid] = self.bot.loop.create_task(self._boards_soon(aid))

    async def _boards_soon(self, aid):
        await asyncio.sleep(0.8)
        try:
            await self._update_boards(aid)
        except Exception:
            log.exception("could not update auction boards")

    async def get_channel_id(self, cid):
        ch = self.bot.get_channel(cid)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(cid)
            except discord.HTTPException:
                return None
        return ch

    async def _update_boards(self, aid):
        a = self.eng.get(aid)
        chans = self.eng.effective_logs(a) if a else {}
        for kind, cid in chans.items():
            if kind in ("sold", "unsold"):
                continue  # these are new messages per player, see finish_lot_message
            for key, embed in self.board_embeds(a, kind):
                await self._put_board(aid, kind, key, cid, embed)

    async def _put_board(self, aid, kind, key, cid, embed):
        sig = str(embed.to_dict()) if hasattr(embed, "to_dict") else str(vars(embed))
        row = self.eng.log_message(aid, kind, key)
        if row and row["channel_id"] == cid and self.board_sig.get((aid, kind, key)) == sig:
            return
        ch = await self.get_channel_id(cid)
        if ch is None:
            return
        try:
            if row and row["channel_id"] == cid:
                try:
                    await ch.get_partial_message(row["message_id"]).edit(embed=embed)
                    self.board_sig[(aid, kind, key)] = sig
                    return
                except discord.HTTPException:
                    pass
            msg = await ch.send(embed=embed)
            self.eng.save_log_message(aid, kind, key, cid, msg.id)
            self.board_sig[(aid, kind, key)] = sig
        except discord.HTTPException:
            log.warning("auction board %s could not be posted", kind)

    @staticmethod
    def fit_lines(lines, limit=3800):
        """Keep the newest lines that fit in an embed; say how many older ones were left out."""
        out, used = [], 0
        for line in reversed(lines):
            if used + len(line) + 1 > limit:
                break
            out.append(line)
            used += len(line) + 1
        out.reverse()
        hidden = len(lines) - len(out)
        return ("…and %d earlier\n" % hidden if hidden else "") + "\n".join(out)

    def board_embeds(self, a, kind):
        eng, aid = self.eng, a["id"]
        if kind == "sold":
            sales = eng.sales(aid)
            lines = [f"`{i}.` **{x['name']}** → {x['team']} — **{self.short_money(a, x['price'])}**" + (" (retained)" if x["retained"] else " (RTM)" if x["rtm"] else "") for i, x in enumerate(sales, 1)]
            e = discord.Embed(title=f"✅ Sold — {a['name']}", color=GREEN, description=self.fit_lines(lines) or "Nobody has been sold yet.")
            e.set_footer(text=f"{len(sales)} sold • {self.short_money(a, sum(x['price'] for x in sales))} spent")
            return [("", e)]
        if kind == "unsold":
            rows = eng.unsold_players(aid)
            lines = [f"`{i}.` **{r['name']}** — base {self.short_money(a, r['base'])}" for i, r in enumerate(rows, 1)]
            e = discord.Embed(title=f"⏱️ Unsold — {a['name']}", color=RED, description=self.fit_lines(lines) or "Nobody is unsold.")
            e.set_footer(text=f"{len(rows)} unsold" + (" • they return in the next round" if a["round"] < a["rounds"] else ""))
            return [("", e)]
        if kind == "purse":
            rows = sorted(eng.teams(aid), key=lambda t: -eng.remaining(t))
            lines = [f"**{t['name']}** — **{self.short_money(a, eng.remaining(t))}** left • {eng.count(aid, t['id'])}/{a['max_squad']} players • spent {self.short_money(a, t['spent'])}" for t in rows]
            e = discord.Embed(title=f"💰 Purses — {a['name']}", color=GOLD, description=self.fit_lines(lines) or "No teams yet.")
            return [("", e)]
        if kind == "squad":
            out = []
            for t in eng.teams(aid):
                squad = eng.squad(aid, t["id"])
                lines = [f"`{i}.` **{p['name']}** — {self.short_money(a, p['price'])}" + (" (retained)" if p["retained"] else "") for i, p in enumerate(squad, 1)]
                e = discord.Embed(title=f"🏏 {t['name']} — {len(squad)}/{a['max_squad']}", color=BLUE, description=self.fit_lines(lines) or "No players yet.")
                e.set_footer(text=f"{self.short_money(a, eng.remaining(t))} left of {self.short_money(a, t['purse'])}")
                out.append((str(t["id"]), e))
            return out
        if kind == "queue":
            rows = eng.queue(aid)
            lines = [f"`{i}.` {r['name']}" for i, r in enumerate(rows[:25], 1)]
            cur = eng.current(a)
            e = discord.Embed(title=f"📋 Queue — {len(rows)} waiting", color=BLUE, description="\n".join(lines) or "The queue is empty.")
            if cur:
                e.add_field(name="On the block", value=f"**{cur['name']}**")
            return [("", e)]
        if kind == "summary":
            return [("", self.summary_embed(aid))]
        if kind == "hot":
            hot = eng.hot_players(aid, 5)
            e = discord.Embed(title="Hot lots", color=0xFF7A45)
            cur = eng.current(a)
            if cur and a["current_team"]:
                e.description = f"On the block: **{cur['name']}** at **{self.money(a, a['current_bid'])}**"
            lines = []
            for i, r in enumerate(hot, 1):
                end = f"sold to {r['team']} for {self.short_money(a, r['price'])}" if r["status"] == "sold" else r["status"]
                lines.append(f"`{i}.` **{r['name']}** | {r['bids']} bids | {end}")
            e.add_field(name="Most contested", value="\n".join(lines) or "No bids yet.", inline=False)
            top = eng.top_prices(aid, 3)
            if top:
                e.add_field(name="Biggest buys", value="\n".join(f"**{r['name']}** to {r['team']} | {self.short_money(a, r['price'])}" for r in top), inline=False)
            return [("", e)]
        if kind == "bids":
            cur = eng.current(a)
            if not cur:
                return [("", discord.Embed(title="🔨 Bids", description="Waiting for the next player.", color=GOLD))]
            rows = list(reversed(eng.bids_for(aid, cur["id"], 15)))
            lines = [f"{r['team']} — **{self.money(a, r['amount'])}**" for r in rows]
            e = discord.Embed(title=f"🔨 Bids — {cur['name']}", color=GOLD, description="\n".join(lines) or f"No bids yet. Base price {self.money(a, cur['base'])}.")
            return [("", e)]
        return []

    # ================================================================================================ bid and countdown messages
    def milestones(self, a):
        bt = a["bid_timer"] or 15
        t1 = max(2, min(6, round(bt * 0.6)))
        t2 = max(1, min(3, round(bt * 0.3)))
        if t2 >= t1:
            t2 = t1 - 1
        return [(t1, "once"), (t2, "twice")]

    async def clear_notices(self, aid):
        for m in self.notices.pop(aid, []):
            try:
                await m.delete()
            except Exception:
                pass

    async def warn_due(self, aid, a, left):
        """Send 'going once' / 'going twice' when due. Returns seconds until the next one is due, or None."""
        if a["current_team"]:
            key = (a["current_bid"], a["current_team"])
            state = self.warned.get(aid)
            if not state or state[0] != key:
                await self.clear_notices(aid)
                state = self.warned[aid] = (key, set())
        else:
            state = self.warned.setdefault(aid, (("no_bid",), set()))
        due = None
        if not a["current_team"] and left > 3:
            return left - 3
        if not a["current_team"] and left <= 3:
            seconds = max(1, int(left + 0.999))
            p = self.eng.current(a)
            e = discord.Embed(color=0xFFA94D, title="⏳ Auto-sell countdown", description=f"**{p['name']}** will go unsold in **{seconds}**…")
            current = self.notices.get(aid, [])
            if current:
                try:
                    await current[0].edit(embed=e)
                except discord.HTTPException:
                    self.notices.pop(aid, None)
                    msg = await self.say(a, embed=e)
                    if msg:
                        self.notices[aid] = [msg]
            else:
                msg = await self.say(a, embed=e)
                if msg:
                    self.notices[aid] = [msg]
            due = max(0.2, left - (seconds - 1))
        for threshold, label in (self.milestones(a) if a["current_team"] else []):
            if label in state[1]:
                continue
            if left <= threshold:
                state[1].add(label)
                t = self.eng.team_by_id(a["current_team"])
                p = self.eng.current(a)
                e = discord.Embed(color=0xFFA94D, title=f"🔔 Going {label}!", description=f"**{p['name']}** — **{t['name']}** at **{self.money(a, a['current_bid'])}**. Last chance to bid!")
                current = self.notices.get(aid, [])
                if current:
                    try:
                        await current[0].edit(embed=e)
                    except discord.HTTPException:
                        self.notices.pop(aid, None)
                        msg = await self.say(a, embed=e)
                        if msg:
                            self.notices[aid] = [msg]
                else:
                    msg = await self.say(a, embed=e)
                    if msg:
                        self.notices[aid] = [msg]
            else:
                gap = left - threshold
                due = gap if due is None else min(due, gap)
        return due

    async def announce_bid(self, aid, prev_team):
        a = self.eng.get(aid)
        p = self.eng.current(a)
        if not p or not a["current_team"]:
            return
        await self.clear_notices(aid)
        t = self.eng.team_by_id(a["current_team"])
        prev = self.eng.team_by_id(prev_team) if prev_team else None
        e = discord.Embed(color=GREEN, title=f"💰 {t['name']} bids {self.money(a, a['current_bid'])}",
                          description=f"**{p['name']}**" + (f" • outbid **{prev['name']}**" if prev else " • opening bid"))
        e.add_field(name="Next bid", value=self.money(a, self.eng.min_bid(a, p)))
        if a["deadline"]:
            e.add_field(name="Closes", value=f"<t:{int(a['deadline'])}:R>")
        await self.say(a, embed=e)
        self.boards(aid)
        await self.refresh_lot_soon(aid)

    async def refresh_lot_soon(self, aid):
        """Redraw the live player card after a bid. Bids that arrive meanwhile share one more redraw."""
        pending = self.__dict__.setdefault("_rf", {})
        if aid in pending:
            pending[aid] = True
            return
        pending[aid] = False
        try:
            while True:
                await self.refresh_lot_display(aid)
                if not pending[aid]:
                    break
                pending[aid] = False
        finally:
            pending.pop(aid, None)

    async def finish_lot_message(self, a_before, p, team=None, rtm=False, note=None):
        """Post a fresh per-player result; never reuse the live lot or bid messages."""
        a = self.eng.get(a_before["id"])
        auction_ch = await self.channel_of(a)
        if not auction_ch:
            return
        log_kind = "sold" if team else "unsold"
        configured = self.eng.log_channels(a["id"]).get(log_kind)
        ch = auction_ch
        p = self.eng.player_by_id(p["id"])
        t = self.eng.team_by_id(team) if team else None
        as_image = a["display"] != "embed"
        card = await self.result_card(a, p, team, rtm) if as_image else None
        if t:
            title, color = f"✅ SOLD — {p['name']}", GREEN
            text = note or f"**{p['name']}** goes to **{t['name']}** for **{self.money(a, p['price'])}**" + (" (Right to Match)" if rtm else "") + "."
        else:
            title, color = f"⏱️ UNSOLD — {p['name']}", RED
            text = note or "No bids. The player returns in the next round."
        embed = discord.Embed(title=title, description=text, color=color)
        if as_image:
            embed.set_image(url="attachment://result.png")
        else:
            embed.add_field(name="Player", value=self.player_line(a, p), inline=False)
            if t:
                embed.add_field(name="Team purse left", value=f"{self.money(a, self.eng.remaining(t))} • squad {self.eng.count(a['id'], t['id'])}/{a['max_squad']}")
        mid = a_before["view_message"]
        if mid:
            try:
                await auction_ch.get_partial_message(mid).edit(view=None)
            except discord.HTTPException:
                pass
        targets = [ch]
        if configured:
            extra = await self.get_channel_id(configured)
            if extra is not None and extra.id != ch.id:
                targets.append(extra)
        for dest in targets:
            try:
                await dest.send(embed=embed, **({"file": self.png(card, "result.png")} if as_image else {}))
            except discord.HTTPException:
                pass
        await self.clear_notices(a["id"])
        self.boards(a["id"])

    async def say(self, a, text=None, **kw):
        ch = await self.channel_of(a)
        if ch:
            try:
                return await ch.send(text, **kw)
            except discord.HTTPException:
                return None

    # ================================================================================================ the automatic loop
    async def _run(self, aid, initial=0):
        errors = 0
        try:
            if initial:
                await asyncio.sleep(initial)
            while True:
                try:
                    a = self.eng.get(aid)
                    if not a or a["status"] != "live":
                        return
                    if not a["current_player"]:
                        if not await self._advance(aid):
                            return
                        continue
                    left = (a["deadline"] or 0) - time.time()
                    if left > 0:
                        wait = left
                        nxt = await self.warn_due(aid, a, left)
                        if nxt is not None:
                            wait = min(left, max(0.2, nxt))
                        ev = self._event(aid)
                        ev.clear()
                        try:
                            await asyncio.wait_for(ev.wait(), wait)
                        except asyncio.TimeoutError:
                            pass
                        continue
                    await self._close(aid)
                    a = self.eng.get(aid)
                    if a and a["status"] == "live":
                        if not a["auto_next"]:
                            await self.say(a, "Waiting for staff: `+auction next` for the next player.")
                            return
                        await asyncio.sleep(a["next_delay"] or 0)
                    errors = 0
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("auction loop error")
                    errors += 1
                    if errors >= 5:
                        return
                    await asyncio.sleep(3)
        except asyncio.CancelledError:
            pass
        finally:
            if self.loops.get(aid) is asyncio.current_task():
                self.loops.pop(aid, None)

    async def _advance(self, aid):
        """Put the next player on the block. False when the auction is over."""
        a = self.eng.get(aid)
        if self.eng.all_full(a):
            await self._finish(aid, "Every squad is full.")
            return False
        while True:
            p, skipped = self.eng.pick_next(aid)
            if skipped:
                names = ", ".join(s["name"] for s in skipped[:8]) + ("…" if len(skipped) > 8 else "")
                await self.say(a, f"⏭️ Skipped (no team can afford or take them): {names}")
            if p:
                self.eng.start_lot(aid, p["id"])
                await self.post_lot(aid)
                self.boards(aid)
                return True
            a = self.eng.get(aid)
            if self.eng.unsold_count(aid) and a["round"] < a["rounds"]:
                n = self.eng.next_round(aid)
                a = self.eng.get(aid)
                await self.say(a, f"🔁 **Round {a['round']}** — {n} unsold player(s) go back on the block.")
                await asyncio.sleep(3)
                continue
            await self._finish(aid, "All players have been auctioned.")
            return False

    def _lock(self, aid):
        if not hasattr(self, "_locks"):
            self._locks = {}
        return self._locks.setdefault(aid, asyncio.Lock())

    async def _close(self, aid):
        # One result per player: the lock serialises the timer, staff commands and buttons.
        async with self._lock(aid):
            await self._close_locked(aid)

    async def _close_locked(self, aid):
        a = self.eng.get(aid)
        if not a or not a["current_player"] or (a["deadline"] or 0) > time.time():
            return
        p = self.eng.current(a)
        if not a["current_team"]:
            self.eng.mark_unsold(aid)
            await self.finish_lot_message(a, p, None)
            return
        winner, price = a["current_team"], a["current_bid"]
        buyer, rtm = winner, False
        cand = self.eng.rtm_candidate(a, p, winner, price)
        if cand:
            self.rtm_pending.add(aid)
            try:
                rtm = await self._offer_rtm(a, p, cand, price)
            finally:
                self.rtm_pending.discard(aid)
            if rtm:
                buyer = cand["id"]
        sold = self.eng.sell(aid, buyer, price, rtm=rtm)
        if not sold:
            self.eng.mark_unsold(aid)
            await self.finish_lot_message(a, p, None, note="The winning team could not complete the purchase, so the player is unsold.")
            return
        await self.finish_lot_message(a, p, buyer, rtm)

    async def _offer_rtm(self, a, p, cand, price):
        ch = await self.channel_of(a)
        if not ch:
            return False
        view = RtmView(cand["captain"])
        won = self.eng.team_by_id(a["current_team"])
        try:
            msg = await ch.send(f"🔁 <@{cand['captain']}> **{cand['name']}** can use a **Right to Match** card on **{p['name']}** at **{self.money(a, price)}** "
                                f"(winning bid by {won['name']}). You have 25 seconds.", view=view)
        except discord.HTTPException:
            return False
        await view.wait()
        try:
            await msg.edit(content=f"🔁 {cand['name']} " + ("**used** their Right to Match." if view.choice else "passed on the Right to Match."), view=None)
        except discord.HTTPException:
            pass
        return bool(view.choice)

    async def _finish(self, aid, why):
        self.eng.finish(aid)
        a = self.eng.get(aid)
        await self.clear_notices(aid)
        self.boards(aid)
        ch = await self.channel_of(a)
        scid = self.eng.log_channels(aid).get("summary")
        if scid:
            ch = await self.get_channel_id(scid) or ch
        elif scid == 0:
            return
        if not ch:
            return
        text = f"🏁 **{a['name']} is over.** {why} Use `+auction squad <team>` for any squad, `+auction export` for the full log."
        try:
            if a["display"] == "embed":
                await ch.send(text, embed=self.summary_embed(aid))
            else:
                card = await self.render("render_summary", self.summary_data(aid, True))
                await ch.send(text, file=self.png(card, "summary.png"))
        except discord.HTTPException:
            pass
        try:
            data = self.eng.export_csv(aid).encode("utf-8")
            await ch.send("Full results and bid log:", file=discord.File(io.BytesIO(data), filename=f"auction_{aid}_session.csv"))
        except discord.HTTPException:
            pass

    # ================================================================================================ bidding entry points
    async def button_bid(self, interaction, raw):
        before = self.eng.live(interaction.guild_id) if interaction.guild_id else None
        prev = before["current_team"] if before else None
        ok, msg, aid = self.eng.place_bid(interaction.guild_id, interaction.user.id, raw, "btn") if interaction.guild_id else (False, "Use this in the server.", None)
        if ok:
            self._wake(aid)
            a = self.eng.get(aid)
            msg = f"✅ You bid **{self.money(a, a['current_bid'])}**."
            self.bot.loop.create_task(self.announce_bid(aid, prev))
        try:
            await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            pass

    async def button_purse(self, interaction):
        a = self.eng.live(interaction.guild_id) if interaction.guild_id else None
        t = self.eng.team_of(a["id"], interaction.user.id) if a else None
        if not t:
            return await interaction.response.send_message("You are not a team captain in this auction.", ephemeral=True)
        text = f"**{t['name']}**: {self.money(a, self.eng.remaining(t))} left of {self.money(a, t['purse'])} • squad {self.eng.count(a['id'], t['id'])}/{a['max_squad']} • RTM cards {t['rtm'] or 0}"
        cur = self.eng.current(a)
        if cur:
            text += f"\nYour highest possible bid on **{cur['name']}**: {self.money(a, self.eng.max_bid(a, t, cur))}"
        await interaction.response.send_message(text, ephemeral=True)

    async def button_teams(self, interaction):
        a = self.eng.live(interaction.guild_id) if interaction.guild_id else None
        if not a:
            return await interaction.response.send_message("No active auction.", ephemeral=True)
        lines = [f"**{r['name']}** — {self.money(a, r['remaining'])} left • {r['count']}/{r['max']}" for r in self.team_rows(a)]
        await interaction.response.send_message("\n".join(lines)[:1900] or "No teams.", ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, m):
        """A captain typing just `300` (or `2.5m`, `b 300`) in the auction channel is a bid."""
        if m.author.bot or not m.guild or not looks_like_bid(m.content):
            return
        a = self.eng.live(m.guild.id)
        if not a or a["status"] != "live" or not a["current_player"] or a["view_channel"] != m.channel.id or not a["allow_num"]:
            return
        if not self.eng.team_of(a["id"], m.author.id):
            return
        await self._message_bid(m, m.content, "num")

    async def _message_bid(self, m, raw, source="cmd"):
        before = self.eng.live(m.guild.id)
        prev = before["current_team"] if before else None
        ok, msg, aid = self.eng.place_bid(m.guild.id, m.author.id, raw, source)
        if ok:
            self._wake(aid)
            await self.announce_bid(aid, prev)
            return
        try:
            await m.add_reaction("❌")
            await m.reply(msg, mention_author=False, delete_after=6)
        except discord.HTTPException:
            pass

    @commands.command(name="b", aliases=["bid"])
    async def b(self, ctx, *, amount_text: str = ""):
        """Captains: bid the next step (`+b`) or an amount (`+b 300`, `+b 2.5m`)."""
        if not ctx.guild:
            return
        await self._message_bid(ctx.message, amount_text or "", "cmd")

    # ================================================================================================ setup commands
    @commands.group(name="auction", invoke_without_command=True)
    async def auction(self, ctx):
        await ctx.send(embed=discord.Embed(title="🔨 Googli Manager Auction", description=HELP, color=GOLD))

    @auction.command(name="create")
    async def create(self, ctx, *, args: str):
        if not await self.need_staff(ctx):
            return
        existing = self.eng.latest(ctx.guild.id)
        parts = args.rsplit(maxsplit=4)
        name, purse, base, inc, cap = args.strip(), 100_000_000, 100_000, 100_000, 15
        if len(parts) == 5 and all(amount(x) for x in parts[1:4]) and parts[4].isdigit():
            name = parts[0]
            purse, base, inc = map(amount, parts[1:4])
            cap = int(parts[4])
        try:
            aid = self.eng.create(ctx.guild.id, name, ctx.author.id, purse, base, inc, cap)
        except ValueError as e:
            return await ctx.send(str(e))
        a = self.eng.get(aid)
        if existing:
            return await ctx.send(f"♻️ Using this server's saved auction **{a['name']}**. Teams, squads, purse and settings are preserved. Add players with `+add`, then use `+auction start` to begin a session.")
        await ctx.send(f"✅ Created the server auction **{name}**. Purse {self.money(a, purse)} • base {self.money(a, base)} • step {self.money(a, inc)} • squad {cap} • a bare number like `100` means {self.money(a, a['unit'])}.\n"
                       "Next: `+auction team create`, `+add @role`, then `+auction check` and `+auction start`. `+auction set` lists every setting.")

    @auction.command(name="currency")
    async def currency(self, ctx, *, value: str = ""):
        """Set the server auction currency: +auction currency Name | Symbol."""
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        if not value.strip():
            return await ctx.send(f"Current auction currency: **{a['currency_name']}**" + (f" ({a['currency_symbol']})" if a["currency_symbol"] else "") + ". Set it with `+auction currency Name | Symbol`.")
        if not await self.need_staff(ctx):
            return
        parts = [x.strip() for x in value.split("|", 1)]
        name = parts[0][:40]
        symbol = parts[1][:12] if len(parts) > 1 else ""
        if not name:
            return await ctx.send("Give the currency a name.")
        self.db.execute("UPDATE auctions SET currency_name=?,currency_symbol=? WHERE id=?", (name, symbol, a["id"]))
        self.db.commit()
        await self.refresh_lot_display(a["id"])
        self.boards(a["id"])
        await ctx.send(f"✅ Auction currency changed to **{name}**" + (f" (**{symbol}**)" if symbol else "") + ". Purse values were not changed.")

    @auction.command(name="set")
    async def set_option(self, ctx, key: str = "", *, value: str = ""):
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction. Create one first.")
        if not key:
            lines = []
            for k, (col, lo, hi, desc) in OPTIONS.items():
                v = a[col]
                shown = self.money(a, v) if k in MONEY_OPTIONS else v
                lines.append(f"`{k}` = **{shown}** — {desc}")
            return await ctx.send(embed=discord.Embed(title=f"Settings — {a['name']}", description="\n".join(lines) + "\nChange: `+auction set <name> <value>`", color=GOLD))
        if not await self.need_staff(ctx):
            return
        ok, result = self.eng.set_option(a["id"], key, value.strip())
        if not ok:
            return await ctx.send(result)
        await ctx.send(f"✅ `{key.lower()}` is now **{self.money(a, result) if key.lower() in MONEY_OPTIONS else result}**.")
        self._wake(a["id"])
        self.boards(a["id"])

    # ================================================================================================ simple setting commands
    PLAIN = {
        "base": ("Base price", "the price every player starts at. The first bid must be at least this."),
        "increment": ("Minimum increment", "how much each new bid must go up by. With base 100K and step 50K the bids go 100K, 150K, 200K..."),
        "purse": ("Purse", "the money each team starts with. Can only be changed before the auction starts."),
        "bidtimer": ("Auto sell timer", "seconds left on the clock after every bid. Nobody bids again before it runs out, the player is sold automatically to the highest bidder."),
        "timer": ("First-bid timer", "seconds a player waits for the very first bid. If nobody bids in that time the player goes UNSOLD."),
        "delay": ("Auto next delay", "seconds of pause after a player is sold or unsold before the next player comes up by itself."),
        "squad": ("Squad size", "the most players one team can buy."),
        "minsquad": ("Minimum squad", "the squad size every team must still be able to reach. Teams keep enough purse to buy the rest at base price. 0 = same as squad size."),
        "rounds": ("Rounds", "how many times the queue is run. Unsold players come back in each extra round."),
        "rtm": ("Right-to-Match cards", "cards each team gets to match the winning bid on one of its earlier players."),
        "unit": ("Bare number unit", "what a plain number means when bidding. With 1000, typing 100 bids 100K."),
        "reserve": ("Purse reserve", "1 = a team may not bid so high that it cannot fill its squad at base price. 0 = no such protection."),
    }

    async def _setting(self, ctx, key, value):
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first (`+auction create <name>`).")
        title, what = self.PLAIN[key]
        col = OPTIONS[key][0]
        now = self.money(a, a[col]) if key in MONEY_OPTIONS else a[col]
        if not value.strip():
            return await ctx.send(f"**{title}** is **{now}**: {what}")
        if not await self.need_staff(ctx):
            return
        ok, result = self.eng.set_option(a["id"], key, value.strip())
        if not ok:
            return await ctx.send(result)
        await ctx.send(f"**{title}** is now **{self.money(a, result) if key in MONEY_OPTIONS else result}**.")
        self._wake(a["id"])
        self.boards(a["id"])
        await self.refresh_lot_display(a["id"])

    @commands.command(name="setbaseprice", aliases=["setbase"])
    async def set_base_price(self, ctx, *, value: str = ""):
        """Base price for every player: `+setbaseprice 100000` (or `100k`, `1m`)."""
        await self._setting(ctx, "base", value)

    @commands.command(name="setincrement", aliases=["setminincrement", "setstep"])
    async def set_increment(self, ctx, *, value: str = ""):
        """Minimum bid increment for every bid: `+setincrement 50000`."""
        await self._setting(ctx, "increment", value)

    @commands.command(name="setpurse")
    async def set_purse(self, ctx, *, value: str = ""):
        """Starting purse of every team: `+setpurse 100m`."""
        await self._setting(ctx, "purse", value)

    @commands.command(name="setautosell", aliases=["setbidtimer"])
    async def set_auto_sell(self, ctx, *, value: str = ""):
        """Auto sell timer: seconds after the last bid before the player is sold. `+setautosell 15`."""
        await self._setting(ctx, "bidtimer", value)

    @commands.command(name="setfirstbid", aliases=["setopentimer"])
    async def set_first_bid(self, ctx, *, value: str = ""):
        """Seconds a player waits for the first bid before going unsold: `+setfirstbid 30`."""
        await self._setting(ctx, "timer", value)

    @commands.command(name="setautonext", aliases=["setnextdelay"])
    async def set_auto_next(self, ctx, *, value: str = ""):
        """Auto next: seconds of pause before the next player (`+setautonext 5`), or `off` to bring up each player by hand."""
        a = self.active(ctx)
        if value.strip().lower() in ("off", "manual", "no"):
            if not a:
                return await ctx.send("Create the server auction first.")
            if not await self.need_staff(ctx):
                return
            self.eng.set_option(a["id"], "auto", "0")
            return await ctx.send("**Auto next** is off. Staff bring up each player with `+auction next`. Turn it on again with `+setautonext <seconds>`.")
        if value.strip().lower() in ("on", "yes"):
            value = str(a["next_delay"] if a else 4)
        if value.strip().isdigit() and a and await self.staff(ctx):
            self.eng.set_option(a["id"], "auto", "1")
        if not value.strip() and a:
            state = "on" if a["auto_next"] else "off (staff use +auction next)"
            return await ctx.send(f"**Auto next** is **{state}**, with a **{a['next_delay']}s** pause between players: after a player is sold or unsold the next one comes up by itself. "
                                  "Change it with `+setautonext <seconds>` or `+setautonext off`.")
        await self._setting(ctx, "delay", value)

    @commands.command(name="setsquadsize", aliases=["setsquad"])
    async def set_squad_size(self, ctx, *, value: str = ""):
        """Most players one team can buy: `+setsquadsize 11`."""
        await self._setting(ctx, "squad", value)

    @commands.command(name="setminsquad")
    async def set_min_squad(self, ctx, *, value: str = ""):
        """Squad size every team must still be able to reach: `+setminsquad 8`."""
        await self._setting(ctx, "minsquad", value)

    @commands.command(name="setrounds")
    async def set_rounds(self, ctx, *, value: str = ""):
        """How many times the queue runs (unsold players come back): `+setrounds 2`."""
        await self._setting(ctx, "rounds", value)

    @commands.command(name="setrtm")
    async def set_rtm(self, ctx, *, value: str = ""):
        """Right-to-Match cards per team: `+setrtm 1`."""
        await self._setting(ctx, "rtm", value)

    @commands.command(name="settings", aliases=["auctionsettings"])
    async def settings(self, ctx):
        """Every auction setting with a plain explanation and the command that changes it."""
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        cmds = {"base": "+setbaseprice", "increment": "+setincrement", "purse": "+setpurse", "bidtimer": "+setautosell", "timer": "+setfirstbid", "delay": "+setautonext",
                "squad": "+setsquadsize", "minsquad": "+setminsquad", "rounds": "+setrounds", "rtm": "+setrtm", "unit": "+auction set unit", "reserve": "+auction set reserve"}
        lines = []
        for k, (title, what) in self.PLAIN.items():
            col = OPTIONS[k][0]
            val = self.money(a, a[col]) if k in MONEY_OPTIONS else a[col]
            lines.append(f"**{title}**: **{val}** | `{cmds[k]} <value>`\n{what}")
        lines.append(f"**Auto next**: **{'on' if a['auto_next'] else 'off'}** | `+setautonext off` for manual")
        text = "\n\n".join(lines)
        for i in range(0, len(text), 3900):
            await ctx.send(embed=discord.Embed(title=f"{a['name']} | settings" if i == 0 else None, description=text[i:i + 3900], color=GOLD))

    @auction.group(name="team", invoke_without_command=True)
    async def team_group(self, ctx):
        await ctx.send("`team create <name>` • `team bulk` (lines of `Team | @captain`) • `team captain <team> <member>` • `team remove <team>` • `team rtm <team> <cards>`")

    @team_group.command(name="create")
    async def team_create(self, ctx, *, name: str):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create an auction first.")
        ok, r = self.eng.add_team(a["id"], ctx.guild.id, name)
        await ctx.send(f"✅ Team **{' '.join(name.split())}** created. Set the captain with `+auction team captain <team> <member>`." if ok else r)
        self.boards(a["id"])

    @team_group.command(name="bulk")
    async def team_bulk(self, ctx, *, text: str):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create an auction first.")
        made, notes = 0, []
        for line in text.strip().strip("`").splitlines():
            line = line.strip()
            if not line:
                continue
            name, _, cap = (x.strip() for x in line.partition("|"))
            ok, r = self.eng.add_team(a["id"], ctx.guild.id, name)
            if not ok:
                notes.append(f"{name}: {r}")
                continue
            made += 1
            if cap:
                try:
                    member = await commands.MemberConverter().convert(ctx, cap)
                    if not self.eng.set_captain(a["id"], r, member.id):
                        notes.append(f"{name}: {member.name} already captains another team")
                except commands.BadArgument:
                    notes.append(f"{name}: could not find member `{cap}`")
        await ctx.send(f"✅ Created {made} team(s)." + ("\n" + "\n".join(notes) if notes else ""))

    @team_group.command(name="captain")
    async def team_captain(self, ctx, *, args: str):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create an auction first.")
        parts = args.rsplit(maxsplit=1)
        if len(parts) != 2:
            return await ctx.send("Usage: `+auction team captain <team name> <member>`")
        try:
            member = await commands.MemberConverter().convert(ctx, parts[1])
        except commands.BadArgument:
            return await ctx.send("Could not find that server member.")
        t, e = self.eng.find_team(a["id"], parts[0])
        if e:
            return await ctx.send(e)
        if not self.eng.set_captain(a["id"], t["id"], member.id):
            return await ctx.send("That member already captains another team in this auction.")
        await ctx.send(f"✅ {member.mention} is now captain of **{t['name']}**.", allowed_mentions=discord.AllowedMentions.none())
        self.boards(a["id"])

    @team_group.command(name="remove")
    async def team_remove(self, ctx, *, name: str):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        t, e = self.eng.find_team(a["id"], name) if a else (None, "No active auction.")
        if e:
            return await ctx.send(e)
        ok, r = self.eng.remove_team(a["id"], t["id"])
        await ctx.send(f"Removed **{t['name']}**." if ok else r)

    @team_group.command(name="rtm")
    async def team_rtm(self, ctx, *, args: str):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        parts = args.rsplit(maxsplit=1)
        if not a or len(parts) != 2 or not parts[1].isdigit():
            return await ctx.send("Usage: `+auction team rtm <team> <cards>`")
        t, e = self.eng.find_team(a["id"], parts[0])
        if e:
            return await ctx.send(e)
        self.eng.set_rtm(a["id"], t["id"], int(parts[1]))
        await ctx.send(f"**{t['name']}** now has {parts[1]} RTM card(s). Players need a previous team set for RTM to apply.")

    @auction.command(name="prev")
    async def prev(self, ctx, *, text: str):
        """Set the team a player was in before, so that team can use a Right to Match: `+auction prev <player> | <team>`."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        parts = [x.strip() for x in text.split("|")]
        if not a or len(parts) != 2:
            return await ctx.send("Usage: `+auction prev <player> | <team>`")
        p, e = self.eng.find_player(a["id"], parts[0], ("available", "unsold"))
        if e:
            return await ctx.send(e)
        t, e = self.eng.find_team(a["id"], parts[1])
        if e:
            return await ctx.send(e)
        self.eng.set_prev_team(a["id"], p["id"], t["name"])
        await ctx.send(f"**{p['name']}** previously played for **{t['name']}** (they can use a Right to Match; give cards with `+auction team rtm`).")

    @auction.command(name="shuffle")
    async def shuffle(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        n = self.eng.shuffle(a["id"])
        await ctx.send(f"🔀 Shuffled the queue ({n} players).")
        self.boards(a["id"])

    @auction.command(name="retain")
    async def retain(self, ctx, *, text: str):
        """Retention before the auction: `+auction retain Team | Player | 5m` (price comes off the purse)."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        parts = [x.strip() for x in text.split("|")]
        price = amount(parts[2]) if len(parts) >= 3 else None
        if not a or not price:
            return await ctx.send("Usage: `+auction retain <team> | <player> | <price>`")
        t, e = self.eng.find_team(a["id"], parts[0])
        if e:
            return await ctx.send(e)
        ok, r = self.eng.retain(a["id"], t["id"], parts[1], price)
        await ctx.send(f"✅ **{t['name']}** retained **{r['name']}** for {self.money(a, price)}." if ok else r)
        self.boards(a["id"])

    @auction.command(name="check", aliases=["ready", "checklist"])
    async def check(self, ctx):
        """Pre-auction checklist: what blocks the start, what to look at, and small tips."""
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        problems, warnings, tips = self.eng.checklist(a["id"])
        teams = len(self.eng.teams(a["id"]))
        pool = len(self.eng.queue(a["id"]))
        e = discord.Embed(title=f"{a['name']} | checklist", color=RED if problems else GREEN,
                          description=f"Teams **{teams}** | queue **{pool}** | squad up to **{a['max_squad']}** | purse **{self.money(a, a['purse'])}** | base **{self.money(a, a['base'])}** | step **{self.money(a, a['increment'])}**")
        e.add_field(name="Must fix" if problems else "Ready", value="\n".join("- " + x for x in problems) or "Nothing blocks the start. Type `+auction start` in the auction channel.", inline=False)
        if warnings:
            e.add_field(name="Look at", value="\n".join("- " + x for x in warnings), inline=False)
        if tips:
            e.add_field(name="Tips", value="\n".join("- " + x for x in tips)[:1000], inline=False)
        await ctx.send(embed=e)

    @auction.command(name="rename")
    async def rename(self, ctx, *, name: str):
        """Rename the server auction: `+auction rename My Super League`."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        name = " ".join(name.split())[:60]
        if len(name) < 2:
            return await ctx.send("Give the auction a name of at least 2 characters.")
        self.eng.rename(a["id"], name)
        self.boards(a["id"])
        await self.refresh_lot_display(a["id"])
        await ctx.send(f"Auction renamed to **{name}**.", allowed_mentions=discord.AllowedMentions.none())

    @auction.command(name="reset", aliases=["wipe", "restart"])
    async def reset(self, ctx):
        """Delete all teams, players, bids and history and start again from the base setup (asks to confirm)."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        teams = len(self.eng.teams(a["id"]))
        players = self.db.execute("SELECT COUNT(*) FROM auction_players WHERE auction_id=?", (a["id"],)).fetchone()[0]
        sales = len(self.eng.sales(a["id"]))
        view = ConfirmReset(ctx.author.id)
        msg = await ctx.send(f"**Reset {a['name']}?** This permanently deletes **{teams}** team(s), **{players}** player(s), **{sales}** sale(s), every bid and all session history"
                             + (" and stops the auction that is running" if a["status"] in ("live", "paused") else "")
                             + ". Settings (purse, base price, step, currency, theme, log channels) are kept. This cannot be undone.", view=view,
                             allowed_mentions=discord.AllowedMentions.none())
        await view.wait()
        if not view.confirmed:
            return await msg.edit(content="Reset cancelled. Nothing was changed." if view.answered else "Reset timed out. Nothing was changed.", view=None)
        async with self._lock(a["id"]):
            await self.clear_notices(a["id"])
            self.eng.reset_all(a["id"])
            for key in [k for k in self.board_sig if k[0] == a["id"]]:
                self.board_sig.pop(key, None)
            self._wake(a["id"])
        await msg.edit(content=f"**{a['name']}** was reset: no teams, no players, no history. Start again with `+auction team create`, `+add` and `+auction start`.", view=None)

    @auction.command(name="photo", aliases=["pic", "picture"])
    async def photo(self, ctx, *, args: str = ""):
        """Give a player a picture: attach an image or add a link. `+auction photo <player> [link]`, `+auction photo <player> remove`."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        url = ""
        m = re.search(r"(https?://\S+)\s*$", args)
        if m:
            url, args = m.group(1), args[:m.start()].strip()
        remove = args.lower().endswith(" remove") or args.lower() == "remove"
        if remove:
            args = args[:-6].strip()
        if not args:
            return await ctx.send("Usage: `+auction photo <player> [link]` with an attached image, or `+auction photo <player> remove`.")
        p, e = self.eng.find_player(a["id"], args, ("available", "unsold", "sold", "bidding"))
        if e:
            return await ctx.send(e)
        if remove:
            self.eng.set_photo(p["id"], None)
            return await ctx.send(f"Removed the picture of **{p['name']}**; their Discord avatar (or a letter) is used again.")
        data, err = await self.read_image(ctx, url)
        if err:
            return await ctx.send(err)
        self.eng.set_photo(p["id"], data)
        await self.refresh_lot_display(a["id"])
        await ctx.send(f"Picture saved for **{p['name']}**.", file=self.png(data, "photo.png"))

    @team_group.command(name="color", aliases=["colour"])
    async def team_color(self, ctx, *, args: str):
        """`+auction team color <team> #ff8800` (or `reset`)."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create an auction first.")
        parts = args.rsplit(maxsplit=1)
        if len(parts) != 2:
            return await ctx.send("Usage: `+auction team color <team name> <#hex | reset>`")
        t, e = self.eng.find_team(a["id"], parts[0])
        if e:
            return await ctx.send(e)
        if parts[1].lower() in ("reset", "off", "none"):
            self.eng.set_team_style(t["id"], color="")
            self.boards(a["id"])
            return await ctx.send(f"**{t['name']}** uses the default colour again.")
        try:
            col = discord.Colour.from_str(parts[1] if parts[1].startswith(("#", "rgb")) else "#" + parts[1])
        except (ValueError, TypeError):
            return await ctx.send("Use a hex colour like `#ff8800`.")
        self.eng.set_team_style(t["id"], color=f"#{col.value:06x}")
        self.boards(a["id"])
        await ctx.send(f"**{t['name']}** colour set to `#{col.value:06x}`. Cards and the live message use it.", allowed_mentions=discord.AllowedMentions.none())

    @team_group.command(name="logo")
    async def team_logo(self, ctx, *, args: str = ""):
        """`+auction team logo <team> [link]` with an attached image, or `+auction team logo <team> remove`."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create an auction first.")
        url = ""
        m = re.search(r"(https?://\S+)\s*$", args)
        if m:
            url, args = m.group(1), args[:m.start()].strip()
        remove = args.lower().endswith(" remove") or args.lower() == "remove"
        if remove:
            args = args[:-6].strip()
        if not args:
            return await ctx.send("Usage: `+auction team logo <team name> [link]` with an attached image, or `... remove`.")
        t, e = self.eng.find_team(a["id"], args)
        if e:
            return await ctx.send(e)
        if remove:
            self.eng.set_team_style(t["id"], clear_logo=True)
            return await ctx.send(f"Removed the logo of **{t['name']}**.")
        data, err = await self.read_image(ctx, url)
        if err:
            return await ctx.send(err)
        self.eng.set_team_style(t["id"], logo=data)
        await ctx.send(f"Logo saved for **{t['name']}**.", file=self.png(data, "logo.png"))

    # ================================================================================================ running it
    @auction.command(name="start")
    async def start(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or a["status"] not in ("setup", "ended"):
            return await ctx.send("The server auction is already running or paused.")
        problems = self.eng.readiness(a["id"])
        if problems:
            return await ctx.send("Not ready yet:\n" + "\n".join("⚠️ " + p for p in problems))
        self.eng.start_session(a["id"])
        self.db.execute("UPDATE auctions SET view_channel=? WHERE id=?", (ctx.channel.id, a["id"]))
        self.db.commit()
        a = self.eng.get(a["id"])
        session = self.db.execute("SELECT session_no FROM auction_sessions WHERE id=?", (a["current_session_id"],)).fetchone()
        session_no = session["session_no"] if session else 1
        await ctx.send(f"🔨 **{a['name']} — Session {session_no} started.** The server auction remains saved for future sessions.", embed=self.how_embed(a))
        self._ensure(a["id"], 6)
        self.boards(a["id"])

    @auction.command(name="sessions")
    async def sessions(self, ctx):
        """List sessions of this server's persistent auction."""
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        rows = self.db.execute("SELECT session_no,status,started_at,ended_at FROM auction_sessions WHERE auction_id=? ORDER BY session_no DESC LIMIT 10", (a["id"],)).fetchall()
        lines = [f"**Session {r['session_no']}** — {r['status'].title()}" + (f" • <t:{int(r['started_at'])}:R>" if r["started_at"] else "") for r in rows]
        await ctx.send(embed=discord.Embed(title=f"{a['name']} — recent sessions", description="\n".join(lines) or "No sessions yet.", color=GOLD))

    @auction.command(name="pause")
    async def pause(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or a["status"] != "live":
            return await ctx.send("Auction is not live.")
        self.eng.pause(a["id"])
        self._wake(a["id"])
        self.boards(a["id"])
        await ctx.send("⏸️ Auction paused. Clocks are stopped; `+auction resume` continues.")

    @auction.command(name="resume")
    async def resume(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or a["status"] != "paused":
            return await ctx.send("Auction is not paused.")
        self.eng.resume(a["id"])
        self._ensure(a["id"])
        self.boards(a["id"])
        await ctx.send("▶️ Auction resumed.")

    @auction.command(name="next", aliases=["nominate"])
    async def next(self, ctx, *, query: str = ""):
        """Next player (or a chosen one). Needed only in manual mode or to jump the queue."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or a["status"] != "live":
            return await ctx.send("Auction is not live.")
        if a["current_player"]:
            return await ctx.send("Finish the current player first (`+auction sold`, `unsold` or `skip`).")
        if query:
            p, e = self.eng.find_player(a["id"], query, ("available", "unsold"))
            if e:
                return await ctx.send(e)
            self.db.execute("UPDATE auction_players SET status='available',seq=(SELECT COALESCE(MIN(seq),1)-1 FROM auction_players WHERE auction_id=?) WHERE id=?", (a["id"], p["id"]))
            self.db.commit()
        self._ensure(a["id"])
        await ctx.send("🔨 Next player coming up.")

    @auction.command(name="skip")
    async def skip(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or not a["current_player"]:
            return await ctx.send("No player on the block.")
        p = self.eng.skip_lot(a["id"])
        self._wake(a["id"])
        await self._note_message(a, f"↩️ {p['name']} was moved to the back of the queue.")
        await ctx.send(f"↩️ **{p['name']}** goes to the back of the queue.")

    async def _note_message(self, a, text):
        ch = await self.channel_of(a)
        if ch and a["view_message"]:
            try:
                await ch.get_partial_message(a["view_message"]).edit(embed=discord.Embed(description=text, color=0xAAAAAA), attachments=[], view=None)
            except discord.HTTPException:
                pass

    @auction.command(name="sold")
    async def sold(self, ctx, *, team_name: str = ""):
        """Close the bidding now (`+auction sold`) or award the player to a team at the current price (`+auction sold <team>`)."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or not a["current_player"]:
            return await ctx.send("No player on the block.")
        if not team_name:
            if not a["current_team"]:
                return await ctx.send("No bids yet. Use `+auction unsold`, or `+auction sold <team>` to award at base price.")
            self.db.execute("UPDATE auctions SET deadline=? WHERE id=?", (time.time() - 1, a["id"]))
            self.db.commit()
            self._wake(a["id"])
            return await ctx.message.add_reaction("✅")
        t, e = self.eng.find_team(a["id"], team_name)
        if e:
            return await ctx.send(e)
        async with self._lock(a["id"]):
            a = self.eng.get(a["id"])
            p = self.eng.current(a)
            if not p:
                return await ctx.send("That player was already settled.")
            price = a["current_bid"] if a["current_team"] else p["base"]
            sold = self.eng.sell(a["id"], t["id"], price)
            if not sold:
                return await ctx.send("That team's squad is full or it cannot afford that price.")
            self._wake(a["id"])
            await self.finish_lot_message(a, p, t["id"])

    @auction.command(name="unsold")
    async def unsold(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a or not a["current_player"]:
            return await ctx.send("No player on the block.")
        async with self._lock(a["id"]):
            a = self.eng.get(a["id"])
            if not a["current_player"]:
                return await ctx.send("That player was already settled.")
            p = self.eng.mark_unsold(a["id"])
            self._wake(a["id"])
            await self.finish_lot_message(a, p, None)

    @auction.command(name="undo")
    async def undo(self, ctx):
        """Undo the latest sale; that player is auctioned again first."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        had_lot = a["current_player"]
        ok, r = self.eng.undo_sale(a["id"])
        if not ok:
            return await ctx.send(r)
        if had_lot:
            await self._note_message(a, "↩️ Sale undone — this player was put back in the queue.")
        self._wake(a["id"])
        self.boards(a["id"])
        await ctx.send(f"↩️ Undid the sale of **{r['name']}** and refunded the team. They will be auctioned again next.")
        if a["status"] == "live":
            self._ensure(a["id"])

    @auction.command(name="undobid")
    async def undobid(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        ok, r = self.eng.undo_bid(a["id"])
        if ok:
            self._wake(a["id"])
            self.boards(a["id"])
        await ctx.send(r)

    @auction.command(name="reauction")
    async def reauction(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        n = self.eng.reauction(a["id"])
        await ctx.send(f"Returned {n} unsold player(s) to the queue.")
        if a["status"] == "live":
            self._ensure(a["id"])

    @auction.command(name="end")
    async def end(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        if a["current_player"]:
            await self._note_message(a, "The auction was ended; this player was not sold.")
        await self._finish(a["id"], "Ended by staff.")
        self._wake(a["id"])
        if a["view_channel"] != ctx.channel.id:
            await ctx.send("Auction ended; the summary was posted in the auction channel.")

    @auction.command(name="logs")
    async def logs(self, ctx, kind: str = "", *, where: str = ""):
        """Live boards that edit themselves: `+auction logs sold #sold-log`, `+auction logs all` (this channel), `+auction logs sold off`."""
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        kinds = self.eng.LOG_KINDS
        if not kind:
            chans = self.eng.effective_logs(a)
            lines = [f"`{k}` → " + (f"<#{chans[k]}>" if k in chans else "off") for k in kinds]
            return await ctx.send("**Live log boards** (each one is a single message that the bot edits):\n" + "\n".join(lines) +
                                  "\nSet one: `+auction logs <kind> [#channel]` • all at once: `+auction logs all [#channel]` • turn off: `+auction logs <kind> off` • default channel again: `+auction logs <kind> reset`",
                                  allowed_mentions=discord.AllowedMentions.none())
        if not await self.need_staff(ctx):
            return
        kind = kind.lower()
        if kind != "all" and kind not in kinds:
            return await ctx.send("Kinds: " + ", ".join(kinds) + ", all")
        word = where.strip().lower()
        off, reset = word == "off", word == "reset"
        m = re.search(r"\d{15,22}", where)
        cid = 0 if off else None if reset else (int(m.group()) if m else ctx.channel.id)
        for k in (kinds if kind == "all" else (kind,)):
            self.eng.set_log_channel(a["id"], k, cid)
            for key in [kk for kk in self.board_sig if kk[0] == a["id"] and kk[1] == k]:
                self.board_sig.pop(key, None)
        self.boards(a["id"])
        await ctx.send(f"✅ `{kind}` log is off." if off else f"✅ `{kind}` log is back to the default (auction channel)." if reset else f"✅ `{kind}` log will live in <#{cid}> and update by itself.", allowed_mentions=discord.AllowedMentions.none())

    async def _set_log(self, ctx, kind, where):
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create the server auction first.")
        if not await self.need_staff(ctx):
            return
        word = (where or "").strip().lower()
        m = re.search(r"\d{15,22}", where or "")
        cid = 0 if word == "off" else None if word == "reset" else (int(m.group()) if m else ctx.channel.id)
        self.eng.set_log_channel(a["id"], kind, cid)
        for key in [k for k in self.board_sig if k[0] == a["id"] and k[1] == kind]:
            self.board_sig.pop(key, None)
        self.boards(a["id"])
        how = "a new message for every player" if kind in ("sold", "unsold") else "one message that edits itself"
        await ctx.send(f"✅ {kind.title()} logs: " + ("off." if cid == 0 else "back to the auction channel." if cid is None else f"<#{cid}> ({how}).") + " Use `off` or `reset` to change it back.",
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(name="setsoldlogs")
    async def set_sold_logs(self, ctx, *, where: str = ""):
        """Sold logs: a new message in this channel for every sold player. `+setsoldlogs #channel | off | reset`"""
        await self._set_log(ctx, "sold", where)

    @commands.command(name="setunsoldlogs")
    async def set_unsold_logs(self, ctx, *, where: str = ""):
        """Unsold logs: a new message for every unsold player."""
        await self._set_log(ctx, "unsold", where)

    @commands.command(name="setpurselogs")
    async def set_purse_logs(self, ctx, *, where: str = ""):
        """Purse log: one message that always shows current purses."""
        await self._set_log(ctx, "purse", where)

    @commands.command(name="setsquadlogs")
    async def set_squad_logs(self, ctx, *, where: str = ""):
        """Squad logs: one self-updating message per team."""
        await self._set_log(ctx, "squad", where)

    @commands.command(name="setsummarylogs")
    async def set_summary_logs(self, ctx, *, where: str = ""):
        """Where the final summary is posted."""
        await self._set_log(ctx, "summary", where)

    @commands.command(name="setqueuelogs")
    async def set_queue_logs(self, ctx, *, where: str = ""):
        """Queue log: one self-updating message with the queue order."""
        await self._set_log(ctx, "queue", where)

    @commands.command(name="sethotlogs")
    async def set_hot_logs(self, ctx, *, where: str = ""):
        """Hot lots board: the most contested players and biggest buys (self-updating)."""
        await self._set_log(ctx, "hot", where)

    @commands.command(name="setbidlogs")
    async def set_bid_logs(self, ctx, *, where: str = ""):
        """Bid log for the current player (self-updating)."""
        await self._set_log(ctx, "bids", where)

    # ================================================================================================ the queue (by hand)
    @commands.command(name="add", aliases=["enlist"])
    async def add_players(self, ctx, *, text: str = ""):
        """Add players by hand: members (`+add @a @b`), whole roles (`+add @Role1 @Role2`) or names (`+add Name One, Name Two`)."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("Create an auction first (`+auction create <name>`).")
        added, notes = [], []
        members, seen = [], set()

        def take(m):
            if not getattr(m, "bot", False) and m.id not in seen:
                seen.add(m.id)
                members.append(m)

        for m in getattr(ctx.message, "mentions", []):
            take(m)
        roles = list(getattr(ctx.message, "role_mentions", []))
        names = []
        for token in [x.strip() for x in re.split(r"[,\n]", text) if x.strip()]:
            if re.fullmatch(r"<[@#!&]*\d+>|@everyone|@here", token):
                continue  # mentions are handled above
            role = discord.utils.find(lambda r: r.name.lower() == token.lstrip("@").lower(), ctx.guild.roles) if ctx.guild else None
            (roles.append(role) if role and not role.is_default() else names.append(token))
        for role in roles:
            if not role.members:
                notes.append(f"role {role.name} has no cached members")
            for m in role.members:
                take(m)
        for m in members:
            status, _ = self.eng.add_player(a["id"], m.name, user_id=m.id)
            (added if status == "ok" else notes).append(m.name if status == "ok" else f"{m.name} is already in")
        for name in names:
            status, _ = self.eng.add_player(a["id"], name)
            (added if status == "ok" else notes).append(name if status == "ok" else f"{name} is already in")
        if not added and not notes:
            return await ctx.send("Usage: `+add <@member / @role / name>` — mix several: `+add @Role1 @Role2 @someone, Name One`.")
        msg = f"✅ Added to the queue: **{', '.join(added)}**. {len(self.eng.queue(a['id']))} player(s) waiting." if added else ""
        if notes:
            msg += ("\n" if msg else "") + "⚠️ " + "; ".join(notes)
        if len(msg) > 1900:
            msg = msg[:1850] + "…"
        await ctx.send(msg, allowed_mentions=discord.AllowedMentions.none())
        if a["status"] == "live":
            self._wake(a["id"])
        self.boards(a["id"])

    @commands.command(name="queue", aliases=["lineup"])
    async def queue_cmd(self, ctx, page: int = 1):
        """The queue in the order players will be auctioned."""
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction has been created.")
        rows = self.eng.queue(a["id"])
        cur = self.eng.current(a)
        size = 20
        pages = max(1, -(-len(rows) // size))
        page = max(1, min(page, pages))
        chunk = rows[(page - 1) * size: page * size]
        start = (page - 1) * size
        text = "\n".join(f"`{start + i:>2}.` **{r['name']}**" for i, r in enumerate(chunk, 1)) or "The queue is empty. Add players with `+add`."
        e = discord.Embed(title=f"📋 Auction queue — {len(rows)} waiting", description=text, color=BLUE)
        if cur:
            e.add_field(name="On the block", value=f"**{cur['name']}**")
        un = self.eng.unsold_count(a["id"])
        e.set_footer(text=f"Page {page}/{pages}" + (f" • {un} unsold (come back in the next round)" if un else ""))
        await ctx.send(embed=e)

    @commands.command(name="shuffle", aliases=["mix"])
    async def shuffle_cmd(self, ctx):
        """Shuffle the queue."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        n = self.eng.shuffle(a["id"])
        await ctx.send(f"🔀 Shuffled the queue ({n} players). `+queue` shows the new order.")
        self.boards(a["id"])

    @commands.command(name="now", aliases=["onblock"])
    async def now_cmd(self, ctx):
        """The player on the block right now."""
        a = self.eng.live(ctx.guild.id) if ctx.guild else None
        p = self.eng.current(a) if a else None
        if not p:
            return await ctx.send("Nobody is on the block right now. `+queue` shows who is next.")
        embed = self.lot_embed(a, p)
        if a["display"] == "embed":
            return await ctx.send(embed=embed)
        card = await self.lot_card(a, p)
        await ctx.send(embed=embed, file=self.png(card, "lot.png"))

    @commands.command(name="remove", aliases=["drop"])
    async def remove_cmd(self, ctx, *, name: str):
        """Take a player out of the queue."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        p, e = self.eng.find_player(a["id"], name, ("available", "unsold")) if a else (None, "No active auction.")
        if e:
            return await ctx.send(e)
        self.eng.remove_player(a["id"], p["id"])
        await ctx.send(f"Removed **{p['name']}** from the queue.")
        self.boards(a["id"])

    @commands.command(name="first", aliases=["bump"])
    async def first_cmd(self, ctx, *, name: str):
        """Move a player to the front of the queue."""
        if not await self.need_staff(ctx):
            return
        a = self.active(ctx)
        p, e = self.eng.find_player(a["id"], name, ("available", "unsold")) if a else (None, "No active auction.")
        if e:
            return await ctx.send(e)
        self.eng.move_to_front(a["id"], p["id"])
        await ctx.send(f"⬆️ **{p['name']}** is next in the queue.")
        self.boards(a["id"])

    # ================================================================================================ how the auction looks / works
    @auction.command(name="display", aliases=["module"])
    async def display(self, ctx, mode: str = ""):
        """`+auction display image` (picture cards) or `+auction display embed` (plain embeds)."""
        a = self.active(ctx) or (self.eng.latest(ctx.guild.id) if ctx.guild else None)
        if not a:
            return await ctx.send("No auction has been created.")
        if not mode:
            return await ctx.send(f"Display mode is **{a['display']}**. Change it with `+auction display image` or `+auction display embed`.")
        if not await self.need_staff(ctx):
            return
        if not self.eng.set_display(a["id"], mode.lower()):
            return await ctx.send("Use `image` or `embed`.")
        await ctx.send(f"✅ Display is now **{mode.lower()}** (applies from the next player).")

    @auction.command(name="theme", aliases=["look", "style"])
    async def theme(self, ctx, number: int = 0):
        """Pick the look of the auction pictures: `+auction theme 1` Floodlight, `2` Pitch, `3` Royal night."""
        a = self.active(ctx) or (self.eng.latest(ctx.guild.id) if ctx.guild else None)
        if not a:
            return await ctx.send("No auction has been created.")
        names = self.eng.THEMES
        if not number:
            lines = "\n".join(f"`{k}` **{v}**" + (" (current)" if k == (a["theme"] or 1) else "") for k, v in names.items())
            return await ctx.send(f"**Auction picture themes**\n{lines}\nChange it with `+auction theme <number>`.")
        if not await self.need_staff(ctx):
            return
        if not self.eng.set_theme(a["id"], number):
            return await ctx.send("Pick one of: " + ", ".join(f"{k} ({v})" for k, v in names.items()))
        await self.refresh_lot_display(a["id"])
        a = self.eng.get(a["id"])
        card = await self.render("render_lot", {"auction": a["name"], "theme": number, "name": "Sample Player", "pos": "Batter", "base": a["base"], "prev_team": "", "lot": 1, "total": 20,
                                               "round": 1, "rounds": 1, "avatar": None, "upcoming": [{"name": "Next Player", "base": a["base"]}], "teams": [], "bid": a["base"] * 12,
                                               "leader": "Sample Team", "next_bid": a["base"] * 13, "recent": [{"team": "Sample Team", "amount": a["base"] * 12}],
                                               "methods": self.methods_text(a), "currency_display": self.currency_label(a)})
        await ctx.send(f"✅ Theme is now **{names[number]}**. New cards use it from now on.", file=self.png(card, "theme.png"))

    @auction.command(name="bidding")
    async def bidding(self, ctx, method: str = "", state: str = ""):
        """`+auction bidding buttons` (or `cmd`, `numbers`) makes that the only way to bid; `all` allows every way."""
        a = self.active(ctx)
        if not a:
            return await ctx.send("No active auction.")
        names = {"buttons": "btn", "button": "btn", "btn": "btn", "cmd": "cmd", "b": "cmd", "command": "cmd", "numbers": "num", "number": "num", "num": "num"}
        if method:
            if not await self.need_staff(ctx):
                return
            word = method.lower()
            if word == "all" and not state:
                for k in ("btn", "cmd", "num"):
                    self.eng.set_method(a["id"], k, True)
            elif word in names and not state:
                # picking one way to bid switches the others off, so only that theme works
                for k in ("btn", "cmd", "num"):
                    self.eng.set_method(a["id"], k, k == names[word])
            else:
                key = names.get(word)
                on = {"on": True, "off": False}.get(state.lower())
                if not key or on is None:
                    return await ctx.send("Usage: `+auction bidding <buttons|cmd|numbers|all>` picks the only way to bid; `+auction bidding <buttons|cmd|numbers> <on|off>` toggles one.")
                self.eng.set_method(a["id"], key, on)
            self.boards(a["id"])
            a = self.eng.get(a["id"])
            await self.refresh_lot_display(a["id"])
        await ctx.send(embed=self.how_embed(a))

    @auction.command(name="how", aliases=["howto", "rules"])
    async def how(self, ctx):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction has been created.")
        await ctx.send(embed=self.how_embed(a))

    # ================================================================================================ looking things up
    @auction.command(name="status")
    async def status(self, ctx):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction has been created.")
        counts = {r["status"]: r["n"] for r in self.db.execute("SELECT status,COUNT(*) n FROM auction_players WHERE auction_id=? GROUP BY status", (a["id"],))}
        e = discord.Embed(title=f"🏆 {a['name']} — {a['status'].upper()}", color=GOLD,
                          description=f"Sold {counts.get('sold', 0)} • Unsold {counts.get('unsold', 0)} • Waiting {counts.get('available', 0)} • Round {a['round']}/{a['rounds']}")
        p = self.eng.current(a)
        if p:
            t = self.eng.team_by_id(a["current_team"]) if a["current_team"] else None
            e.add_field(name="On the block", value=f"**{p['name']}** • {self.money(a, a['current_bid'])} • {t['name'] if t else 'no bids'}")
        await ctx.send(embed=e)

    @auction.command(name="teams", aliases=["squads", "summary"])
    async def teams(self, ctx):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction has been created.")
        if a["display"] == "embed":
            return await ctx.send(embed=self.summary_embed(a["id"]))
        card = await self.render("render_summary", self.summary_data(a["id"], a["status"] == "ended"))
        await ctx.send(file=self.png(card, "teams.png"))

    @auction.command(name="squad")
    async def squad(self, ctx, *, team_name: str = ""):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction results.")
        if team_name:
            t, e = self.eng.find_team(a["id"], team_name)
        else:
            t, e = self.eng.team_of(a["id"], ctx.author.id), None
        if e or not t:
            return await ctx.send(e or "Use `+auction squad <team>`.")
        if a["display"] == "embed":
            return await ctx.send(embed=self.squad_embed(a, t))
        card = await self.render("render_squad", self.squad_data(a, t))
        await ctx.send(file=self.png(card, "squad.png"))

    @auction.command(name="purse")
    async def purse(self, ctx, *, team_name: str = ""):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction.")
        if team_name:
            t, e = self.eng.find_team(a["id"], team_name)
        else:
            t, e = self.eng.team_of(a["id"], ctx.author.id), None
        if e or not t:
            return await ctx.send(e or "Use `+auction purse <team>`.")
        await ctx.send(f"**{t['name']}**: {self.money(a, self.eng.remaining(t))} left of {self.money(a, t['purse'])} • squad {self.eng.count(a['id'], t['id'])}/{a['max_squad']} • RTM {t['rtm'] or 0}")

    @auction.command(name="players")
    async def players(self, ctx, *, which: str = ""):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction.")
        rows = self.db.execute("SELECT p.*,t.name team FROM auction_players p LEFT JOIN auction_teams t ON t.id=p.team_id WHERE p.auction_id=? ORDER BY p.seq", (a["id"],)).fetchall()
        key = which.strip().lower()
        if key:
            rows = [r for r in rows if key == r["status"]]
        if not rows:
            return await ctx.send("No players match.")
        lines = [f"{r['name']} — " + (f"sold to {r['team']} for {self.short_money(a, r['price'])}" if r["status"] == "sold" else r["status"]) for r in rows]
        for i in range(0, min(len(lines), 100), 25):
            await ctx.send("\n".join(lines[i:i + 25]))

    @auction.command(name="queue")
    async def queue(self, ctx):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction.")
        rows = self.eng.upcoming(a["id"], 10)
        await ctx.send("**Up next**\n" + ("\n".join(f"{i}. {r['name']}" for i, r in enumerate(rows, 1)) or "Queue is empty."))

    @auction.command(name="history")
    async def history(self, ctx, *, player: str = ""):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction.")
        if player:
            p, e = self.eng.find_player(a["id"], player, ("available", "bidding", "sold", "unsold"))
            if e:
                return await ctx.send(e)
        else:
            p = self.eng.current(a) or self.db.execute("SELECT * FROM auction_players WHERE auction_id=? AND bids>0 ORDER BY seq DESC LIMIT 1", (a["id"],)).fetchone()
        if not p:
            return await ctx.send("No bids yet.")
        rows = list(reversed(self.eng.bids_for(a["id"], p["id"], 15)))
        text = "\n".join(f"{r['team']} — {self.money(a, r['amount'])}" for r in rows) or "No bids."
        await ctx.send(embed=discord.Embed(title=f"Bids for {p['name']}", description=text, color=GOLD))

    @auction.command(name="top")
    async def top(self, ctx):
        a = self.eng.latest(ctx.guild.id) if ctx.guild else None
        if not a:
            return await ctx.send("No auction.")
        rows = self.db.execute("SELECT p.*,t.name team FROM auction_players p JOIN auction_teams t ON t.id=p.team_id WHERE p.auction_id=? AND p.status='sold' AND p.retained=0 ORDER BY p.price DESC LIMIT 10", (a["id"],)).fetchall()
        jumps = self.db.execute("SELECT p.*,t.name team FROM auction_players p JOIN auction_teams t ON t.id=p.team_id WHERE p.auction_id=? AND p.status='sold' AND p.retained=0 AND p.base>0 ORDER BY (1.0*p.price/p.base) DESC LIMIT 5", (a["id"],)).fetchall()
        e = discord.Embed(title=f"💰 {a['name']} — records", color=GOLD)
        e.add_field(name="Most expensive", value="\n".join(f"{i}. **{r['name']}** → {r['team']} — {self.money(a, r['price'])}" for i, r in enumerate(rows, 1)) or "No sales yet.", inline=False)
        if jumps:
            e.add_field(name="Biggest jump over base", value="\n".join(f"{r['name']} — {r['price'] / r['base']:.1f}x ({self.short_money(a, r['base'])} → {self.short_money(a, r['price'])})" for r in jumps), inline=False)
        await ctx.send(embed=e)

    @auction.command(name="export")
    async def export(self, ctx):
        if not await self.need_staff(ctx):
            return
        a = self.eng.latest(ctx.guild.id)
        if not a:
            return await ctx.send("No auction.")
        data = self.eng.export_csv(a["id"]).encode("utf-8")
        await ctx.send("Full results and bid log:", file=discord.File(io.BytesIO(data), filename=f"auction_{a['id']}.csv"))


async def setup(bot):
    await bot.add_cog(Auction(bot))
