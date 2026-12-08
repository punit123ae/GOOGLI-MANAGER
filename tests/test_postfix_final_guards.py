import asyncio
import sqlite3
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from cogs.custom_image_commands import CustomImageCommands
from cogs.utility import Utility
from cogs import h2h
from cogs.report_delivery import DeliveryQueue


class Guards(unittest.IsolatedAsyncioTestCase):
    async def test_custom_trigger_uses_permissions_and_whitelist(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE custom_image_commands(guild_id, trigger, image_url, embed_colour)")
        db.execute("INSERT INTO custom_image_commands VALUES(2,'points a','https://example.org/image.png',123)")
        db.execute("CREATE TABLE command_whitelist(guild_id, command_name, role_id)")
        bot = NS(db=db, get_command=Mock(return_value=None))
        utility = object.__new__(Utility)
        utility.bot = bot
        utility.is_bot_owner = Mock(return_value=False)
        utility.is_bot_banned = Mock(return_value=True)
        utility.is_channel_disabled = Mock(return_value=False)
        utility.is_locked = Mock(return_value=False)
        bot.get_cog = Mock(return_value=utility)
        cog = object.__new__(CustomImageCommands)
        cog.bot, cog.db = bot, db
        cog._trigger_ready = Mock(return_value=True)
        message = NS(author=NS(id=1, bot=False, roles=[NS(id=7)]),
                     guild=NS(id=2), channel=NS(id=3, send=AsyncMock()), content="+points A")
        await cog.on_message(message)
        utility.is_bot_banned.return_value = False
        utility.is_channel_disabled.return_value = True
        await cog.on_message(message)
        utility.is_channel_disabled.return_value = False
        utility.is_locked.return_value = True
        await cog.on_message(message)
        message.channel.send.assert_not_awaited()
        db.execute("INSERT INTO command_whitelist VALUES(2,'pointsa',7)")
        await cog.on_message(message)
        message.channel.send.assert_awaited_once()
        bot.get_command.return_value = object()
        await cog.on_message(message)
        self.assertEqual(message.channel.send.await_count, 1)

    async def test_cancelled_render_retains_shared_slot(self):
        started, release, second_started = threading.Event(), threading.Event(), threading.Event()
        def first():
            started.set()
            if not release.wait(3):
                raise RuntimeError("worker timeout")
            return b"first"
        def second():
            second_started.set()
            return b"second"
        with patch.object(h2h, "_RENDER_LOCK", None), patch.object(h2h, "trim_memory"):
            one = asyncio.create_task(h2h.render_png(first))
            two = None
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                one.cancel()
                two = asyncio.create_task(h2h.render_png(second))
                await asyncio.sleep(.05)
                self.assertFalse(second_started.is_set())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await one
                self.assertEqual(await asyncio.wait_for(two, 2), b"second")
            finally:
                release.set()
                await asyncio.gather(*(t for t in (one, two) if t is not None), return_exceptions=True)

    async def test_delivery_worker_recovers_after_sqlite_error(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        queue = DeliveryQueue(db, "test")
        queue.retry("missing")
        queue.due = Mock(side_effect=[sqlite3.OperationalError("locked"), [{"job": "one"}]])
        bot = NS(wait_until_ready=AsyncMock(), is_closed=Mock(side_effect=[False, False, True]))
        deliver = AsyncMock()
        with patch("cogs.report_delivery.asyncio.sleep", new=AsyncMock()) as sleep:
            await queue.run_worker(bot, deliver)
        deliver.assert_awaited_once_with({"job": "one"})
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [30,5])
