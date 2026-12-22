import sqlite3
import unittest
from types import SimpleNamespace as NS
from cogs.shared.report_delivery import DeliveryQueue

class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.db.row_factory=sqlite3.Row
        self.q=DeliveryQueue(self.db,'ball');self.addCleanup(self.db.close)
    async def test_retry_and_confirmation(self):
        self.q.enqueue('1:2', {'match':2}, 1);self.db.commit()
        self.assertEqual(len(self.q.due()),1)
        self.q.begin('1:2');self.q.retry('1:2');self.assertEqual(self.q.due(),[])
        q=DeliveryQueue(self.db,'ball');row=q.get('1:2')
        async def history(**kw):
            yield NS(author=NS(id=5),content='-# '+q.marker('1:2'),id=9)
            yield NS(author=NS(id=6),content='hello\n-# '+q.marker('1:2'),id=10)
        self.assertEqual(await q.reconcile(row,NS(history=history),6),10)
        q.sent('1:2',10);self.db.commit();q.enqueue('1:2',{},1)
        self.assertEqual(q.get('1:2')['state'],'sent')
    async def test_no_blind_retry(self):
        self.q.enqueue('x',{},1);self.q.begin('x')
        async def history(**kw):
            for i in range(501):yield NS(author=NS(id=2),content='noise',id=i)
        with self.assertRaises(RuntimeError):await self.q.reconcile(self.q.get('x'),NS(history=history),1)
    async def test_new_job_needs_no_history(self):
        self.q.enqueue('y',{},1)
        self.assertIsNone(await self.q.reconcile(self.q.get('y'),None,1))
        self.q.cancel('y');self.assertEqual(self.q.due(),[])
    async def test_scope_isolation(self):
        self.q.enqueue('x',{},1);q=DeliveryQueue(self.db,'prediction');q.enqueue('x',{},2);self.assertEqual(q.get('x')['channel_id'],2)
    async def test_revisions_and_return_to_old_result(self):
        a=self.q.enqueue_revision(10,{'winner':0},1)
        self.assertEqual(a,self.q.enqueue_revision(10,{'winner':0},1))
        b=self.q.enqueue_revision(10,{'winner':1},1)
        self.assertEqual(self.q.get(a)['state'],'cancelled')
        c=self.q.enqueue_revision(10,{'winner':0},1)
        self.assertNotEqual(a,c);self.assertNotEqual(b,c)
        self.assertEqual(self.q.get(b)['state'],'cancelled')
        self.assertEqual([r['job'] for r in self.q.due()],[c])
