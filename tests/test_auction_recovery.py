import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from cogs.teams.auction import Auction
from cogs.statistics.stats import fantasy_raw_points


class AuctionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def make_auction(self, succeeds):
        row = dict(id=1, status='paused', current_player=2, view_message=None, current_team=3, paused_left=8, timer_seconds=15)
        eng = NS(get=lambda aid: row, resume=Mock(), pause=Mock())
        return NS(need_staff=AsyncMock(return_value=True), active=lambda ctx: row,
                  _lock=lambda aid: asyncio.Lock(), eng=eng, posting=set(),
                  post_lot=AsyncMock(return_value=succeeds), db=NS(execute=Mock(),commit=Mock()),
                  _ensure=Mock(), boards=Mock())
    async def test_success_preserves_lot_and_restarts_clock(self):
        o=self.make_auction(True);ctx=NS(send=AsyncMock())
        await Auction.resume.callback(o,ctx)
        o.eng.resume.assert_called_once_with(1)
        o.post_lot.assert_awaited_once_with(1)
        o.eng.pause.assert_not_called()
        o._ensure.assert_called_once_with(1)
        self.assertFalse(o.posting)
        self.assertIn('SET deadline', o.db.execute.call_args.args[0])
    async def test_failure_pauses_without_discarding_bids(self):
        o=self.make_auction(False);ctx=NS(send=AsyncMock())
        await Auction.resume.callback(o,ctx)
        o.eng.pause.assert_called_once_with(1)
        o._ensure.assert_not_called()
        self.assertFalse(o.posting)
        self.assertIn('paused_left',o.db.execute.call_args.args[0])
    async def test_no_text_bid_without_visible_nomination(self):
        self.assertFalse(Auction.text_bid_eligible(NS(posting=set()), {'id':1,'status':'live','current_player':2,'view_message':None}, 4,'cmd'))


class FantasyContractTests(unittest.TestCase):
    def test_aggregate_and_match_level_are_distinct_existing_rules(self):
        rows=[dict(balls_bowled=6,wickets=0,runs_conceded=20),dict(balls_bowled=6,wickets=1,runs_conceded=10)]
        self.assertAlmostEqual(fantasy_raw_points(rows)[2],1.8)
        self.assertAlmostEqual(sum(fantasy_raw_points([r])[2] for r in rows),-8.2)
