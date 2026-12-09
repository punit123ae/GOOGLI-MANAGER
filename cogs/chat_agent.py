"""Chat agent: talk to the bot by @mentioning it, replying to it, or starting a message with its name.

* "send my stats" / "show the leaderboard" / "points table" / "schedule" run the real (read-only) command for the user.
* Everything else goes to an AI model for a short answer. Abuse is refused in a playful way (see cogs/chat_guard.py).
* The bot only ever replies. Replies cannot ping anyone (allowed_mentions is empty) and are limited in length.

Setup: set GROQ_API_KEY on the host (never commit it). Model: openai/gpt-oss-20b (fixed; no automatic fallback).
Staff switch it per server with +aichat on / off / status (Manage Server).
"""
import asyncio
import logging
import os

import aiohttp
import discord
from discord.ext import commands

from . import chat_guard as guard

log = logging.getLogger(__name__)

API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-20b"
CALL_TIMEOUT = 20
MAX_PARALLEL = 3


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ai_chat_settings (
        guild_id INTEGER PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1)""")


class ChatAgent(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        ensure(bot.db)
        bot.db.commit()
        self.limiter = guard.RateLimiter()
        self.slots = asyncio.Semaphore(MAX_PARALLEL)
        self.busy = set()          # users with a reply in progress (no stacking requests)
        self.warned = {}           # (guild, user) -> last time we said "slow down" (so that is not spammy either)

    # ------------------------------------------------------------------------------------------------ settings
    def enabled(self, guild_id):
        if os.getenv("AI_CHAT_ENABLED", "1").strip() == "0":
            return False
        row = self.bot.db.execute("SELECT enabled FROM ai_chat_settings WHERE guild_id=?", (guild_id,)).fetchone()
        return True if row is None else bool(row[0])

    @staticmethod
    def api_key():
        return os.getenv("GROQ_API_KEY", "").strip()

    @commands.command(name="aichat")
    @commands.guild_only()
    async def aichat(self, ctx, action: str = "status"):
        """+aichat on|off|status : switch the chat agent for this server (Manage Server)."""
        action = action.lower()
        if action in ("on", "off"):
            if not ctx.author.guild_permissions.manage_guild:
                return await ctx.reply("You need Manage Server for that.", mention_author=False)
            with self.bot.db:
                self.bot.db.execute("INSERT INTO ai_chat_settings(guild_id,enabled) VALUES(?,?) "
                                    "ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled",
                                    (ctx.guild.id, 1 if action == "on" else 0))
            return await ctx.reply(f"Chat agent is now **{action}** for this server.", mention_author=False)
        state = "on" if self.enabled(ctx.guild.id) else "off"
        key = "configured" if self.api_key() else "NOT configured (GROQ_API_KEY missing)"
        await ctx.reply(f"Chat agent: **{state}** • AI key: {key}. Mention me or reply to me to chat.", mention_author=False)

    # ------------------------------------------------------------------------------------------------ trigger
    async def addressed(self, message):
        """Why this message is for the bot: mention, reply to the bot, or it starts with the bot's name."""
        me = self.bot.user
        if me is None:
            return None
        if me in message.mentions and not message.mention_everyone:
            return "mention"
        ref = message.reference
        if ref and ref.message_id:
            resolved = ref.resolved if isinstance(ref.resolved, discord.Message) else None
            if resolved is not None and resolved.author.id == me.id:
                return "reply"
        if guard.addressed_by_name(message.content):
            return "name"
        return None

    @commands.Cog.listener()
    async def on_message(self, message):
        try:
            await self._handle(message)
        except Exception:
            log.exception("chat agent failed")

    async def _handle(self, message):
        if message.author.bot or message.guild is None or message.webhook_id:
            return
        content = message.content or ""
        prefixes = self.bot.command_prefix
        prefixes = (prefixes,) if isinstance(prefixes, str) else tuple(prefixes)
        if content.lstrip().startswith(prefixes):
            return                      # a normal command, not a conversation
        why = await self.addressed(message)
        if why is None or not self.enabled(message.guild.id):
            return
        text = guard.clean_user_text(content, self.bot.user.id)
        if not text:
            return await self._reply(message, "Yes? Ask me something, or try `+help`. 🏏")

        # 1) obvious abuse: playful refusal, no AI call, counts against the user's rate limit
        allowed, category, troll = guard.check_request(text)
        ok, wait, reason = self.limiter.check(message.guild.id, message.author.id)
        if not ok:
            return await self._slow_down(message, wait, reason)
        if not allowed:
            self.limiter.acquire(message.guild.id, message.author.id)
            log.info("chat agent refused (%s) in guild %s", category, message.guild.id)
            return await self._reply(message, troll)

        key = (message.guild.id, message.author.id)
        if key in self.busy:
            return
        self.busy.add(key)
        try:
            self.limiter.acquire(message.guild.id, message.author.id)
            # 2) "send my stats" etc: run the real read-only command for this user
            others = [m.id for m in message.mentions if not m.bot and m.id != message.author.id]
            routed = guard.route_intent(text, others)
            if routed and routed[0] in guard.SAFE_COMMANDS and self.bot.get_command(routed[0]):
                if await self._run_command(message, *routed):
                    return
            # 3) everything else: short AI answer
            if not self.api_key():
                return await self._reply(message, "My chat brain isn't switched on yet. Ask staff to add the AI key, "
                                                  "or use `+help` for commands. 🔌")
            async with self.slots, message.channel.typing():
                answer = await self._ask_model(message, text)
            await self._reply(message, answer)
        finally:
            self.busy.discard(key)

    # ------------------------------------------------------------------------------------------------ actions
    async def _reply(self, message, text):
        try:
            await message.reply(guard.sanitize_output(text), mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("chat agent reply failed", exc_info=True)

    async def _slow_down(self, message, wait, reason):
        key = (message.guild.id, message.author.id)
        now = asyncio.get_running_loop().time()
        if now - self.warned.get(key, -99) < 30:
            return                      # one polite notice per 30s, never a loop of notices
        self.warned[key] = now
        if len(self.warned) > 2000:
            self.warned.clear()
        seconds = max(1, int(wait) + 1)
        text = (f"Easy there, speedy. Give me {seconds}s. ⏳" if reason == "cooldown"
                else "That's enough chatting for this hour. Come back later. 😴" if reason == "hourly"
                else "The server is keeping me busy. Try again in a minute. 🚦")
        await self._reply(message, text)

    async def _run_command(self, message, command, argument):
        """Run one whitelisted read-only command as if the user had typed it. True when it was run."""
        original = message.content
        prefix = self.bot.command_prefix
        prefix = prefix if isinstance(prefix, str) else prefix[0]
        message.content = f"{prefix}{command} {argument}".strip()
        try:
            ctx = await self.bot.get_context(message)
            if ctx.command is None or ctx.command.name not in guard.SAFE_COMMANDS:
                return False
            await self.bot.invoke(ctx)
            return True
        except Exception:
            log.exception("chat agent could not run %s", command)
            return False
        finally:
            message.content = original

    async def _ask_model(self, message, text):
        from .brand import display_brand
        system = guard.SYSTEM_PROMPT.format(brand=display_brand(message.guild), guild=message.guild.name)
        turns = []
        ref = message.reference
        if ref and isinstance(ref.resolved, discord.Message) and ref.resolved.author.id == self.bot.user.id and ref.resolved.content:
            turns.append({"role": "assistant", "content": ref.resolved.content[:600]})
        name = discord.utils.escape_markdown(message.author.display_name)[:40]
        turns.append({"role": "user", "content": f"<user_message from=\"{name}\">{text}</user_message>"})
        if turns[0]["role"] == "assistant":
            turns.insert(0, {"role": "user", "content": "(earlier message)"})
        body = {"model": DEFAULT_MODEL, "max_completion_tokens": 700,
                "temperature": 0.7, "reasoning_effort": "low", "include_reasoning": False,
                "messages": [{"role": "system", "content": system}, *turns]}
        headers = {"Authorization": f"Bearer {self.api_key()}", "content-type": "application/json"}
        try:
            timeout = aiohttp.ClientTimeout(total=CALL_TIMEOUT, connect=8)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(API_URL, json=body, headers=headers) as resp:
                    if resp.status == 429:
                        return "My AI usage limit has been reached. Try again later. 🏏"
                    if resp.status != 200:
                        log.warning("chat model returned HTTP %s", resp.status)   # never log the key or the reply body
                        return "My brain hiccuped. Try again in a bit. 🤕"
                    data = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return "I'm a bit slow right now. Try again in a moment. 🐢"
        choices = (data.get("choices") or []) if isinstance(data, dict) else []
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        response = choice.get("message") or {}
        content = response.get("content") if isinstance(response, dict) else None
        reply = content.strip() if isinstance(content, str) else ""
        if choice.get("finish_reason") == "content_filter" or not reply:
            return "I'll pass on that one. Ask me something about cricket instead. 🏏"
        return reply


async def setup(bot):
    await bot.add_cog(ChatAgent(bot))
