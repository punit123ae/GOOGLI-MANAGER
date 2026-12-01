"""Ball-by-ball match tracking, step 1: capture everything Hand Cricket posts, losslessly.

Accuracy comes first. Before any ball is interpreted, every Hand Cricket message in a tracked channel is saved exactly
as Discord sent it (text, embeds as raw JSON, every edit) with its timestamp. Nothing is guessed or dropped, so the
ball parser can be written and checked against real matches and re-run on the saved data at any time.

+balltrack start [label]   start capturing in this channel          (owner / whitelisted)
+balltrack stop            stop capturing here (saved data is kept)
+balltrack status          which channels are tracked, how much is saved
+balltrack sample [n]      show the last n captured messages as plain text
+balltrack export [all]    send the raw capture of this channel (or every channel) as a JSON file
+balltrack check           read the saved Match Status versions as balls and verify them (totals, strike, gaps)
+balltrack balls           the ball-by-ball list of this channel as a CSV file
+balltrack clear           delete this channel's saved capture
"""
import hashlib
import io
import json
import time

import discord
from discord.ext import commands

from . import ballparse
from .utility import owner_or_whitelisted

HANDCRICKET_BOT_ID = 753191385296928808


def embed_text(embed):
    """Readable text of one raw embed dict."""
    parts = [embed.get("title") or "", embed.get("description") or ""]
    for field in embed.get("fields") or []:
        parts.append(f"[{field.get('name', '')}] {field.get('value', '')}")
    footer = (embed.get("footer") or {}).get("text")
    if footer:
        parts.append(f"(footer) {footer}")
    return "\n".join(p for p in parts if p)


