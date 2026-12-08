"""Ball-by-ball match tracking, step 1: capture everything Hand Cricket posts, losslessly.

Accuracy comes first. Before any ball is interpreted, every Hand Cricket message in a tracked channel is saved exactly
as Discord sent it (text, embeds as raw JSON, every edit) with its timestamp. Nothing is guessed or dropped, so the
ball parser can be written and checked against real matches and re-run on the saved data at any time.

+balltrack start [label]   start capturing in this channel          (owner / whitelisted)
+balltrack stop            stop capturing here (saved data is kept)
+balltrack status          which channels are tracked, how much is saved
+balltrack sample [n]      show the last n captured messages as plain text
+balltrack matches        list the matches captured in this channel (#1, #2 ...) with score and status
+balltrack export [n|all]  raw capture of match n (default: the latest match) or of the whole channel
+balltrack check [n]       read the saved Match Status versions as balls and verify them (totals, strike, gaps)
+balltrack balls [n]       the ball-by-ball list of this channel as a CSV file
+syncemojis               reply to / forward an old Match Status: reads its timeline emoji in order and learns them
+balltrack emoji remove <id>  delete an emoji you saved
+balltrack emoji           what each timeline emoji means (+balltrack emoji set <id> <runs|W>)
+balltrack clear           delete this channel's saved capture
"""
import asyncio
import hashlib
import io
import json
import logging
import time

import discord
from discord.ext import commands

from . import ballparse
from .report_delivery import DeliveryQueue
from .utility import owner_or_whitelisted

HANDCRICKET_BOT_ID = 753191385296928808
log = logging.getLogger("balltrack")

