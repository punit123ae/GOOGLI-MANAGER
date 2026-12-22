"""Offline player-draft publication checks; no live Discord calls."""
import asyncio
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from cogs.teams import auction as mod


class AuctionRateLimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 100.0
        self.channels = {}
        for cid in (1, 2):
            message = NS(id=100 + cid, edit=AsyncMock())
            self.channels[cid] = NS(id=cid, message=message,
                                    get_partial_message=Mock(return_value=message),
                                    send=AsyncMock(return_value=message))
        bot = NS(loop=asyncio.get_running_loop(), get_channel=self.channels.get,
                 get_guild=lambda _: None)
        with patch.object(mod, "DB", ":memory:"):
            self.auc = mod.Auction(bot)
        self.addCleanup(self.auc.db.close)
        self.eng = self.auc.eng
        self.aid = self.eng.create(1, "Draft", 99)
        self.auc.db.execute("UPDATE auctions SET view_channel=1, display='embed' WHERE id=?", (self.aid,))
        self.auc.db.commit()
        self.eng.set_log_channel(self.aid, "bids", 2)
        self.eng.set_log_channel(self.aid, "hot", 2)
        self.eng.save_log_message(self.aid, "bids", "", 2, 102)
        self.clock = patch.object(mod, "time", NS(monotonic=lambda: self.now, time=time.time))
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.embed = lambda title: discord.Embed(title=title)

    async def test_same_board_edits_are_coalesced_and_final_state_survives(self):
        ch = self.channels[2]
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("bid 1"))
        for i in range(2, 11):
            self.now += 1
            await self.auc._put_board(self.aid, "bids", "", 2, self.embed(f"bid {i}"))
        self.assertEqual(ch.message.edit.await_count, 1)
        self.assertIn(self.aid, self.auc.board_dirty)
        self.now = 110
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("Final sold"))
        self.assertEqual(ch.message.edit.await_count, 2)
        self.assertEqual(ch.message.edit.call_args.kwargs["embed"].title, "Final sold")
        self.now = 130
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("Final sold"))
        self.assertEqual(ch.message.edit.await_count, 2)
        ch.send.assert_not_awaited()

    async def test_separate_boards_in_same_channel_are_paced(self):
        ch = self.channels[2]
        self.eng.save_log_message(self.aid, "hot", "", 2, 203)
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("bid"))
        await self.auc._put_board(self.aid, "hot", "", 2, self.embed("hot"))
        self.assertEqual(ch.message.edit.await_count, 1)
        self.now += mod.BOARD_CHANNEL_INTERVAL + .01
        await self.auc._put_board(self.aid, "hot", "", 2, self.embed("hot latest"))
        self.assertEqual(ch.message.edit.await_count, 2)

    async def test_429_respects_longer_retry_and_never_recreates_board(self):
        ch = self.channels[2]
        response = NS(status=429, reason="Too Many Requests", headers={"Retry-After": "25"})
        ch.message.edit.side_effect = [discord.HTTPException(response, "rate limited"), None]
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("first"))
        self.now = 124
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("second"))
        self.assertEqual(ch.message.edit.await_count, 1)
        self.now = 125
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("latest"))
        self.assertEqual(ch.message.edit.await_count, 2)
        self.assertEqual(ch.message.edit.call_args.kwargs["embed"].title, "latest")
        ch.send.assert_not_awaited()

    async def test_300_changes_use_at_most_six_edits_in_a_minute(self):
        ch = self.channels[2]
        for i in range(300):
            self.now = 100 + i / 5
            await self.auc._put_board(self.aid, "bids", "", 2, self.embed(f"bid {i}"))
        self.assertEqual(ch.message.edit.await_count, 6)
        self.now = 160
        await self.auc._put_board(self.aid, "bids", "", 2, self.embed("final latest"))
        self.assertEqual(ch.message.edit.await_count, 7)
        self.assertEqual(ch.message.edit.call_args.kwargs["embed"].title, "final latest")

    async def test_native_timestamp_does_not_edit_superseded_bids(self):
        aid = self.aid
        for i in range(2):
            ok, tid = self.eng.add_team(aid, 1, f"Team {i}")
            self.assertTrue(ok)
            self.eng.set_captain(aid, tid, 10 + i)
        _, pid = self.eng.add_player(aid, "Player")
        self.eng.start_session(aid)
        self.assertTrue(self.eng.start_lot(aid, pid))
        self.auc.db.execute("UPDATE auctions SET view_message=101 WHERE id=?", (aid,))
        self.auc.db.commit()
        ch = self.channels[1]
        old = NS(edit=AsyncMock())
        latest = NS(edit=AsyncMock())
        ch.send.side_effect = [old, latest]
        self.auc.boards = Mock()  # the separate board tests exercise refreshes
        for uid in (10, 11):
            before = self.eng.get(aid)
            ok, _, _ = self.eng.place_bid(1, uid, "", "cmd")
            self.assertTrue(ok)
            a = self.eng.get(aid)
            player = self.eng.current(a)
            team = self.eng.team_by_id(a["current_team"])
            await self.auc.announce_bid(aid, before["current_team"],
                                       dict(auction=dict(a), player=dict(player), team=dict(team),
                                            next_bid=self.eng.min_bid(a, player)))
        old.edit.assert_not_awaited()
        latest.edit.assert_not_awaited()
        closing = next(f.value for f in ch.send.call_args.kwargs["embed"].fields if f.name == "Closes")
        self.assertIn(":R>", closing)
        self.assertIn("latest", closing)
        await self.auc.retire_bid(aid, "Bidding closed")
        latest.edit.assert_awaited_once()
        self.assertEqual(next(f.value for f in latest.edit.call_args.kwargs["embed"].fields
                              if f.name == "Bid window"), "Bidding closed")
        old.edit.assert_not_awaited()