class BallTrack(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        db = bot.db
        db.execute("CREATE TABLE IF NOT EXISTS ball_channels (guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL, "
                   "label TEXT, started_by INTEGER, started_at REAL, active INTEGER NOT NULL DEFAULT 1, "
                   "PRIMARY KEY (guild_id, channel_id))")
        db.execute("CREATE TABLE IF NOT EXISTS ball_raw (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, "
                   "channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL, kind TEXT NOT NULL, ts REAL NOT NULL, "
                   "content TEXT, embeds TEXT, components TEXT, digest TEXT NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_ball_raw_channel ON ball_raw(channel_id, id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_ball_raw_message ON ball_raw(message_id, id)")
        db.commit()
        self.active = {int(r["channel_id"]) for r in db.execute("SELECT channel_id FROM ball_channels WHERE active=1")}

    # ------------------------------------------------------------------ capture
    def _save(self, guild_id, channel_id, message_id, kind, content, embeds, components):
        digest = hashlib.sha1(json.dumps([content, embeds, components], sort_keys=True).encode()).hexdigest()
        db = self.bot.db
        last = db.execute("SELECT digest FROM ball_raw WHERE message_id=? ORDER BY id DESC LIMIT 1", (message_id,)).fetchone()
        if last and last["digest"] == digest:
            return False                                        # an edit that changed nothing we can see
        db.execute("INSERT INTO ball_raw (guild_id, channel_id, message_id, kind, ts, content, embeds, components, digest) "
                   "VALUES (?,?,?,?,?,?,?,?,?)",
                   (guild_id, channel_id, message_id, kind, time.time(), content or "", json.dumps(embeds),
                    json.dumps(components), digest))
        db.commit()
        return True

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.id != HANDCRICKET_BOT_ID or not message.guild or message.channel.id not in self.active:
            return
        try:
            comps = [c.to_dict() for c in getattr(message, "components", [])]
        except Exception:
            comps = []
        self._save(message.guild.id, message.channel.id, message.id, "create", message.content,
                   [e.to_dict() for e in message.embeds], comps)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if payload.channel_id not in self.active:
            return
        data = payload.data or {}
        author = (data.get("author") or {}).get("id")
        if author is None or int(author) != HANDCRICKET_BOT_ID:
            return
        guild_id = payload.guild_id or int(data.get("guild_id") or 0)
        self._save(guild_id, payload.channel_id, payload.message_id, "edit", data.get("content"),
                   data.get("embeds") or [], data.get("components") or [])

    # ------------------------------------------------------------------ commands
    @commands.group(name="balltrack", aliases=["bbb", "ballby"], invoke_without_command=True)
    @commands.guild_only()
    async def balltrack(self, ctx):
        """Ball-by-ball tracking: start, stop, status, sample, export, clear."""
        await ctx.reply("Use `+balltrack start [label]`, `stop`, `status`, `sample [n]`, `export [all]` or `clear`.",
                        mention_author=False)

    async def _allowed(self, ctx):
        if await owner_or_whitelisted(ctx, "balltrack"):
            return True
        await ctx.reply("❌ You are not allowed to use this command.", mention_author=False)
        return False

    @balltrack.command(name="start")
    async def bt_start(self, ctx, *, label: str = ""):
        if not await self._allowed(ctx):
            return
        self.bot.db.execute("INSERT INTO ball_channels (guild_id, channel_id, label, started_by, started_at, active) "
                            "VALUES (?,?,?,?,?,1) ON CONFLICT(guild_id, channel_id) DO UPDATE SET active=1, "
                            "label=excluded.label, started_by=excluded.started_by, started_at=excluded.started_at",
                            (ctx.guild.id, ctx.channel.id, label.strip()[:60], ctx.author.id, time.time()))
        self.bot.db.commit()
        self.active.add(ctx.channel.id)
        await ctx.reply("✅ Ball-by-ball capture started in this channel. Every Hand Cricket message and edit here is "
                        "now saved exactly as sent. Play the match, then use `+balltrack status` / `export`.",
                        mention_author=False)

    @balltrack.command(name="stop")
    async def bt_stop(self, ctx):
        if not await self._allowed(ctx):
            return
        self.bot.db.execute("UPDATE ball_channels SET active=0 WHERE guild_id=? AND channel_id=?",
                            (ctx.guild.id, ctx.channel.id))
        self.bot.db.commit()
        self.active.discard(ctx.channel.id)
        await ctx.reply("⏹️ Capture stopped in this channel. What was saved is kept.", mention_author=False)

    @balltrack.command(name="status")
    async def bt_status(self, ctx):
        rows = self.bot.db.execute(
            "SELECT c.channel_id, c.label, c.active, COUNT(r.id) AS n, COUNT(DISTINCT r.message_id) AS msgs, "
            "MAX(r.ts) AS last FROM ball_channels c LEFT JOIN ball_raw r ON r.channel_id=c.channel_id "
            "WHERE c.guild_id=? GROUP BY c.channel_id", (ctx.guild.id,)).fetchall()
        if not rows:
            return await ctx.reply("No channels are tracked yet. Use `+balltrack start` in a match channel.",
                                   mention_author=False)
        lines = []
        for r in rows:
            last = f"<t:{int(r['last'])}:R>" if r["last"] else "nothing yet"
            lines.append(f"{'🟢' if r['active'] else '⚪'} <#{r['channel_id']}>{' • ' + r['label'] if r['label'] else ''}: "
                         f"**{r['msgs']}** messages, **{r['n']}** versions, last {last}")
        await ctx.reply("\n".join(lines), mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    @balltrack.command(name="sample")
    async def bt_sample(self, ctx, count: int = 3):
        if not await self._allowed(ctx):
            return
        count = max(1, min(count, 8))
        rows = self.bot.db.execute("SELECT * FROM ball_raw WHERE channel_id=? ORDER BY id DESC LIMIT ?",
                                   (ctx.channel.id, count)).fetchall()
        if not rows:
            return await ctx.reply("Nothing captured in this channel yet.", mention_author=False)
        out = []
        for r in reversed(rows):
            embeds = json.loads(r["embeds"] or "[]")
            body = "\n---\n".join(embed_text(e) for e in embeds) or (r["content"] or "(no text)")
            out.append(f"**#{r['id']}** msg `{r['message_id']}` {r['kind']}\n```\n{body[:700]}\n```")
        await ctx.reply("\n".join(out)[:1950], mention_author=False)

    @balltrack.command(name="export")
    async def bt_export(self, ctx, scope: str = ""):
        if not await self._allowed(ctx):
            return
        if scope.casefold() == "all":
            rows = self.bot.db.execute("SELECT * FROM ball_raw WHERE guild_id=? ORDER BY id", (ctx.guild.id,)).fetchall()
        else:
            rows = self.bot.db.execute("SELECT * FROM ball_raw WHERE channel_id=? ORDER BY id", (ctx.channel.id,)).fetchall()
        if not rows:
            return await ctx.reply("Nothing captured to export.", mention_author=False)
        data = [{"id": r["id"], "channel_id": r["channel_id"], "message_id": r["message_id"], "kind": r["kind"],
                 "ts": r["ts"], "content": r["content"], "embeds": json.loads(r["embeds"] or "[]"),
                 "components": json.loads(r["components"] or "[]")} for r in rows]
        payload = json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8")
        await ctx.reply(f"📦 {len(data)} captured versions.", mention_author=False,
                        file=discord.File(io.BytesIO(payload), filename="balltrack_raw.json"))

    def _versions(self, channel_id):
        rows = self.bot.db.execute("SELECT message_id, ts, embeds FROM ball_raw WHERE channel_id=? ORDER BY id",
                                   (channel_id,)).fetchall()
        return [(int(r["message_id"]), float(r["ts"]), json.loads(r["embeds"] or "[]")) for r in rows]

    @balltrack.command(name="check", aliases=["verify"])
    async def bt_check(self, ctx):
        if not await self._allowed(ctx):
            return
        result = ballparse.analyse(self._versions(ctx.channel.id))
        st = result["stats"]
        if not st["snapshots"]:
            return await ctx.reply("No Match Status versions captured in this channel yet.", mention_author=False)
        learned = ", ".join(f"{k} = {'W' if v[0] == 'wicket' else v[1]}" for k, v in list(result["learned"].items())[:12])
        text = (f"**Ball tracking check**\n"
                f"Match Status versions read: **{st['snapshots']}**  •  balls proven one by one: **{st['balls']}**  •  "
                f"gaps (several balls between two versions): **{st['gaps']}**\n"
                f"Timeline = score checks: ✅ **{st['timeline_ok']}**  ❌ **{st['timeline_bad']}**\n"
                f"Strike-change checks: ✅ **{st['strike_ok']}**  ❌ **{st['strike_bad']}**\n"
                f"Bonus balls (team got more than the batter, like 3+3): **{st['bonus_balls']}**"
                + (f"  •  strike followed the batter's runs **{st['bonus_strike_bat']}**, the team's runs **{st['bonus_strike_team']}**" if st["bonus_balls"] else "") + "\n"
                + (f"Timeline emoji learned: {learned}\n" if learned else "")
                + (f"Emoji I could not decode: {', '.join(list(result['unknown_tokens'])[:8])}\n" if result["unknown_tokens"] else ""))
        problems = result["problems"]
        if problems:
            text += "\n**Problems** (first 8):\n" + "\n".join("• " + p[:180] for p in problems[:8])
            if len(problems) > 8:
                text += f"\n…and {len(problems) - 8} more"
        else:
            text += "\n✅ Nothing wrong found."
        await ctx.reply(text[:1950], mention_author=False)

    @balltrack.command(name="balls")
    async def bt_balls(self, ctx):
        if not await self._allowed(ctx):
            return
        balls = ballparse.analyse(self._versions(ctx.channel.id))["balls"]
        if not balls:
            return await ctx.reply("No balls proven yet. Run `+balltrack check` to see why.", mention_author=False)
        out = ["innings,ball,over,striker,non_striker,bowler,team_runs,bat_runs,bonus,bowler_runs,wicket"]
        for b in balls:
            out.append(",".join(str(x).replace(",", " ") for x in (
                b["innings"], b["ball"], b["over"], b["striker"], b["non_striker"], b["bowler"], b["runs"], b["bat_runs"], b["bonus"], b["bowler_runs"], int(b["wicket"]))))
        await ctx.reply(f"{len(balls)} balls.", mention_author=False,
                        file=discord.File(io.BytesIO("\n".join(out).encode()), filename="balls.csv"))

    @balltrack.command(name="clear")
    async def bt_clear(self, ctx):
        if not await self._allowed(ctx):
            return
        cur = self.bot.db.execute("DELETE FROM ball_raw WHERE channel_id=?", (ctx.channel.id,))
        self.bot.db.commit()
        await ctx.reply(f"🗑️ Deleted {cur.rowcount} saved versions from this channel.", mention_author=False)


async def setup(bot):
    await bot.add_cog(BallTrack(bot))
