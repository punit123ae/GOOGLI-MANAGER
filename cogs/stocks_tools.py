"""Stock tools: compare two stocks and get buy / sell advice.

+cs <player> vs <player>         compare two stocks side by side (aliases +comparestocks, +cstock)
+pricing                         everything that moves a price, with live numbers
+hot                             the five hottest and coldest stocks by recent form
+pricehistory <player>           match-by-match price history of one stock (+ph)
+watch [<player>|remove <player>] your watchlist with price change since you added each stock
+advice [low|balanced|high] [balance|free]
                                 the stock advisor: asks how much risk you want and whether to plan around your
                                 coin balance, then shows what to buy and which of your shares to sell or hold

The advisor reads each stock's recent form (last three moves), consistency, how swingy it is and where its price
sits against the base price. Low risk favours steady, cheap-ish stocks and sells early; high risk chases hot form and
holds longer. It is a guide built from match stats, not a promise.
"""
import io
import math
import re
import statistics

import discord
from discord.ext import commands

from .h2h import on_cooldown
from .stocks import fee_for
from .stocks_tools_image import render_advice_png, render_compare_png

RISKS = {"low": "low", "safe": "low", "careful": "low", "balanced": "balanced", "medium": "balanced", "mid": "balanced",
         "normal": "balanced", "high": "high", "risk": "high", "risky": "high", "bold": "high"}
MODES = {"balance": "balance", "mybalance": "balance", "budget": "balance", "coins": "balance",
         "free": "free", "any": "free", "nobalance": "free", "ignore": "free", "all": "free"}
# weights for: recent momentum, last game, swinginess, consistency, cheapness vs base, games played
WEIGHTS = {"low": {"mom": 0.6, "last": 0.2, "vol": -1.0, "cons": 1.0, "cheap": 0.7, "games": 0.3},
           "balanced": {"mom": 0.9, "last": 0.4, "vol": -0.2, "cons": 0.5, "cheap": 0.5, "games": 0.1},
           "high": {"mom": 1.2, "last": 0.8, "vol": 0.7, "cons": 0.2, "cheap": 0.3, "games": 0.0}}
PLAN = {"low": {"spend": 0.70, "picks": 5, "cap": 0.25, "free_qty": 2},
        "balanced": {"spend": 0.85, "picks": 4, "cap": 0.35, "free_qty": 3},
        "high": {"spend": 1.00, "picks": 3, "cap": 0.55, "free_qty": 99}}
SELL_RULES = {"low": (5.0, -4.0), "balanced": (10.0, -8.0), "high": (18.0, -14.0)}      # take profit %, stop loss %
TAGS = {"mom": ("HOT FORM", (62, 224, 172)), "last": ("JUST SURGED", (100, 185, 255)),
        "cons": ("CONSISTENT", (170, 130, 255)), "cheap": ("ROOM TO RISE", (255, 206, 90)),
        "vol": ("BIG SWINGS", (255, 150, 90)), "steady": ("STEADY", (170, 130, 255)),
        "games": ("PROVEN", (100, 185, 255))}
REASON = {"mom": "better recent form", "last": "a stronger last game", "cons": "a steadier price",
          "cheap": "more room to rise from its base price", "vol": "bigger swings", "games": "a longer track record"}


def _changes(stock, base):
    out, prev = [], float(base)
    for price in stock["history"]:
        out.append((price - prev) / prev * 100 if prev else 0.0)
        prev = price
    return out


def features(stock, base):
    ch = _changes(stock, base)
    recent = ch[-6:]
    return {"mom": sum(ch[-3:]), "last": ch[-1] if ch else 0.0,
            "vol": statistics.pstdev(recent) if len(recent) > 1 else 0.0,
            "cons": sum(1 for x in ch[-5:] if x > 0) / max(1, len(ch[-5:])),
            "cheap": -math.log(max(stock["price"], 1) / max(base, 1)) * 100, "games": min(stock["games"], 10)}


