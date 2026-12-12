"""Read-only, token-protected diagnostics dashboard for Googli Manager."""
import asyncio
import hmac
import json
import os
import sqlite3
from pathlib import Path

from aiohttp import web
from discord.ext import commands

TOKEN = os.getenv("GOOGLI_TEST_DASHBOARD_TOKEN", "")
HOST = os.getenv("GOOGLI_TEST_DASHBOARD_HOST", "127.0.0.1")
PORT = int(os.getenv("GOOGLI_TEST_DASHBOARD_PORT", "8765"))
PAGE = Path(__file__).with_name("test_dashboard.html")
RECENT = []

def record(text, ok=True):
    from datetime import datetime, timezone
    RECENT.insert(0, {"time": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"), "text": text, "ok": bool(ok)})
    del RECENT[100:]

class TestDashboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.runner = None

    async def cog_load(self):
        if not TOKEN or len(TOKEN) < 32:
            raise RuntimeError("GOOGLI_TEST_DASHBOARD_TOKEN must be a random secret of at least 32 characters")
        app = web.Application(client_max_size=32 * 1024)
        @web.middleware
        async def auth(request, handler):
            if request.path == "/" or request.path == "/favicon.ico":
                return await handler(request)
            supplied = request.headers.get("Authorization", "")
            if not hmac.compare_digest(supplied, "Bearer " + TOKEN):
                return web.json_response({"error": "Unauthorized"}, status=401)
            return await handler(request)
        app.middlewares.append(auth)
        app.router.add_get("/", self.index)
        app.router.add_get("/api/status", self.status)
        app.router.add_post("/api/run-tests", self.run_tests)
        app.router.add_get("/api/logs", self.logs)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, HOST, PORT)
        await site.start()
        print(f"[test-dashboard] Listening on {HOST}:{PORT}; API is token protected.", flush=True)

    async def cog_unload(self):
        if self.runner:
            await self.runner.cleanup()

    async def index(self, request):
        if not PAGE.exists():
            return web.Response(text="Dashboard page missing.", status=404)
        return web.Response(text=PAGE.read_text(encoding="utf-8"), content_type="text/html")

    async def status(self, request):
        guild = self.bot.get_guild(int(os.getenv("GUILD_ID", "0") or 0))
        commands_count = len(self.bot.commands)
        slash_count = len(self.bot.tree.get_commands())
        return web.json_response({
            "ready": self.bot.is_ready(),
            "bot": str(self.bot.user) if self.bot.user else None,
            "guild_configured": guild is not None,
            "guild_name": guild.name if guild else None,
            "prefix_commands": commands_count,
            "slash_commands": slash_count,
            "extensions": sorted(self.bot.extensions.keys()),
            "db_file": str(getattr(self.bot, "db_file", "matches.db")),
        })

    async def run_tests(self, request):
        results = []
        def add(name, passed, detail):
            results.append({"name": name, "passed": bool(passed), "detail": str(detail)})
            record(("PASS " if passed else "FAIL ") + name + " — " + str(detail), passed)
        add("Discord bot ready", self.bot.is_ready(), "Bot gateway readiness")
        guild_id = int(os.getenv("GUILD_ID", "0") or 0)
        guild = self.bot.get_guild(guild_id) if guild_id else None
        add("Configured guild available", guild is not None, guild.name if guild else "GUILD_ID not found in bot cache")
        add("Prefix commands loaded", len(self.bot.commands) > 0, f"{len(self.bot.commands)} commands")
        add("Slash commands registered locally", len(self.bot.tree.get_commands()) > 0, f"{len(self.bot.tree.get_commands())} root commands")
        db = getattr(self.bot, "db", None)
        db_ok = False
        db_detail = "Bot database connection missing"
        if db is not None:
            try:
                row = db.execute("PRAGMA quick_check(1)").fetchone()
                db_detail = str(row[0] if row else "No result")
                db_ok = db_detail.lower() == "ok"
            except Exception as exc:
                db_detail = type(exc).__name__ + ": " + str(exc)
        add("SQLite quick integrity check", db_ok, db_detail)
        tables = set()
        if db is not None:
            try:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            except Exception:
                pass
        add("Expected match table exists", "matches" in tables, "matches table")
        add("Player stats table exists", "player_match_stats" in tables, "player_match_stats table")
        return web.json_response({"results": results, "passed": sum(x["passed"] for x in results), "failed": sum(not x["passed"] for x in results)})

    async def logs(self, request):
        return web.json_response({"logs": RECENT})

async def setup(bot):
    await bot.add_cog(TestDashboard(bot))
