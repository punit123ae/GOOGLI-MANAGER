import asyncio
import sqlite3
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from cogs.statistics import h2h
from cogs.shared.report_delivery import DeliveryQueue


class Guards(unittest.IsolatedAsyncioTestCase):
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
        with patch("cogs.shared.report_delivery.asyncio.sleep", new=AsyncMock()) as sleep:
            await queue.run_worker(bot, deliver)
        deliver.assert_awaited_once_with({"job": "one"})
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [30,5])