def zscores(table):
    """{uid: {feature: z}} measured against the whole market."""
    out = {uid: {} for uid in table}
    for name in WEIGHTS["low"]:
        values = [f[name] for f in table.values()]
        mean = sum(values) / len(values)
        sd = statistics.pstdev(values) if len(values) > 1 else 0.0
        for uid, f in table.items():
            out[uid][name] = (f[name] - mean) / sd if sd > 1e-9 else 0.0
    return out


def score_of(z, risk):
    w = WEIGHTS[risk]
    return sum(w[k] * z[k] for k in w)


def tags_for(z, risk):
    """The two or three reasons that pushed this stock up the list."""
    w = WEIGHTS[risk]
    contrib = sorted(((w[k] * z[k], k) for k in w), reverse=True)
    out = []
    for value, key in contrib:
        if value <= 0.15 or len(out) >= 3:
            break
        if key == "vol" and w["vol"] < 0:
            out.append(TAGS["steady"])
        else:
            out.append(TAGS[key])
    return out or [TAGS["games"]]


def cost_of(price, qty, fee_pct):
    amount = price * qty
    return amount + fee_for(amount, fee_pct)


class AdviceView(discord.ui.View):
    """Risk and balance choices for the advisor. Only the person who ran the command can use it."""

    def __init__(self, cog, ctx, risk=None, mode="balance"):
        super().__init__(timeout=300)
        self.cog, self.ctx, self.risk, self.mode = cog, ctx, risk, mode
        self.message = None
        self._styles()

    def _styles(self):
        for item in self.children:
            tag = item.custom_id or ""
            if tag.startswith("risk:"):
                item.style = discord.ButtonStyle.success if tag[5:] == self.risk else discord.ButtonStyle.secondary
            elif tag.startswith("mode:"):
                item.style = discord.ButtonStyle.primary if tag[5:] == self.mode else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("This advisor belongs to someone else. Run `+advice` for your own.",
                                                    ephemeral=True)
            return False
        return True

    async def _pick(self, interaction, risk=None, mode=None):
        if risk:
            self.risk = risk
        if mode:
            self.mode = mode
        self._styles()
        if self.risk is None:
            return await interaction.response.edit_message(view=self)
        await interaction.response.defer()
        try:
            png = await self.cog.build_png(self.ctx.guild, self.ctx.author, self.risk, self.mode)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            print(f"[stocktools] advice failed: {type(exc).__name__}: {exc}", flush=True)
            return await interaction.followup.send("I couldn't draw the advice. Check the bot logs.", ephemeral=True)
        await interaction.edit_original_response(content=None, embed=None, view=self,
                                                 attachments=[discord.File(io.BytesIO(png), filename="advice.png")])

    @discord.ui.button(label="Low risk", emoji="🛡️", custom_id="risk:low", row=0)
    async def low(self, interaction, button):
        await self._pick(interaction, risk="low")

    @discord.ui.button(label="Balanced", emoji="⚖️", custom_id="risk:balanced", row=0)
    async def balanced(self, interaction, button):
        await self._pick(interaction, risk="balanced")

    @discord.ui.button(label="High risk", emoji="🔥", custom_id="risk:high", row=0)
    async def high(self, interaction, button):
        await self._pick(interaction, risk="high")

    @discord.ui.button(label="Plan around my balance", emoji="💰", custom_id="mode:balance", row=1)
    async def balance(self, interaction, button):
        await self._pick(interaction, mode="balance")

    @discord.ui.button(label="Ignore my balance", emoji="🌐", custom_id="mode:free", row=1)
    async def free(self, interaction, button):
        await self._pick(interaction, mode="free")

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class StockTools(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.db.execute("CREATE TABLE IF NOT EXISTS stock_watch (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, "
                       "player_id INTEGER NOT NULL, price INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id, player_id))")
        bot.db.commit()

    @property
    def stocks(self):
        return self.bot.get_cog("Stocks")

    # ------------------------------------------------------------------ +cs
    @staticmethod
    def _split_pair(text):
        text = text.strip()
        for sep in ("|", " vs ", " VS ", " v ", ","):
            if sep in text:
                a, b = [x.strip() for x in text.split(sep, 1)]
                return a, b
        mentions = re.findall(r"<@!?\d+>", text)
        if len(mentions) == 2:
            return mentions[0], mentions[1]
        parts = text.split()
        if len(parts) == 2:
            return parts[0], parts[1]
        return None, None

    @commands.command(name="cs", aliases=["comparestocks", "comparestock", "cstock", "stockcompare"])
    @commands.guild_only()
    async def cs(self, ctx, *, text: str = ""):
        """Compare two stocks side by side: +cs <player> vs <player>"""
        stocks = self.stocks
        if stocks is None:
            return await ctx.reply("The stock market isn't loaded.", mention_author=False)
        first, second = self._split_pair(text)
        if not first or not second:
            return await ctx.reply("Usage: `+cs <player> vs <player>`, for example `+cs Moonlight vs Raven`. "
                                   "Use `|`, `vs` or a comma between the two (names, tickers or mentions).",
                                   mention_author=False)
        market, S = stocks._market(ctx.guild.id)
        if not market:
            return await stocks._empty(ctx)
        tickers = stocks._tickers(ctx.guild, market)
        found = []
        for query in (first, second):
            uid, error = stocks._find(ctx.guild, market, tickers, query)
            if error:
                return await ctx.reply(error, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            found.append(uid)
        if found[0] == found[1]:
            return await ctx.reply("Pick two different players to compare.", mention_author=False)
        wait = on_cooldown(ctx.author.id)
        if wait:
            return await ctx.reply(f"Please wait {wait:.0f}s before drawing another image.", mention_author=False)
        async with ctx.typing():
            try:
                png = await self._compare_png(ctx.guild, market, S, tickers, found[0], found[1])
                await stocks._send_png(ctx, png, "compare.png")
            except Exception as exc:
                import traceback
                traceback.print_exc()
                print(f"[stocktools] compare failed: {type(exc).__name__}: {exc}", flush=True)
                await ctx.reply("I couldn't draw the comparison. Check the bot logs.", mention_author=False)

    async def _compare_png(self, guild, market, S, tickers, ua, ub):
        stocks = self.stocks
        base = S["base_price"]
        table = {u: features(s, base) for u, s in market.items()}
        z = zscores(table)
        held = stocks._held_totals(guild.id)
        avatars = await stocks._avatars(guild, {ua, ub})

        def side(uid):
            s = market[uid]
            return {"name": stocks._name(guild, uid), "ticker": tickers[uid], "avatar": avatars.get(uid),
                    "price": s["price"], "change": s["change"], "games": s["games"], "history": s["history"][-20:],
                    "unit": cost_of(s["price"], 1, S["fee_pct"])}

        sa, sb = market[ua], market[ub]

        def sr(s):
            return s["runs"] / s["balls"] * 100 if s["balls"] else 0.0

        def eco(s):
            return s["conceded"] / s["bowled"] * 6 if s["bowled"] else 0.0

        both_bowl = sa["bowled"] > 0 and sb["bowled"] > 0
        rows = [("PRICE", sa["price"], sb["price"], f"{sa['price']:,}", f"{sb['price']:,}", "flat"),
                ("LAST GAME", sa["change"], sb["change"], f"{sa['change']:+.1f}%", f"{sb['change']:+.1f}%", "hi"),
                ("FORM (LAST 3)", table[ua]["mom"], table[ub]["mom"], f"{table[ua]['mom']:+.1f}%", f"{table[ub]['mom']:+.1f}%", "hi"),
                ("GAMES", sa["games"], sb["games"], str(sa["games"]), str(sb["games"]), "flat"),
                ("RUNS", sa["runs"], sb["runs"], str(sa["runs"]), str(sb["runs"]), "hi"),
                ("STRIKE RATE", sr(sa), sr(sb), f"{sr(sa):.0f}", f"{sr(sb):.0f}", "hi"),
                ("WICKETS", sa["wickets"], sb["wickets"], str(sa["wickets"]), str(sb["wickets"]), "hi"),
                ("ECONOMY", eco(sa), eco(sb), f"{eco(sa):.1f}" if sa["bowled"] else "-", f"{eco(sb):.1f}" if sb["bowled"] else "-",
                 "lo" if both_bowl else "flat"),
                ("CATCHES", sa.get("catches", 0), sb.get("catches", 0), str(sa.get("catches", 0)), str(sb.get("catches", 0)), "hi"),
                ("SHARES LEFT", max(0, S["supply"] - held.get(ua, 0)), max(0, S["supply"] - held.get(ub, 0)),
                 str(max(0, S["supply"] - held.get(ua, 0))), str(max(0, S["supply"] - held.get(ub, 0))), "flat")]
        score_a, score_b = score_of(z[ua], "balanced"), score_of(z[ub], "balanced")
        gap = score_a - score_b
        if abs(gap) < 0.25:
            verdict = {"name": "A DEAD HEAT", "reason": "Both stocks look equally good on form, steadiness and price",
                       "side": None}
        else:
            win, lose = (ua, ub) if gap > 0 else (ub, ua)
            w = WEIGHTS["balanced"]
            edge = max(w, key=lambda k: w[k] * (z[win][k] - z[lose][k]))
            verdict = {"name": stocks._name(guild, win), "side": "a" if win == ua else "b",
                       "reason": f"{tickers[win]} has {REASON[edge]}"}
        verdict["ticker"] = ""
        verdict["a_score"], verdict["b_score"] = score_a, score_b
        return await stocks._draw(render_compare_png, {"guild": guild.name, "a": side(ua), "b": side(ub),
                                                       "rows": rows, "verdict": verdict})

    # ------------------------------------------------------------------ +pricing
    @commands.command(name="pricing", aliases=["howprice", "stockrules", "pricerules", "whatcounts"])
    @commands.guild_only()
    async def pricing(self, ctx):
        """Everything that moves a stock price, with this server's live numbers."""
        stocks = self.stocks
        S = stocks._settings(ctx.guild.id)
        embed = discord.Embed(title="📊 What moves a stock price", color=0x1ABC9C, description=(
            f"Every player starts at **{S['base_price']:,}**. After each match the price changes by these coin rules "
            f"(no averages): gains add, losses take away. It never drops below **{S['min_price']:,}**"
            + (f" and stays within **{S['price_spread']:g}%** of the base (moves slow down near the edge)." if S.get("price_spread") else ".")))
        embed.add_field(name="🏏 Batting", value=(
            f"• **{S['run_threshold']} runs or more**: **{S['per_run']:g}** coins for every run\n"
            f"• **Under {S['run_threshold']} runs**: **{S['run_low']:g}** coins for every run\n"
            f"• **Out cheaply**: -{S['pen_u20']:g} (10-19), -{S['pen_u10']:g} (5-9), -{S['pen_u5']:g} (1-4)\n"
            f"• **Duck** (out for 0): -{S['duck_penalty']:g}\n"
            f"• **Batting average** (after 3 innings): +{S['bat_avg_bonus']:g} at 30+, +{S['bat_avg_bonus'] / 2:g} at 20+, "
            f"-{S['bat_avg_bonus'] / 2:g} under 10"), inline=False)
        embed.add_field(name="🎯 Bowling", value=(
            f"• **Wicket**: +{S['per_wicket']:g} each\n"
            f"• **Runs conceded**: -{S['run_conceded']:g} each\n"
            f"• **Strike rate** (balls per wicket): under 6 = +{S['bowl_sr_bonus']:g}, under 9 = +{S['bowl_sr_bonus'] / 2:g}, "
            f"18+ or no wicket = -{S['bowl_sr_bonus'] / 2:g}\n"
            f"• **Economy** (2+ overs): 6 or less = +{S['eco_bonus']:g}, 8 or less = +{S['eco_bonus'] / 2:g}, "
            f"10+ = -{S['eco_bonus'] / 2:g}, 12+ = -{S['eco_bonus']:g}"), inline=False)
        embed.add_field(name="🧤 Fielding", value=(
            f"• **Catch**: +{S['catch_bonus']:g} each\n"
            f"• **Dropped catch**: -{S['drop_penalty']:g} each"), inline=False)
        embed.add_field(name="💱 Trading", value=(
            f"• **{S['supply']}** shares exist of each player, you can hold **{S['max_per_user']}** of one\n"
            f"• **{S['fee_pct']:g}%** fee on every buy and sell\n"
            f"• You start with **{S['start_cash']:,}** coins"), inline=False)
        embed.set_footer(text="+stock <player> shows where one price came from  •  +cs compare  •  +advice picks")
        await ctx.reply(embed=embed, mention_author=False)

    # ------------------------------------------------------------------ +hot
    @commands.command(name="hot", aliases=["hotcold", "stockform", "trending"])
    @commands.guild_only()
    async def hot(self, ctx):
        """The stocks in the best and the worst form over their last three matches."""
        stocks = self.stocks
        market, S = stocks._market(ctx.guild.id)
        if not market:
            return await stocks._empty(ctx)
        tickers = stocks._tickers(ctx.guild, market)
        base = S["base_price"]
        form = {u: features(s, base)["mom"] for u, s in market.items() if s["games"] >= 2}
        if not form:
            return await ctx.reply("Not enough matches yet: stocks need at least 2 games.", mention_author=False)
        order = sorted(form, key=lambda u: (-form[u], u))

        def line(u):
            s = market[u]
            return (f"`{tickers[u]:<5}` **{stocks._name(ctx.guild, u)}**: {form[u]:+.1f}% over 3 games "
                    f"(price {s['price']:,})")
        embed = discord.Embed(title="🔥 Hot and ❄️ cold stocks", color=0xF39C12)
        embed.add_field(name="🔥 Hottest form", value="\n".join(line(u) for u in order[:5]), inline=False)
        embed.add_field(name="❄️ Coldest form", value="\n".join(line(u) for u in reversed(order[-5:])), inline=False)
        embed.set_footer(text="Form = how much the price moved over the last 3 matches. Try +advice for picks.")
        await ctx.reply(embed=embed, mention_author=False)

    # ------------------------------------------------------------------ +pricehistory
    @commands.command(name="pricehistory", aliases=["ph", "stockhistory", "phistory"])
    @commands.guild_only()
    async def pricehistory(self, ctx, *, player: str = ""):
        """Match-by-match price history of one stock: +pricehistory <player>"""
        stocks = self.stocks
        market, S = stocks._market(ctx.guild.id)
        if not market:
            return await stocks._empty(ctx)
        if not player.strip():
            return await ctx.reply("Usage: `+pricehistory <player>`", mention_author=False)
        tickers = stocks._tickers(ctx.guild, market)
        uid, error = stocks._find(ctx.guild, market, tickers, player.strip())
        if error:
            return await ctx.reply(error, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        s = market[uid]
        rows, prev = [], S["base_price"]
        for i, price in enumerate(s["history"], 1):
            pct = (price - prev) / prev * 100 if prev else 0.0
            rows.append(f"`{i:>2}` {'🟢' if price > prev else '🔴' if price < prev else '⚪'} "
                        f"{price:,} ({price - prev:+,}, {pct:+.1f}%)")
            prev = price
        top, low = max(s["history"]), min(s["history"])
        embed = discord.Embed(title=f"📜 {stocks._name(ctx.guild, uid)} ({tickers[uid]}) price history",
                              description="\n".join(rows[-15:]), color=0x3498DB)
        embed.set_footer(text=f"Now {s['price']:,}  •  High {top:,}  •  Low {low:,}  •  Start {S['base_price']:,}"
                              f"{'  •  last 15 matches shown' if len(rows) > 15 else ''}")
        await ctx.reply(embed=embed, mention_author=False)

    # ------------------------------------------------------------------ +watch
    @commands.command(name="watch", aliases=["watchlist", "wl", "follow"])
    @commands.guild_only()
    async def watch(self, ctx, action: str = "", *, player: str = ""):
        """Your watchlist: +watch <player> to add, +watch remove <player>, +watch to see it with price changes."""
        stocks = self.stocks
        market, S = stocks._market(ctx.guild.id)
        if not market:
            return await stocks._empty(ctx)
        db, gid, me = self.bot.db, ctx.guild.id, ctx.author.id
        tickers = stocks._tickers(ctx.guild, market)
        word = action.casefold()
        removing = word in ("remove", "rm", "delete", "del", "unwatch")
        adding = word in ("add", "+")
        query = player.strip() if (removing or adding) else f"{action} {player}".strip()
        if query:
            uid, error = stocks._find(ctx.guild, market, tickers, query)
            if error:
                return await ctx.reply(error, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
            name = stocks._name(ctx.guild, uid)
            if removing:
                db.execute("DELETE FROM stock_watch WHERE guild_id=? AND user_id=? AND player_id=?", (gid, me, uid))
                db.commit()
                return await ctx.reply(f"Removed **{name}** from your watchlist.", mention_author=False,
                                       allowed_mentions=discord.AllowedMentions.none())
            count = db.execute("SELECT COUNT(*) FROM stock_watch WHERE guild_id=? AND user_id=?", (gid, me)).fetchone()[0]
            if count >= 15:
                return await ctx.reply("Your watchlist is full (15). Remove one with `+watch remove <player>`.",
                                       mention_author=False)
            db.execute("INSERT OR REPLACE INTO stock_watch (guild_id, user_id, player_id, price) VALUES (?,?,?,?)",
                       (gid, me, uid, market[uid]["price"]))
            db.commit()
            return await ctx.reply(f"👀 Watching **{name}** from **{market[uid]['price']:,}**. "
                                   "`+watch` shows how it has moved since.", mention_author=False,
                                   allowed_mentions=discord.AllowedMentions.none())
        rows = db.execute("SELECT player_id, price FROM stock_watch WHERE guild_id=? AND user_id=?", (gid, me)).fetchall()
        rows = [(int(r[0]), int(r[1])) for r in rows if int(r[0]) in market]
        if not rows:
            return await ctx.reply("Your watchlist is empty. Add a stock with `+watch <player>`.", mention_author=False)
        lines = []
        for uid, start in rows:
            s = market[uid]
            pct = (s["price"] - start) / start * 100 if start else 0.0
            lines.append(f"{'🟢' if pct > 0 else '🔴' if pct < 0 else '⚪'} `{tickers[uid]:<5}` "
                         f"**{stocks._name(ctx.guild, uid)}**: {s['price']:,} "
                         f"({pct:+.1f}% since you added it at {start:,}, last game {s['change']:+.1f}%)")
        embed = discord.Embed(title="👀 Your watchlist", description="\n".join(lines), color=0x9B59B6)
        embed.set_footer(text="+watch <player> adds  •  +watch remove <player> removes")
        await ctx.reply(embed=embed, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    # ------------------------------------------------------------------ +advice
    def advise(self, guild, user, risk, mode):
        """The advisor's picks as plain data (no images)."""
        stocks = self.stocks
        market, S = stocks._market(guild.id)
        base, fee = S["base_price"], S["fee_pct"]
        tickers = stocks._tickers(guild, market)
        table = {u: features(s, base) for u, s in market.items()}
        z = zscores(table)
        account = stocks._account(guild.id, user.id, S)
        stocks.bot.db.commit()
        cash = int(account["cash"])
        holdings = {int(h["player_id"]): h for h in stocks._holdings(guild.id, user.id)}
        totals = stocks._held_totals(guild.id)
        plan = PLAN[risk]

        ranked = []
        for uid, s in market.items():
            have = int(holdings[uid]["shares"]) if uid in holdings else 0
            room = min(S["max_per_user"] - have, S["supply"] - totals.get(uid, 0))
            if room <= 0 or s["games"] < 1:
                continue
            ranked.append((score_of(z[uid], risk), uid, room))
        ranked.sort(key=lambda item: (-item[0], item[1]))

        buys, spent = [], 0
        no_buy = None
        if mode == "balance":
            budget = cash * plan["spend"]
            remaining = budget
            for score, uid, room in ranked:
                if len(buys) >= plan["picks"]:
                    break
                if score < -0.3:
                    break
                price = market[uid]["price"]
                if cost_of(price, 1, fee) > remaining:
                    continue
                cap_cash = min(remaining, cash * plan["cap"])
                qty = 1
                while qty < room and cost_of(price, qty + 1, fee) <= max(cap_cash, cost_of(price, 1, fee)):
                    qty += 1
                cost = cost_of(price, qty, fee)
                remaining -= cost
                spent += cost
                buys.append((uid, qty, cost, score))
            if not buys:
                no_buy = "NOT ENOUGH COINS: SELL A SHARE FIRST" if cash < min(
                    (cost_of(market[u]["price"], 1, fee) for _s, u, _r in ranked), default=0) else "NO STRONG BUYS RIGHT NOW"
        else:
            for score, uid, room in ranked[:5]:
                qty = max(1, min(room, plan["free_qty"]))
                buys.append((uid, qty, cost_of(market[uid]["price"], qty, fee), score))
            if not buys:
                no_buy = "NO STOCKS WITH ROOM LEFT"

        take_profit, stop_loss = SELL_RULES[risk]
        ceiling = base * S["price_range"] * 0.85 if S.get("price_range") else float("inf")
        sells = []
        for uid, h in holdings.items():
            s = market.get(uid)
            if s is None:
                continue
            shares, paid = int(h["shares"]), int(h["cost"])
            value = shares * s["price"]
            pl = value - paid
            pl_pct = pl / paid * 100 if paid else 0.0
            mom = table[uid]["mom"]
            if pl_pct >= take_profit * 2:
                action, why, urgency = "SELL", f"Lock in a big gain: up {pl_pct:.0f}% on what you paid", 3
            elif pl_pct >= take_profit and mom <= 1.0:
                action, why, urgency = "SELL", f"Take profit: up {pl_pct:.0f}% and momentum is cooling", 3
            elif s["price"] >= ceiling:
                action, why, urgency = "SELL", "Near the price ceiling, little room left to climb", 2
            elif pl_pct <= stop_loss and mom < 0:
                action, why, urgency = "SELL", f"Cut the loss: down {abs(pl_pct):.0f}% and still falling", 2
            elif mom > 1.0:
                action, why, urgency = "HOLD", "Still rising: let it run", 0
            elif pl_pct < 0 and mom >= 0:
                action, why, urgency = "HOLD", "Down but recovering: give it time", 0
            else:
                action, why, urgency = "HOLD", "Steady, no reason to sell yet", 0
            sells.append({"uid": uid, "shares": shares, "pl": pl, "pl_pct": pl_pct, "action": action, "why": why,
                          "urgency": urgency})
        sells.sort(key=lambda r: (-r["urgency"], -abs(r["pl_pct"]), r["uid"]))
        return {"cash": cash, "tickers": tickers, "market": market, "z": z, "buys": buys, "spent": spent,
                "sells": sells, "no_buy": no_buy, "has_holdings": bool(holdings), "risk": risk, "mode": mode}

    async def build_png(self, guild, user, risk, mode):
        stocks = self.stocks
        a = self.advise(guild, user, risk, mode)
        market, tickers, z = a["market"], a["tickers"], a["z"]
        uids = {b[0] for b in a["buys"]} | {s["uid"] for s in a["sells"][:5]} | {user.id}
        avatars = await stocks._avatars(guild, uids)
        buys = []
        for uid, qty, cost, score in a["buys"]:
            s = market[uid]
            buys.append({"name": stocks._name(guild, uid), "ticker": tickers[uid], "avatar": avatars.get(uid),
                         "price": s["price"], "qty": qty, "cost": cost, "score": score,
                         "tags": tags_for(z[uid], risk),
                         "note": f"{qty} SHARE{'S' if qty != 1 else ''} + {stocks._settings(guild.id)['fee_pct']:g}% FEE"})
        sells = [{"name": stocks._name(guild, s["uid"]), "ticker": tickers[s["uid"]], "avatar": avatars.get(s["uid"]),
                  "shares": s["shares"], "pl": s["pl"], "pl_pct": s["pl_pct"], "action": s["action"], "why": s["why"]}
                 for s in a["sells"][:5]]
        balance = mode == "balance"
        data = {"guild": guild.name, "user": {"name": user.name, "avatar": avatars.get(user.id)}, "risk": risk,
                "mode": mode, "cash": a["cash"], "plan_cost": a["spent"] if balance else None,
                "left": a["cash"] - a["spent"] if balance else None, "buys": buys, "sells": sells,
                "no_buy": a["no_buy"], "has_holdings": a["has_holdings"]}
        return await stocks._draw(render_advice_png, data)

    @commands.command(name="advice", aliases=["advisor", "stockadvice", "stockadvisor", "suggeststocks", "whattobuy"])
    @commands.guild_only()
    async def advice(self, ctx, *, text: str = ""):
        """Stock advisor: pick low / balanced / high risk and plan around your balance or not."""
        stocks = self.stocks
        if stocks is None:
            return await ctx.reply("The stock market isn't loaded.", mention_author=False)
        market, _S = stocks._market(ctx.guild.id)
        if not market:
            return await stocks._empty(ctx)
        risk, mode = None, "balance"
        for word in re.split(r"[\s,]+", text.casefold()):
            word = word.strip()
            if word in RISKS:
                risk = RISKS[word]
            elif word in MODES:
                mode = MODES[word]
        view = AdviceView(self, ctx, risk, mode)
        if risk is None:
            embed = discord.Embed(
                title="📈 Stock Advisor",
                description=("**Do you want to take risks, or play it safe?**\n"
                             "🛡️ **Low risk**: steady stocks, take profit early\n"
                             "⚖️ **Balanced**: a mix of form and safety\n"
                             "🔥 **High risk**: chase hot form, hold for bigger gains\n\n"
                             "**Should I plan around your balance?**\n"
                             "💰 **Plan around my balance**: only what you can afford, split across stocks\n"
                             "🌐 **Ignore my balance**: the best stocks overall, whatever they cost\n\n"
                             "Pick a risk level below to see your picks."),
                color=0x2ECC71)
            view.message = await ctx.reply(embed=embed, view=view, mention_author=False)
            return
        wait = on_cooldown(ctx.author.id)
        if wait:
            return await ctx.reply(f"Please wait {wait:.0f}s before drawing another image.", mention_author=False)
        async with ctx.typing():
            try:
                png = await self.build_png(ctx.guild, ctx.author, risk, mode)
            except Exception as exc:
                import traceback
                traceback.print_exc()
                print(f"[stocktools] advice failed: {type(exc).__name__}: {exc}", flush=True)
                return await ctx.reply("I couldn't draw the advice. Check the bot logs.", mention_author=False)
            view.message = await ctx.reply(file=discord.File(io.BytesIO(png), filename="advice.png"), view=view,
                                           mention_author=False)


async def setup(bot):
    await bot.add_cog(StockTools(bot))