AUTO_DELAY = 30                       # seconds after the last "match is over" message before the analysis is posted
DEFAULT_CARDS = ["winprob", "usage_bat", "moments", "matchups"]          # one message; the AFK card is added when there was AFK
ALL_CARDS = ["winprob", "overs", "worm", "usage_bat", "usage_bowl", "moments", "matchups", "afk"]
END_SIGNALS = ("match has ended", "match has been abandoned", "raw statistics of the match", "won the game by", "match ended in a tie",
               "match is tied", "match was tied")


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
        db.execute("CREATE TABLE IF NOT EXISTS ball_emoji (emoji_id TEXT PRIMARY KEY, kind TEXT NOT NULL, value INTEGER NOT NULL, "
                   "label TEXT)")
        try:
            db.execute("ALTER TABLE ball_emoji ADD COLUMN label TEXT")
        except Exception:
            pass                                                 # column already there
        db.execute("CREATE TABLE IF NOT EXISTS ball_auto (channel_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, cards TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS ball_posted (channel_id INTEGER NOT NULL, match_start INTEGER NOT NULL, posted_at REAL, "
                   "PRIMARY KEY (channel_id, match_start))")
        db.execute("CREATE INDEX IF NOT EXISTS idx_ball_raw_channel ON ball_raw(channel_id, id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_ball_raw_message ON ball_raw(message_id, id)")
        db.commit()
        self.active = {int(r["channel_id"]) for r in db.execute("SELECT channel_id FROM ball_channels WHERE active=1")}
        self._delivery = DeliveryQueue(db, "ball")
        self._delivery_task = None
        self._results = {}                                       # (channel, match start message, versions) -> analyse() result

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
        embeds = [e.to_dict() for e in message.embeds]
        self._save(message.guild.id, message.channel.id, message.id, "create", message.content, embeds, comps)
        self._arm_if_end(message.channel.id, message.content, embeds)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if payload.channel_id not in self.active:
            return
        data = payload.data or {}
        author = (data.get("author") or {}).get("id")
        if author is not None and int(author) != HANDCRICKET_BOT_ID:
            return
        last = self.bot.db.execute(
            "SELECT guild_id,content,embeds,components FROM ball_raw WHERE channel_id=? AND message_id=? ORDER BY id DESC LIMIT 1",
            (payload.channel_id, payload.message_id)).fetchone()
        if author is None and last is None:
            return
        guild_id = payload.guild_id or int(data.get("guild_id") or 0) or (last["guild_id"] if last else 0)
        if not guild_id or (last and last["guild_id"] != guild_id):
            return
        content = data.get("content") if "content" in data else (last["content"] if last else "")
        embeds = data.get("embeds") if "embeds" in data else (json.loads(last["embeds"] or "[]") if last else [])
        components = data.get("components") if "components" in data else (json.loads(last["components"] or "[]") if last else [])
        if self._save(guild_id, payload.channel_id, payload.message_id, "edit", content or "", embeds or [], components or []):
            self._arm_if_end(payload.channel_id, content, embeds or [])

    # ------------------------------------------------------------------ automatic post at the end of a match
    def _auto_settings(self, channel_id):
        row = self.bot.db.execute("SELECT enabled, cards FROM ball_auto WHERE channel_id=?", (channel_id,)).fetchone()
        if row is None:
            return True, list(DEFAULT_CARDS)                     # on by default for every tracked channel
        cards = [c for c in (row["cards"] or "").split(",") if c in ALL_CARDS] or list(DEFAULT_CARDS)
        return bool(row["enabled"]), cards

    def _arm_if_end(self, channel_id, content, embeds):
        """Hand Cricket just said the match is over: (re)start a short timer, so the result, MVP and raw-stats messages that
        follow are saved before the analysis is posted. One timer per channel, so several end messages post only once."""
        enabled, _ = self._auto_settings(channel_id)
        if not enabled:
            return
        text = ((content or "") + " " + " ".join(embed_text(e) for e in embeds or [])).lower()
        if not any(sig in text for sig in END_SIGNALS):
            return
        matches = self._matches(channel_id)
        if not matches:
            return
        match_id = matches[-1]["message_id"]
        db = self.bot.db
        if db.execute("SELECT 1 FROM ball_posted WHERE channel_id=? AND match_start=?", (channel_id, match_id)).fetchone():
            return
        self._delivery.enqueue(f"{channel_id}:{match_id}", {"match_id": match_id}, channel_id, AUTO_DELAY)
        db.commit()

    async def cog_load(self):
        self._delivery_task = asyncio.create_task(self._delivery_loop())

    def cog_unload(self):
        if self._delivery_task:
            self._delivery_task.cancel()

    async def _delivery_loop(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            for row in self._delivery.due():
                try:
                    await self._post_analysis(row)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning("Automatic analysis retry for %s: %s", row["job"], type(exc).__name__)
                    self._delivery.retry(row["job"])
            await asyncio.sleep(5)

    @staticmethod
    def _headline(result, info):
        """One line: the match's best batter and bowler (and the game's MVP when it was captured)."""
        from . import ballstats
        bats, bowls = [], []
        for s in ballstats.moment_stats(result):
            if s["top_batter"]:
                bats.append(s["top_batter"])
            if s["top_bowler"] and s["top_bowler"]["wickets"]:
                bowls.append(s["top_bowler"])
        bits = []
        if bats:
            b = max(bats, key=lambda x: (x["runs"], -x["balls"]))
            bits.append(f"🏏 {b['name']} {b['runs']} ({b['balls']})")
        if bowls:
            b = max(bowls, key=lambda x: (x["wickets"], -x["runs"]))
            bits.append(f"🎯 {b['name']} {b['wickets']} wkt{'s' if b['wickets'] != 1 else ''} for {b['runs']}")
        if info.get("mvp"):
            bits.append(f"⭐ MVP <@{info['mvp']}>")
        return "  •  ".join(bits)

    async def _post_analysis(self, row):
        job = row["job"]
        row = self._delivery.get(job)
        if row is None or row["state"] != "pending":
            return
        channel_id = int(row["channel_id"])
        match_id = int(json.loads(row["payload"])["match_id"])
        enabled, cards = self._auto_settings(channel_id)
        if not enabled or channel_id not in self.active:
            self._delivery.cancel(job)
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            channel = await self.bot.fetch_channel(channel_id)
        match = next((m for m in self._matches(channel_id) if m["message_id"] == match_id), None)
        if match is None:
            self._delivery.cancel(job)
            return
        db = self.bot.db
        existing = await self._delivery.reconcile(row, channel, self.bot.user.id)
        if existing is None:
            result, info = self._result_info(channel_id, match, channel.guild)
            if result is None or len(result["balls"]) < 6:
                self._delivery.cancel(job)
                return
            parts = list(cards)
            if result["afks"] and "afk" not in parts:
                parts.append("afk")
            files = await self._render_cards(channel.guild, channel_id, match, result, info, parts)
            if not files:
                raise RuntimeError("No analysis cards generated")
            if not self._auto_settings(channel_id)[0] or channel_id not in self.active:
                for file in files:
                    file.close()
                self._delivery.cancel(job)
                return
            head = f"📊 **Match #{match['number']} analysis**" + (f" — {info['result']}" if info["result"] else "")
            stars = self._headline(result, info)
            if stars:
                head += "\n" + stars
            self._delivery.begin(job)
            try:
                message = await channel.send(head + "\n-# More: `+balltrack report` (every card), `player <name>`, `top`, `numbers`, `overs`. Turn this off with `+balltrack auto off`.\n-# " + self._delivery.marker(job),
                                             files=files, allowed_mentions=discord.AllowedMentions.none())
                existing = message.id
            finally:
                for file in files:
                    file.close()
        self._delivery.sent(job, existing)
        db.execute("INSERT OR IGNORE INTO ball_posted (channel_id, match_start, posted_at) VALUES (?,?,?)",
                   (channel_id, match_id, time.time()))
        db.commit()

    # ------------------------------------------------------------------ commands
    @commands.group(name="balltrack", aliases=["bbb", "ballby"], invoke_without_command=True)
    @commands.guild_only()
    async def balltrack(self, ctx):
        """Ball-by-ball tracking: start, stop, status, sample, export, clear."""
        await ctx.reply("Use `+balltrack start [label]`, `stop`, `status`, `matches`, `check [n]`, `afks [n]`, `rawverify [n]`, `info [n]`, `balls [n]`, `overs [n]`, `winprob [n]`, `worm [n]`, `numbers [n]`, `player [name]`, `top`, `matchups [n]`, `moments [n]`, `afkimpact [n]`, `report [n]` (all pictures), `auto on|off|cards`, `export [all]`, `emoji` or `clear`.",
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

    # ------------------------------------------------------------------ matches
    def _matches(self, channel_id):
        """The matches captured in a channel. Each match has its own live Match Status message, so the matches are the
        distinct Match Status messages, numbered by when they first appeared. Messages between one match's start and
        the next match's start (a minute earlier, to include the innings-start card) belong to that match."""
        rows = self.bot.db.execute(
            "SELECT message_id, MIN(ts) AS first, MAX(ts) AS last, COUNT(*) AS n FROM ball_raw "
            "WHERE channel_id=? AND embeds LIKE '%Match Status%' GROUP BY message_id ORDER BY first", (channel_id,)).fetchall()
        starts = []                                              # indexes of rows that begin a match
        snaps = []
        for r in rows:
            first = self.bot.db.execute("SELECT embeds FROM ball_raw WHERE message_id=? ORDER BY id LIMIT 1",
                                        (r["message_id"],)).fetchone()
            snaps.append(ballparse.parse_status(json.loads(first["embeds"] or "[]")) if first else None)
        def last_before(message_id, ts):
            row = self.bot.db.execute("SELECT embeds FROM ball_raw WHERE message_id=? AND ts<=? ORDER BY id DESC LIMIT 1",
                                      (message_id, ts)).fetchone()
            return ballparse.parse_status(json.loads(row["embeds"] or "[]")) if row else None

        for i, snap in enumerate(snaps):
            # a match has one Match Status message per stage (innings one, break, innings two) and the game sometimes
            # re-sends the same status as a fresh message. So a new innings-ONE status starts a new match only when it
            # does NOT continue the match so far: the last status was final, or time passed, or the score went back
            if not starts:
                starts.append(i)
                continue
            if snap is None or (snap["innings"] or "") != "ONE":
                continue
            prev = last_before(rows[i - 1]["message_id"], float(rows[i]["first"]))
            ta = ballparse.batting_team(snap) if snap else None
            tb = ballparse.batting_team(prev) if prev else None
            continues = (prev is not None and not prev["ended"] and (prev["innings"] or "") == "ONE"
                         and snap["overs"] >= prev["overs"] and ta is not None and tb is not None
                         and ta["name"] == tb["name"] and ta["runs"] >= tb["runs"] and ta["wickets"] >= tb["wickets"]
                         and float(rows[i]["first"]) - float(rows[i - 1]["last"]) < 1800)
            if not continues:
                starts.append(i)
        out = []
        for n, i in enumerate(starts):
            j = starts[n + 1] if n + 1 < len(starts) else len(rows)
            group = rows[i:j]
            last = self.bot.db.execute("SELECT embeds FROM ball_raw WHERE message_id=? ORDER BY id DESC LIMIT 1",
                                       (group[-1]["message_id"],)).fetchone()
            snap = ballparse.parse_status(json.loads(last["embeds"] or "[]")) if last else None
            start = float(rows[i]["first"]) - 60
            end = float(rows[j]["first"]) - 60 if j < len(rows) else float("inf")
            out.append({"number": n + 1, "message_id": int(rows[i]["message_id"]), "start": start, "end": end,
                        "first": float(rows[i]["first"]), "versions": sum(int(g["n"]) for g in group), "snap": snap})
        return out

    def _pick(self, channel_id, which):
        """(match dict or None, error text or None) for '', '2', 'latest'."""
        matches = self._matches(channel_id)
        if not matches:
            return None, "No match captured in this channel yet (I look for the live Match Status message)."
        token = (which or "").strip().lower()
        if token in ("", "latest", "last"):
            return matches[-1], None
        if token.isdigit() and 1 <= int(token) <= len(matches):
            return matches[int(token) - 1], None
        return None, f"Match `{which}` not found. This channel has matches 1 to {len(matches)}: see `+balltrack matches`."

    def _match_rows(self, channel_id, match):
        return self.bot.db.execute("SELECT * FROM ball_raw WHERE channel_id=? AND ts>=? AND ts<? ORDER BY id",
                                   (channel_id, match["start"], match["end"])).fetchall()

    @balltrack.command(name="matches", aliases=["list"])
    async def bt_matches(self, ctx):
        matches = self._matches(ctx.channel.id)
        if not matches:
            return await ctx.reply("No match captured in this channel yet.", mention_author=False)
        lines = []
        for m in matches[-15:]:
            snap = m["snap"]
            score = " vs ".join(f"{t['name']} {t['runs']}/{t['wickets']}" for t in snap["teams"]) if snap and snap["teams"] else "?"
            state = "✅ ended" if snap and snap["ended"] else f"🟢 {snap['innings'].title()}" if snap and snap["innings"] else "⚪"
            lines.append(f"**#{m['number']}** <t:{int(m['first'])}:f> • {score} • {state} • {m['versions']} versions")
        await ctx.reply("\n".join(lines) + "\nUse `+balltrack export <n>`, `check <n>` or `balls <n>`.", mention_author=False)

    @balltrack.command(name="export")
    async def bt_export(self, ctx, which: str = ""):
        if not await self._allowed(ctx):
            return
        if which.lower() == "all":
            rows = self.bot.db.execute("SELECT * FROM ball_raw WHERE channel_id=? ORDER BY id", (ctx.channel.id,)).fetchall()
            name = "balltrack_all.json"
        else:
            match, error = self._pick(ctx.channel.id, which)
            if match is None:
                return await ctx.reply(error, mention_author=False)
            rows = self._match_rows(ctx.channel.id, match)
            name = f"balltrack_match{match['number']}.json"
        if not rows:
            return await ctx.reply("Nothing captured to export.", mention_author=False)
        data = [{"id": r["id"], "channel_id": r["channel_id"], "message_id": r["message_id"], "kind": r["kind"],
                 "ts": r["ts"], "content": r["content"], "embeds": json.loads(r["embeds"] or "[]"),
                 "components": json.loads(r["components"] or "[]")} for r in rows]
        payload = json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8")
        await ctx.reply(f"📦 {len(data)} captured versions ({name}).", mention_author=False,
                        file=discord.File(io.BytesIO(payload), filename=name))

    @staticmethod
    def _resolver(guild):
        """name shown in the status embed -> Discord user id (None when unknown or when two members share the name)."""
        names = {}
        for member in guild.members:
            for label in {member.name, getattr(member, "global_name", None), member.display_name}:
                if label:
                    key = label.strip().casefold()
                    names[key] = member.id if names.get(key, member.id) == member.id else 0
        return lambda name: names.get((name or "").strip().casefold()) or None

    def _fixed(self):
        """The timeline emoji table: the built-in one plus anything set with +balltrack emoji set."""
        table = dict(ballparse.FIXED_EMOJI)
        for r in self.bot.db.execute("SELECT emoji_id, kind, value FROM ball_emoji"):
            table[r["emoji_id"]] = (r["kind"], int(r["value"]))
        return table

    def _labels(self):
        labels = dict(ballparse.EMOJI_LABELS)
        for r in self.bot.db.execute("SELECT emoji_id, label FROM ball_emoji WHERE label IS NOT NULL AND label != ''"):
            labels[r["emoji_id"]] = r["label"]
        return labels

    @balltrack.group(name="emoji", invoke_without_command=True)
    async def bt_emoji(self, ctx):
        """Show what each timeline emoji means and which ones in this channel are still unknown."""
        table, labels = self._fixed(), self._labels()
        names = {}                                               # emoji id -> the emoji as the game writes it
        unknown = {}
        for _mid, _ts, embeds in self._versions(ctx.channel.id)[-400:]:
            snap = ballparse.parse_status(embeds)
            for token in (snap or {}).get("timeline", []):
                eid = ballparse.emoji_id(token)
                if eid:
                    names[eid] = token
                    if eid not in table:
                        unknown[eid] = token

        def meaning(eid, kind, value):
            if kind == "wicket":
                return "**W** (wicket)"
            if eid in labels:
                return f"**{labels[eid]}** (the team gets {value})"
            return f"**{value}** run{'s' if value != 1 else ''}"
        lines = [f"{names.get(eid, '')} `{eid}` = {meaning(eid, kind, value)}"
                 for eid, (kind, value) in sorted(table.items(), key=lambda kv: (kv[1][0], kv[1][1], kv[0]))]
        text = "**Timeline emoji**\n" + "\n".join(lines)
        if unknown:
            text += "\n\n⚠️ **Not set yet** (balls with these are not trusted): " + ", ".join(
                f"{t} `{e}`" for e, t in list(unknown.items())[:8])
            text += "\nSet one with `+balltrack emoji set <id> <runs|W|3+3>`."
        text += ("\n\nTo find an emoji id: run `+balltrack export` and search the file for `Timeline`, or just read the "
                 "`Not set yet` list above. The id is the long number inside `<:name:id>`; you do not need to be in the "
                 "server that owns the emoji.")
        await ctx.reply(text[:1950], mention_author=False)

    @bt_emoji.command(name="set")
    async def bt_emoji_set(self, ctx, emoji: str, value: str):
        """+balltrack emoji set <id or emoji> <runs | W | a+b>"""
        if not await self._allowed(ctx):
            return
        eid = ballparse.emoji_id(emoji) or (emoji if emoji.isdigit() else None)
        if not eid:
            return await ctx.reply("Give the emoji id (the long number) or paste the emoji itself.", mention_author=False)
        word = value.strip().lower().replace(" ", "")
        label = None
        if word in ("w", "wicket", "out"):
            kind, number = "wicket", 0
        elif word.isdigit():
            kind, number = "runs", int(word)
        elif "+" in word and all(part.isdigit() for part in word.split("+")):
            kind, number, label = "runs", sum(int(part) for part in word.split("+")), word
        else:
            return await ctx.reply("Value must be runs (`4`), `W`, or a bonus like `4+4`.", mention_author=False)
        self.bot.db.execute("INSERT OR REPLACE INTO ball_emoji (emoji_id, kind, value, label) VALUES (?,?,?,?)",
                            (eid, kind, number, label))
        self.bot.db.commit()
        shown = "W" if kind == "wicket" else (f"{label} (team {number})" if label else f"{number} runs")
        await ctx.reply(f"✅ Emoji `{eid}` now means **{shown}**.", mention_author=False)

    @bt_emoji.command(name="remove", aliases=["delete", "del", "rm"])
    async def bt_emoji_remove(self, ctx, emoji: str):
        """Remove an emoji you added (built-in ones can be changed with `set`, not removed)."""
        if not await self._allowed(ctx):
            return
        eid = ballparse.emoji_id(emoji) or (emoji if emoji.isdigit() else None)
        if not eid:
            return await ctx.reply("Give the emoji id (the long number) or paste the emoji itself.", mention_author=False)
        cur = self.bot.db.execute("DELETE FROM ball_emoji WHERE emoji_id=?", (eid,))
        self.bot.db.commit()
        if cur.rowcount:
            return await ctx.reply(f"🗑️ Removed `{eid}` from the saved emoji.", mention_author=False)
        if eid in ballparse.FIXED_EMOJI:
            return await ctx.reply(f"`{eid}` is a built-in emoji, so it can't be removed. Use `+balltrack emoji set {eid} "
                                   "<value>` to change what it means.", mention_author=False)
        await ctx.reply(f"`{eid}` is not saved.", mention_author=False)

    async def _timeline_message(self, ctx, arg):
        """The message to read: the one you replied to (or forwarded), else a message id / link in the command."""
        message = None
        ref = ctx.message.reference
        if ref and ref.message_id:
            try:
                message = ref.resolved if isinstance(ref.resolved, discord.Message) else await ctx.channel.fetch_message(ref.message_id)
            except discord.HTTPException:
                message = None
        snapshots = list(getattr(ctx.message, "message_snapshots", None) or [])
        if message is None and snapshots:
            return snapshots[0]                                   # a forwarded message carries its own copy of the embeds
        if message is None and arg:
            digits = arg.strip().rstrip("/").split("/")[-1]
            if digits.isdigit():
                try:
                    message = await ctx.channel.fetch_message(int(digits))
                except discord.HTTPException:
                    message = None
        if message is not None and not message.embeds and getattr(message, "message_snapshots", None):
            return message.message_snapshots[0]
        return message

    @commands.command(name="syncemojis", aliases=["syncemoji", "emojisync"])
    @commands.guild_only()
    async def syncemojis(self, ctx, *, values: str = ""):
        """Reply to (or forward) an old Match Status and run this: it reads the timeline emoji in order and learns them."""
        if not await self._allowed(ctx):
            return
        words = values.split()
        arg = words[0] if words and (words[0].isdigit() and len(words[0]) > 12 or "discord.com/channels" in words[0]) else ""
        if arg:
            words = words[1:]
        message = await self._timeline_message(ctx, arg)
        if message is None:
            return await ctx.reply("Reply to an old Match Status message (or forward one here) and run `+syncemojis` again. "
                                   "You can also give its message id or link.", mention_author=False)
        snap = ballparse.parse_status([e.to_dict() for e in message.embeds])
        if snap is None or not snap["timeline"]:
            return await ctx.reply("That message has no Match Status timeline to read.", mention_author=False)
        table, labels = self._fixed(), self._labels()
        plan = ballparse.sync_plan(snap, table, labels)

        saved, notes = {}, []
        force = bool(words) and words[-1].lower() == "force"
        if force:
            words = words[:-1]
        if words:                                                # values typed by the user, in timeline order
            if len(words) != len(plan["rows"]):
                return await ctx.reply(f"That timeline has **{len(plan['rows'])}** balls but you gave **{len(words)}** values. "
                                       "Give one value per ball, in order (`6 W 4 4+4`).", mention_author=False)
            for (pos, token, eid, meaning), word in zip(plan["rows"], words):
                w = word.lower()
                if w in ("w", "wicket", "out"):
                    new = ("wicket", 0, None)
                elif w.isdigit():
                    new = ("runs", int(w), None)
                elif "+" in w and all(x.isdigit() for x in w.split("+")):
                    new = ("runs", sum(int(x) for x in w.split("+")), w)
                else:
                    return await ctx.reply(f"`{word}` is not a value (use a number, `W` or `a+b`).", mention_author=False)
                if eid is None:
                    continue
                if eid in saved and saved[eid] != new:
                    return await ctx.reply(f"Ball {pos} gives `{eid}` a different value than an earlier ball with the same emoji. "
                                           "Same emoji must mean the same thing: check the order.", mention_author=False)
                if meaning is not None and meaning[:2] != new[:2] and not force:
                    notes.append(f"⚠️ ball {pos}: `{eid}` is already **{meaning[1] if meaning[0] == 'runs' else 'W'}**, not saved "
                                 "(add `force` at the end to overwrite)")
                    continue
                saved[eid] = new
        else:
            saved = dict(plan["solved"])
        for eid, (kind, value, label) in saved.items():
            self.bot.db.execute("INSERT OR REPLACE INTO ball_emoji (emoji_id, kind, value, label) VALUES (?,?,?,?)",
                                (eid, kind, value, label))
        if saved:
            self.bot.db.commit()
            table = self._fixed()
            labels = self._labels()

        def show(eid, meaning):
            if meaning is None:
                return "❓ unknown"
            if meaning[0] == "wicket":
                return "**W**"
            return f"**{labels[eid]}** (team {meaning[1]})" if eid in labels else f"**{meaning[1]}**"
        lines = [f"{pos}. {token} `{eid}` → {show(eid, table.get(eid))}" for pos, token, eid, _m in plan["rows"][:20]]
        title = "**Timeline read in order** (ball 1 first):"
        text = title + "\n" + "\n".join(lines)
        if saved:
            text += "\n\n✅ Saved: " + ", ".join(
                f"`{e}` = {'W' if k == 'wicket' else (lb or str(v))}" for e, (k, v, lb) in saved.items())
        if plan["proof"]:
            text += "\n\n🔎 " + plan["proof"]
        if notes:
            text += "\n" + "\n".join(notes)
        if not saved and any(m is None for _p, _t, _e, m in plan["rows"]):
            text += ("\n\nSome emoji are still unknown. Run `+syncemojis <value for each ball in order>` as a reply to the same "
                     "message, for example `+syncemojis 6 W 4 4+4`.")
        await ctx.reply(text[:1950], mention_author=False)

    def _versions(self, channel_id, match=None):
        rows = self._match_rows(channel_id, match) if match else self.bot.db.execute(
            "SELECT message_id, ts, embeds FROM ball_raw WHERE channel_id=? ORDER BY id", (channel_id,)).fetchall()
        return [(int(r["message_id"]), float(r["ts"]), json.loads(r["embeds"] or "[]")) for r in rows]

    @balltrack.command(name="check", aliases=["verify"])
    async def bt_check(self, ctx, which: str = ""):
        if not await self._allowed(ctx):
            return
        match, error = self._pick(ctx.channel.id, which)
        if match is None:
            return await ctx.reply(error, mention_author=False)
        result = ballparse.analyse(self._versions(ctx.channel.id, match), resolver=self._resolver(ctx.guild), fixed=self._fixed())
        st = result["stats"]
        if not st["snapshots"]:
            return await ctx.reply("No Match Status versions captured for that match.", mention_author=False)
        learned = ", ".join(f"{k} = {'W' if v[0] == 'wicket' else v[1]}" for k, v in list(result["learned"].items())[:12])
        text = (f"**Ball tracking check: match #{match['number']}**\n"
                f"Match Status versions read: **{st['snapshots']}**  •  balls proven one by one: **{st['balls']}**  •  "
                f"gaps (several balls between two versions): **{st['gaps']}**\n"
                f"Timeline = score checks: ✅ **{st['timeline_ok']}**  ❌ **{st['timeline_bad']}**\n"
                f"Bold batter is the first listed: ✅ **{st.get('bold_first_ok', 0)}**\n"
                f"Last-ball checks after 12 balls (timeline shows only 12): ✅ **{st.get('tail_ok', 0)}**\n"
                f"Balls known only from the timeline (who faced them unknown): **{st.get('timeline_balls', 0)}**\n"
                f"Strike-change checks: ✅ **{st['strike_ok']}**  ❌ **{st['strike_bad']}**\n"
                f"Bonus balls (team got more than the batter, like 3+3): **{st['bonus_balls']}**"
                + (f"  •  strike followed the batter's runs **{st['bonus_strike_bat']}**, the team's runs **{st['bonus_strike_team']}**"
                   if st["bonus_balls"] else "") + "\n"
                + (f"Timeline emoji learned: {learned}\n" if learned else "")
                + (f"Emoji I could not decode: {', '.join(list(result['unknown_tokens'])[:8])}\n" if result["unknown_tokens"] else ""))
        if result["unresolved_names"]:
            text += ("⚠️ Names I could not match to a server member (not bots): "
                     + ", ".join(f"{n} ({c})" for n, c in list(result["unresolved_names"].items())[:8]) + "\n")
        if result["afks"]:
            text += f"AFK notices: **{len(result['afks'])}** (see `+balltrack afks {match['number']}`)\n"
        violations = [e for e in result["events"] if e["kind"] == "rule_violation"]
        odd = [e for e in result["events"] if not e.get("expected") and e["kind"] != "rule_violation"]
        if violations:
            text += f"🚩 **Rule violations: {len(violations)}** (the game's AFK / over rules were not followed in the log)\n" + "\n".join(
                "• " + e["detail"][:150] for e in violations[:8]) + "\n"
        else:
            text += "✅ AFK and over rules: followed everywhere\n"
        if odd:
            text += f"⚠️ Other changes with no ball bowled to look at: **{len(odd)}** — " + "; ".join(e["detail"][:70] for e in odd[:3]) + "\n"
        raw = self._raw_rows(self._info_rows(ctx.channel.id, match))
        if raw:
            v = ballparse.verify_raw(result["balls"], raw, result.get("declared_ids", ()))
            text += (f"Raw stats of the game: ✅ **{len(v['ok'])}** players match" + (f"  ❌ **{len(v['bad'])}** differences" if v["bad"] else "")
                     + (f"  ⚠️ {len(v['skipped'])} unchecked" if v["skipped"] else "") + "\n")
        problems = result["problems"]
        if problems:
            text += "\n**Problems** (first 8):\n" + "\n".join("• " + p[:180] for p in problems[:8])
            if len(problems) > 8:
                text += f"\n…and {len(problems) - 8} more"
        else:
            text += "\n✅ Nothing wrong found."
        await ctx.reply(text[:1950], mention_author=False)

    def _info_rows(self, channel_id, match):
        """Every saved message of this match including the lobby that came before its first Match Status."""
        matches = self._matches(channel_id)
        prev_end = 0
        for m in matches:
            if m["number"] < match["number"]:
                prev_end = m["end"]
        return self.bot.db.execute("SELECT * FROM ball_raw WHERE channel_id=? AND ts>=? AND ts<? ORDER BY id",
                                   (channel_id, prev_end, match["end"])).fetchall()

    def _raw_rows(self, rows):
        found = []
        for r in rows:
            if "raw statistics" in (r["content"] or "").lower():
                found = ballparse.parse_raw_rows(r["content"]) or found
        return found

    @balltrack.command(name="afks", aliases=["afk"])
    async def bt_afks(self, ctx, which: str = ""):
        """AFK notices of a match, per player, with where each stands on the 3 / 6 AFK rules."""
        if not await self._allowed(ctx):
            return
        match, error = self._pick(ctx.channel.id, which)
        if match is None:
            return await ctx.reply(error, mention_author=False)
        result = ballparse.analyse(self._versions(ctx.channel.id, match), resolver=self._resolver(ctx.guild), fixed=self._fixed())
        afks = result["afks"]
        if not afks:
            return await ctx.reply(f"No AFK notice captured in match #{match['number']}.", mention_author=False)
        lines = [f"**AFKs in match #{match['number']}** ({len(afks)} notices, {len(result['retires'])} retire / declared-out events)"]
        for (name, role, innings), count in sorted(ballparse.afk_totals(afks).items(), key=lambda kv: (kv[0][2], -kv[1])):
            lines.append(f"• **{name}** ({role}, innings {innings}): {count} → {ballparse.afk_status(role, count)}")
        lines.append("")
        lines.append("**Every notice in order** (ball = over.ball of the ball that was replayed, like 1.2 = 2nd ball of over 1):")
        icon = {"afk": "⏱️", "retire": "🚪", "declared_out": "❌"}
        for r in ballparse.afk_log(result):
            where = ballparse.over_ball(r["replay_ball"])
            what = {"afk": f"AFK #{r['count']}", "retire": "retired", "declared_out": "declared out"}.get(r["event"], r["event"])
            lines.append(f"{icon.get(r['event'], '•')} inn {r['innings']} {where}: {r['name']} ({r['role']}) {what} — {r['status']}")
        lines.append("Counts are per innings. Rules used: batter 3rd AFK = retires out and bats last, 6th = out; bowler 3rd = replaced, 6th = no more bowling.")
        chunk = ""
        for line in lines:                                       # Discord caps a message at 2000 characters: send as many as needed
            if len(chunk) + len(line) + 1 > 1900:
                await ctx.reply(chunk, mention_author=False)
                chunk = ""
            chunk += line + "\n"
        if chunk.strip():
            await ctx.reply(chunk, mention_author=False)

    def _result_info(self, channel_id, match, guild):
        """(analyse() result, match_info) of one match; the result is cached until the match gets new messages."""
        emoji_revision = tuple(tuple(r) for r in self.bot.db.execute(
            "SELECT emoji_id,kind,value,label FROM ball_emoji ORDER BY emoji_id"))
        # The status-version count alone misses new AFK/other non-status embeds
        # and a changed match boundary when the next match is captured.
        revision = self.bot.db.execute(
            "SELECT COUNT(*), COALESCE(MAX(id),0) FROM ball_raw WHERE channel_id=? AND ts>=? AND ts<?",
            (channel_id, match["start"], match["end"]),
        ).fetchone()
        key = (channel_id, match["message_id"], match["start"], match["end"], tuple(revision), emoji_revision)
        result = self._results.get(key)
        if result is None:
            result = ballparse.analyse(self._versions(channel_id, match), resolver=self._resolver(guild), fixed=self._fixed())
            if len(self._results) >= 40:
                self._results.clear()
            self._results[key] = result
        rows = self._info_rows(channel_id, match)
        info = ballparse.match_info([(r["content"], json.loads(r["embeds"] or "[]")) for r in rows])
        return result, info

    def _guild_results(self, guild):
        """Every tracked match of this server, analysed (for the "all matches" matchups)."""
        out = []
        for r in self.bot.db.execute("SELECT channel_id FROM ball_channels WHERE guild_id=?", (guild.id,)).fetchall():
            for m in self._matches(int(r["channel_id"])):
                result, _ = self._result_info(int(r["channel_id"]), m, guild)
                if result["balls"]:
                    out.append(result)
        return out

    def _analysed(self, ctx, which):
        """(match, result, info, error) for the analysis commands."""
        match, error = self._pick(ctx.channel.id, which)
        if match is None:
            return None, None, None, error
        result, info = self._result_info(ctx.channel.id, match, ctx.guild)
        if not result["balls"]:
            return match, None, None, "No balls proven for that match. Run `+balltrack check` to see why."
        return match, result, info, None

    async def _render_cards(self, guild, channel_id, match, result, info, parts):
        """The picture files for `parts`, in order. A card with nothing to show (no AFK) is left out."""
        from . import ballstats, ballstats_image
        meta = {"match": match["number"], "result": info["result"], "teams": ballstats.team_names(result, info["rosters"]),
                "guild": guild.name if guild else None}
        files = []
        for part in parts:
            extra = None
            if part == "overs":
                data = ballstats.over_table(result)
            elif part == "winprob":
                results = self._guild_results(guild)
                dist, used = ballstats.ball_distribution(results or [result])
                overs, size = ballstats.match_setup(info, result)
                data = ballstats.win_curve(result, overs, size, dist)
                if data is None:                                 # no second innings / overs unknown: show the worm instead
                    if "worm" in parts:
                        continue
                    part = "worm"
                    data = ballstats.worm(result)
                else:
                    meta["dist_balls"] = used
            elif part == "worm":
                data = ballstats.worm(result)
            elif part in ("usage_bat", "usage_bowl"):
                data = ballstats.usage(result, part.split("_")[1])
            elif part == "moments":
                data = ballstats.moment_stats(result)
            elif part == "matchups":
                data = ballstats.matchups(result)
                everything = self._guild_results(guild)
                if len(everything) > 1:
                    extra = ballstats.matchups_combined(everything)
                    meta["overall_matches"] = len(everything)
            elif part == "afk":
                data = ballstats.afk_impact(result)
                if not any(r["notices"] for r in data):
                    continue
            else:
                continue
            png = await asyncio.to_thread(ballstats_image.render_png, part, data, meta, extra)
            files.append(discord.File(io.BytesIO(png), filename=f"match{match['number']}_{part}.png"))
        return files

    @balltrack.command(name="overs", aliases=["overbyover", "obo"])
    async def bt_overs(self, ctx, which: str = ""):
        """Picture: runs per over for each innings, wickets, run rate and the chase result."""
        await self._analysis_command(ctx, which, ["overs"])

    @balltrack.command(name="matchups", aliases=["vsbowler", "h2h"])
    async def bt_matchups(self, ctx, which: str = ""):
        """Picture: each batter against each bowler (balls, runs, dismissals, strike rate)."""
        await self._analysis_command(ctx, which, ["matchups"])

    @balltrack.command(name="moments", aliases=["highlights"])
    async def bt_moments(self, ctx, which: str = ""):
        """Picture: fours, sixes, dot balls, best / quietest over, streaks, the biggest ball."""
        await self._analysis_command(ctx, which, ["moments"])

    @balltrack.command(name="afkimpact", aliases=["afkstats"])
    async def bt_afkimpact(self, ctx, which: str = ""):
        """Picture: how much AFK affected each innings and who went AFK."""
        await self._analysis_command(ctx, which, ["afk"])

    @balltrack.command(name="report", aliases=["fullreport", "analysis"])
    async def bt_report(self, ctx, which: str = ""):
        """All the analysis pictures in one message: overs, matchups, moments, AFK impact."""
        await self._analysis_command(ctx, which, ALL_CARDS)

    async def _analysis_command(self, ctx, which, parts):
        if not await self._allowed(ctx):
            return
        match, result, info, error = self._analysed(ctx, which)
        if error:
            return await ctx.reply(error, mention_author=False)
        files = await self._render_cards(ctx.guild, ctx.channel.id, match, result, info, parts)
        if not files:
            return await ctx.reply(f"No AFK notice in match #{match['number']}.", mention_author=False)
        await ctx.reply(files=files, mention_author=False)

    @balltrack.command(name="player", aliases=["career", "pstats"])
    async def bt_player(self, ctx, *, who: str = ""):
        """Picture: one player's career over every tracked match: batting, bowling, favourite numbers, AFKs."""
        if not await self._allowed(ctx):
            return
        import re
        from . import ballstats, ballstats_image
        people = ballstats.career(self._guild_results(ctx.guild))
        if not people:
            return await ctx.reply("No tracked match has proven balls yet.", mention_author=False)
        m = re.search(r"\d{15,}", who or "")
        query = "" if m else who
        rec, similar = ballstats.find_player(people, query, int(m.group()) if m else (ctx.author.id if not who.strip() else None))
        if rec is None:
            hint = f" Did you mean: {', '.join(similar)}?" if similar else ""
            return await ctx.reply(f"No tracked player matches `{who or ctx.author.display_name}`.{hint}", mention_author=False)
        meta = {"match": 0, "result": None, "teams": {}, "guild": ctx.guild.name}
        png = await asyncio.to_thread(ballstats_image.render_png, "player", rec, meta)
        await ctx.reply(file=discord.File(io.BytesIO(png), filename="player.png"), mention_author=False)

    @balltrack.command(name="top", aliases=["leaderboard", "lb", "tops"])
    async def bt_top(self, ctx):
        """Picture: leaderboards over every tracked match: runs, wickets, strike rate, AFKs."""
        if not await self._allowed(ctx):
            return
        from . import ballstats, ballstats_image
        results = self._guild_results(ctx.guild)
        if not results:
            return await ctx.reply("No tracked match has proven balls yet.", mention_author=False)
        boards = ballstats.leaderboards(ballstats.career(results))
        meta = {"match": 0, "result": None, "teams": {}, "guild": ctx.guild.name, "overall_matches": len(results)}
        png = await asyncio.to_thread(ballstats_image.render_png, "top", boards, meta)
        await ctx.reply(file=discord.File(io.BytesIO(png), filename="leaderboards.png"), mention_author=False)

    @balltrack.command(name="numbers", aliases=["usage", "teams"])
    async def bt_numbers(self, ctx, which: str = ""):
        """Pictures: how often each number was used by every team and player, batting and bowling."""
        await self._analysis_command(ctx, which, ["usage_bat", "usage_bowl"])

    @balltrack.command(name="winprob", aliases=["wp", "chase", "winchance"])
    async def bt_winprob(self, ctx, which: str = ""):
        """Picture: the chasing team's win chance after every ball, with the turning points."""
        if not await self._allowed(ctx):
            return
        match, result, info, error = self._analysed(ctx, which)
        if error:
            return await ctx.reply(error, mention_author=False)
        files = await self._render_cards(ctx.guild, ctx.channel.id, match, result, info, ["winprob"])
        if not files or files[0].filename.endswith("_worm.png"):
            return await ctx.reply("I need a finished first innings and the match's overs setting (from the lobby message) to "
                                   "work out win chances. The progress chart is below.", files=files or None, mention_author=False)
        await ctx.reply(files=files, mention_author=False)

    @balltrack.command(name="worm", aliases=["progress"])
    async def bt_worm(self, ctx, which: str = ""):
        """Picture: runs after every ball for both innings, with wickets and the target."""
        await self._analysis_command(ctx, which, ["worm"])

    @balltrack.group(name="auto", invoke_without_command=True)
    async def bt_auto(self, ctx):
        """Automatic analysis post at the end of every match in this channel."""
        enabled, cards = self._auto_settings(ctx.channel.id)
        await ctx.reply(f"Automatic analysis here: **{'ON' if enabled else 'OFF'}**. One message with the cards "
                        f"`{', '.join(cards)}` about {AUTO_DELAY}s after a match ends (the AFK card is added when there was AFK), "
                        f"once per match.\nChange: `+balltrack auto on|off`, `+balltrack auto cards <names>` or `default`. "
                        f"Cards: `{', '.join(ALL_CARDS)}`.", mention_author=False)

    @bt_auto.command(name="on")
    async def bt_auto_on(self, ctx):
        if not await self._allowed(ctx):
            return
        self.bot.db.execute("INSERT INTO ball_auto (channel_id, enabled) VALUES (?,1) ON CONFLICT(channel_id) DO UPDATE SET enabled=1",
                            (ctx.channel.id,))
        self.bot.db.commit()
        await ctx.reply("✅ I will post the analysis here after each match.", mention_author=False)

    @bt_auto.command(name="off")
    async def bt_auto_off(self, ctx):
        if not await self._allowed(ctx):
            return
        self.bot.db.execute("INSERT INTO ball_auto (channel_id, enabled) VALUES (?,0) ON CONFLICT(channel_id) DO UPDATE SET enabled=0",
                            (ctx.channel.id,))
        self.bot.db.commit()
        self.bot.db.execute("UPDATE report_delivery SET state='cancelled' WHERE scope='ball' AND channel_id=? AND state='pending'", (ctx.channel.id,))
        self.bot.db.commit()
        await ctx.reply("⏹️ Automatic analysis is off here. `+balltrack report` still works.", mention_author=False)

    @bt_auto.command(name="cards")
    async def bt_auto_cards(self, ctx, *names: str):
        if not await self._allowed(ctx):
            return
        picked = [] if names and names[0].lower() == "default" else [n.lower().strip(",") for n in names]
        picked = [n for n in picked if n]
        if picked and any(n not in ALL_CARDS for n in picked):
            return await ctx.reply(f"Cards are: `{', '.join(ALL_CARDS)}` (or `default`).", mention_author=False)
        self.bot.db.execute("INSERT INTO ball_auto (channel_id, enabled, cards) VALUES (?,1,?) "
                            "ON CONFLICT(channel_id) DO UPDATE SET cards=excluded.cards", (ctx.channel.id, ",".join(picked)))
        self.bot.db.commit()
        await ctx.reply("✅ Cards after each match: `" + ", ".join(picked or DEFAULT_CARDS) + "`.", mention_author=False)

    @bt_auto.command(name="test")
    async def bt_auto_test(self, ctx, which: str = ""):
        """Post the automatic message for a match now (to see what it looks like)."""
        if not await self._allowed(ctx):
            return
        match, result, info, error = self._analysed(ctx, which)
        if error:
            return await ctx.reply(error, mention_author=False)
        _, cards = self._auto_settings(ctx.channel.id)
        parts = list(cards) + (["afk"] if result["afks"] and "afk" not in cards else [])
        files = await self._render_cards(ctx.guild, ctx.channel.id, match, result, info, parts)
        await ctx.reply(f"📊 **Match #{match['number']} analysis** (test)", files=files, mention_author=False)

    @balltrack.command(name="rawverify", aliases=["rawcheck", "vs"])
    async def bt_rawverify(self, ctx, which: str = ""):
        """Compare the ball log with the game's own 'Raw statistics' message."""
        if not await self._allowed(ctx):
            return
        match, error = self._pick(ctx.channel.id, which)
        if match is None:
            return await ctx.reply(error, mention_author=False)
        rows = self._info_rows(ctx.channel.id, match)
        raw = self._raw_rows(rows)
        if not raw:
            return await ctx.reply("No 'Raw statistics of the match' message was captured for this match.", mention_author=False)
        result = ballparse.analyse(self._versions(ctx.channel.id, match), resolver=self._resolver(ctx.guild), fixed=self._fixed())
        v = ballparse.verify_raw(result["balls"], raw, result.get("declared_ids", ()))
        text = f"**Ball log vs the game's raw stats: match #{match['number']}**\nPlayers matching exactly: ✅ **{len(v['ok'])}** of {len(raw)}"
        if v["skipped"]:
            text += f"\n⚠️ {v['unattributed']} balls are known only from the timeline (no batter/bowler), so {len(v['skipped'])} players could not be checked."
        if v["bad"]:
            text += "\n❌ Differences (player id, field, game says, log says):\n" + "\n".join(
                f"• <@{u}> {f}: game {w}, log {g}" for u, f, w, g in v["bad"][:12])
        elif not v["skipped"]:
            text += "\n✅ Every run, ball, wicket and not-out flag agrees."
        await ctx.reply(text[:1950], mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    @balltrack.command(name="info")
    async def bt_info(self, ctx, which: str = ""):
        """Settings, teams, result, MVP and duration of a match."""
        if not await self._allowed(ctx):
            return
        match, error = self._pick(ctx.channel.id, which)
        if match is None:
            return await ctx.reply(error, mention_author=False)
        rows = self._info_rows(ctx.channel.id, match)
        info = ballparse.match_info([(r["content"], json.loads(r["embeds"] or "[]")) for r in rows])
        lines = [f"**Match #{match['number']} info**"]
        if info["settings"]:
            lines.append("Settings: " + " • ".join(f"{k}: {v}" for k, v in info["settings"].items()))
        for t in info["rosters"]:
            cap = f" (captain <@{t['captain']}>)" if t["captain"] else ""
            lines.append(f"**{t['team']}**{cap}: {', '.join(t['players']) or '-'}")
        lines.append(f"Result: {info['result'] or 'not captured'}")
        if info["mvp"]:
            lines.append(f"MVP: <@{info['mvp']}>")
        if info["duration"]:
            lines.append(f"Duration: {info['duration']}")
        lines.append("Raw stats message: " + ("captured ✅" if info["raw"] else "not captured"))
        await ctx.reply("\n".join(lines)[:1950], mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    @balltrack.command(name="balls")
    async def bt_balls(self, ctx, which: str = ""):
        if not await self._allowed(ctx):
            return
        match, error = self._pick(ctx.channel.id, which)
        if match is None:
            return await ctx.reply(error, mention_author=False)
        result = ballparse.analyse(self._versions(ctx.channel.id, match), resolver=self._resolver(ctx.guild), fixed=self._fixed())
        balls = result["balls"]
        if not balls:
            return await ctx.reply("No balls proven for that match. Run `+balltrack check` to see why.", mention_author=False)
        files = [discord.File(io.BytesIO(ballparse.balls_csv(result).encode()), filename=f"balls_match{match['number']}.csv")]
        log = ballparse.afk_log(result)
        if log:                                                  # every AFK notice and retire event, including ones for balls never played
            files.append(discord.File(io.BytesIO(ballparse.afk_log_csv(log).encode()), filename=f"afk_events_match{match['number']}.csv"))
        await ctx.reply(f"{len(balls)} balls (match #{match['number']})" + (f" + {len(log)} AFK events." if log else "."),
                        mention_author=False, files=files)

    @balltrack.command(name="clear")
    async def bt_clear(self, ctx):
        if not await self._allowed(ctx):
            return
        cur = self.bot.db.execute("DELETE FROM ball_raw WHERE channel_id=?", (ctx.channel.id,))
        self.bot.db.commit()
        await ctx.reply(f"🗑️ Deleted {cur.rowcount} saved versions from this channel.", mention_author=False)


async def setup(bot):
    await bot.add_cog(BallTrack(bot))
