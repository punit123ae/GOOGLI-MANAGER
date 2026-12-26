import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from cogs.admin.utility import Utility, has_command_whitelist
from cogs.statistics.h2h import ImagePager
from cogs.teams import registration as teams1  # Load the team entry point before its mixins, as bot.py does.
from cogs.teams.membership import TestTeamInfoView, TeamInfoMixedView

class Permissions(unittest.IsolatedAsyncioTestCase):
    async def test_owner_only_commands_cannot_be_granted_to_roles(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE command_whitelist(guild_id, role_id, command_name)")
            db.execute("INSERT INTO command_whitelist VALUES(1, 20, 'adminlog'), (1, 20, 'points')")
            role = SimpleNamespace(id=20, name="Mods")
            member = SimpleNamespace(id=7, roles=[role])
            bot = SimpleNamespace(db=db, get_command=lambda _: None)
            self.assertFalse(has_command_whitelist(bot, 1, member, "+adminlog"))
            self.assertTrue(has_command_whitelist(bot, 1, member, "+points"))
            cog = object.__new__(Utility)
            cog.bot, cog.db = bot, db
            cog.is_bot_owner = Mock(return_value=True)
            ctx = SimpleNamespace(guild=SimpleNamespace(id=1, get_role=lambda _: role),
                                  author=member, reply=AsyncMock())
            await Utility.whitelist.callback(cog, ctx, "<@&20>", command_name="setdesign")
            self.assertIn("bot-owner only", ctx.reply.call_args.args[0])
            self.assertEqual(db.execute("SELECT count(*) FROM command_whitelist").fetchone()[0], 2)

    async def test_shared_gate(self):
        u=object.__new__(Utility)
        u.is_bot_owner=Mock(return_value=False)
        u.is_bot_banned=Mock(return_value=False)
        u.is_channel_disabled=Mock(return_value=False)
        u.is_locked=Mock(return_value=False)
        u._can_manage_utility=AsyncMock(return_value=True)
        member=SimpleNamespace(id=1)
        self.assertTrue(await u.ordinary_command_allowed(2,3,member,"points a"))
        u.is_bot_banned.return_value=True
        self.assertFalse(await u.ordinary_command_allowed(2,3,member,"points a"))
        u.is_bot_banned.return_value=False
        u.is_channel_disabled.return_value=True
        self.assertFalse(await u.ordinary_command_allowed(2,3,member,"enablechannel"))
        self.assertTrue(await u.ordinary_command_allowed(2,3,member,"enablechannel",allow_recovery=True))
        u.is_bot_owner.return_value=True
        self.assertTrue(await u.ordinary_command_allowed(2,3,member,"points a"))

class Retention(unittest.TestCase):
    def test_file_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"bot.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE admin_activity_log(occurred_at TEXT, command_text TEXT)")
                db.executemany("INSERT INTO admin_activity_log VALUES (?,?)",[("2000-01-01","old secret"),("9999-01-01","new secret")])
            Utility._prune_activity_file(path)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT * FROM admin_activity_log").fetchall(),[("9999-01-01","")])

class Pagination(unittest.IsolatedAsyncioTestCase):
    def interaction(self):
        async def edit(**kwargs):
            await asyncio.sleep(.01)
        return SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()),edit_original_response=AsyncMock(side_effect=edit),followup=SimpleNamespace(send=AsyncMock()))
    async def test_h2h_relative_clicks(self):
        ctx=SimpleNamespace(author=SimpleNamespace(id=1))
        v=ImagePager(ctx,b"a",3,lambda _:b"b",["A","B","C"],"card.png")
        v.pages=[b"a",b"b",b"c"]
        await asyncio.gather(v._next(self.interaction()),v._next(self.interaction()))
        self.assertEqual(v.index,2)
        await asyncio.gather(v._previous(self.interaction()),v._previous(self.interaction()))
        self.assertEqual(v.index,0)
        await v._goto(2)(self.interaction())
        self.assertEqual(v.index,2)
        v.stop()
    async def test_team_prebuilt_relative_clicks(self):
        ctx=SimpleNamespace(author=SimpleNamespace(id=1))
        v=TestTeamInfoView(ctx,[b"a",b"b",b"c"])
        await asyncio.gather(v._show(self.interaction(),1,relative=True),v._show(self.interaction(),1,relative=True))
        self.assertEqual(v.index,2)
        await v.on_timeout()
        await v._show(self.interaction(),-1,relative=True)
        self.assertFalse(v.pages)
        v.stop()
    async def test_team_mixed_relative_clicks(self):
        ctx=SimpleNamespace(author=SimpleNamespace(id=1))
        renderer=SimpleNamespace(page_count=3,render=lambda _:b"png")
        v=TeamInfoMixedView(ctx,None,renderer)
        from unittest.mock import patch
        with patch("cogs.statistics.h2h.render_png", new=AsyncMock(return_value=b"png")):
            await asyncio.gather(v._show(self.interaction(),1,relative=True),v._show(self.interaction(),1,relative=True))
        self.assertEqual(v.index,2)
        v.stop()
