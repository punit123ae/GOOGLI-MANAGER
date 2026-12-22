import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from cogs.matches.result_identity import ResultPublisher

class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.path=Path(tmp.name)/'test.db'
        self.p=ResultPublisher(self.path);self.ch=NS(id=1,send=AsyncMock(return_value=NS(id=9)))
    async def test_source_scope_not_match_number(self):
        await self.p.publish(1,10,'1',self.ch,7,'body',schedule_id=2)
        await self.p.publish(1,11,'1',self.ch,7,'body',schedule_id=3)
        self.assertIsNone(await self.p.publish(1,10,'1',self.ch,7,'body'))
        self.assertEqual(self.ch.send.await_count,2)
        self.assertEqual(self.p.schedule_numbers(1,2),{1})
        self.assertEqual(self.p.known_sources(1),{10,11})
        self.assertEqual(self.p.known_sources(2),set())
    async def test_crash_reconcile(self):
        self.ch.send.side_effect=OSError('connection lost')
        with self.assertRaises(OSError):await self.p.publish(1,10,'1',self.ch,7,'body')
        async def history(**kw):
            yield NS(author=NS(id=7),content='body\n-# Scorecard ID: 10',id=99)
        self.ch.history=history
        p=ResultPublisher(self.path)
        self.assertIsNone(await p.publish(1,10,'1',self.ch,7,'body'))
        self.assertEqual(p.get(1,10)['message_id'],99)
        self.assertEqual(self.ch.send.await_count,1)
    async def test_failed_history_is_not_blind_retry(self):
        self.ch.send.side_effect=OSError('connection lost')
        with self.assertRaises(OSError):await self.p.publish(1,10,'1',self.ch,7,'body')
        async def history(**kw):
            raise OSError('history denied')
            yield
        self.ch.history=history
        with self.assertRaises(OSError):await self.p.publish(1,10,'1',self.ch,7,'body')
        self.assertEqual(self.ch.send.await_count,1)
