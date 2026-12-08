import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from cogs.utility import Utility
from cogs.h2h import ImagePager
from cogs import teams1  # Load the team entry point before its mixins, as bot.py does.
from cogs.teams3 import TestTeamInfoView, TeamInfoMixedView
from cogs.custom_embeds import CustomEmbeds

class Permissions(unittest.IsolatedAsyncioTestCase):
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
        with patch("cogs.h2h.render_png", new=AsyncMock(return_value=b"png")):
            await asyncio.gather(v._show(self.interaction(),1,relative=True),v._show(self.interaction(),1,relative=True))
        self.assertEqual(v.index,2)
        v.stop()

class EmbedLimits(unittest.TestCase):
    def test_combined_limit(self):
        payload=dict(title="t"*256,description="d"*4000,footer="f"*1744)
        self.assertEqual(len(CustomEmbeds.build_embed(payload)),6000)
        payload["footer"]+="x"
        self.assertGreater(len(CustomEmbeds.build_embed(payload)),6000)
