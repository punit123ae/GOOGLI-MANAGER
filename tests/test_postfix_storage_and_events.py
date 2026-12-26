import asyncio
import json
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
import discord
from cogs.teams import registration as teams1
from cogs.teams.registration import TeamCore, TeamListView
from cogs.teams.teamleaders import TeamLeaders
from cogs.automation.autolock import AutoLock
from cogs.statistics.balltrack import BallTrack
from cogs.teams.auction import Auction

def memory_db():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    return db

class Teams(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=memory_db()
        self.addCleanup(self.db.close)
        self.db.execute("""CREATE TABLE registered_teams(id INTEGER PRIMARY KEY,guild_id INTEGER,name TEXT,name_key TEXT,captain_id INTEGER,vice_captain_id INTEGER,logo_url TEXT,status TEXT,applicant_id INTEGER,approval_channel_id INTEGER,approval_message_id INTEGER,created_at TEXT,decided_by INTEGER,UNIQUE(guild_id,name_key))""")
        self.db.executemany("INSERT INTO registered_teams(id,guild_id,name,name_key,captain_id,status,created_at) VALUES(?,?,?,?,?,?,?)",[(1,1,"Alpha","alpha",5,"approved","2026-01-02"),(2,1,"Beta","beta",6,"rejected","2026-01-01"),(3,2,"Alpha","alpha",7,"approved","2026-01-01")])
        self.core=object.__new__(TeamCore)
        self.core.bot=NS(add_view=Mock())
        self.core.db=self.db
        self.core._init_db()

    async def test_pending_team_approvals_are_restored_by_message_id(self):
        self.db.executemany(
            "INSERT INTO registered_teams(id,guild_id,name,name_key,status,approval_message_id) VALUES(?,?,?,?,?,?)",
            [(4, 1, "Delta", "delta", "pending", 555), (5, 1, "Echo", "echo", "pending", 556),
             (6, 2, "Foxtrot", "foxtrot", "rejected", 557)],
        )
        self.core._init_db()
        restored = {call.kwargs["message_id"]: call.args[0].team_id for call in self.core.bot.add_view.call_args_list
                    if isinstance(call.args[0], teams1.TeamApprovalView)}
        self.assertEqual(restored, {555: 4, 556: 5})

    async def test_team_application_and_join_request_cannot_be_pending_together(self):
        cog = object.__new__(teams1.TeamRegistration)
        cog.db = self.db
        cog._feature_blocked = AsyncMock(return_value=False)
        ctx = NS(guild=NS(id=1), author=NS(id=42), reply=AsyncMock())
        self.db.execute(
            "INSERT INTO registered_teams(guild_id,name,name_key,status,applicant_id) VALUES(1,'Delta','delta','pending',42)"
        )
        await cog.join_team.callback(cog, ctx, team_name="Alpha")
        self.assertIn("application for **Delta**", ctx.reply.call_args.args[0])
        await cog.create_team.callback(cog, ctx)
        self.assertIn("application for **Delta**", ctx.reply.call_args.args[0])
        self.db.execute("UPDATE registered_teams SET status='rejected' WHERE applicant_id=42")
        self.db.execute("INSERT INTO team_join_requests(guild_id,team_id,user_id,status,created_at) "
                        "VALUES(1,1,42,'pending','2026-01-03')")
        await cog.create_team.callback(cog, ctx)
        self.assertIn("request to join **Alpha**", ctx.reply.call_args.args[0])
    async def test_team_number_migration_idempotent(self):
        rows=lambda: [tuple(r) for r in self.db.execute("SELECT id,team_number,name_key FROM registered_teams ORDER BY id")]
        before=rows()
        self.assertEqual([r[:2] for r in before],[(1,2),(2,1),(3,1)])
        self.core._init_db()
        self.assertEqual(rows(),before)
    async def test_team_list_relative_pages(self):
        for i in range(10,31):
            self.db.execute("INSERT INTO registered_teams(id,guild_id,name,name_key,status) VALUES(?,1,?,?,'approved')",(i,str(i),str(i)))
        cog=NS(db=self.db,make_teamlist_embed=lambda gid,p: discord.Embed(title=str(p)))
        v=TeamListView(cog,1)
        async def edit(**kw): await asyncio.sleep(.01)
        def interaction(): return NS(response=NS(defer=AsyncMock()),edit_original_response=AsyncMock(side_effect=edit))
        await asyncio.gather(v.next_page(interaction()),v.next_page(interaction()))
        self.assertEqual(v.page,2)
        await asyncio.gather(v.previous_page(interaction()),v.previous_page(interaction()))
        self.assertEqual(v.page,0)
        v.stop()
    async def test_team_ping_concurrent(self):
        from cogs.teams.administration import TeamCommandsA
        self.core._ensure_ping_tables=lambda: TeamCommandsA._ensure_ping_tables(self.core)
        self.db.execute("INSERT INTO team_role_settings(team_id,role_id) VALUES(1,20)")
        role=NS(id=20,mention="<@&20>")
        cog=TeamLeaders(NS(get_cog=lambda _:self.core))
        async def send(*args,**kwargs): await asyncio.sleep(.01)
        sender=AsyncMock(side_effect=send)
        ctx=NS(guild=NS(id=1,get_role=lambda _:role),author=NS(id=5),send=sender,reply=AsyncMock())
        await asyncio.gather(TeamLeaders.ping_team.callback(cog,ctx),TeamLeaders.ping_team.callback(cog,ctx))
        self.assertEqual(sender.await_count,1)
        self.assertEqual(ctx.reply.await_count,1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM team_ping_usage").fetchone()[0],1)

class AutoLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_permission_failure_and_stop_recovery(self):
        db=memory_db();self.addCleanup(db.close)
        channel=Mock(spec=discord.TextChannel)
        channel.id=2;channel.mention="#stadium";channel.guild=NS(id=1,default_role=Mock())
        channel.overwrites_for=Mock(return_value=discord.PermissionOverwrite(send_messages=True))
        error=discord.Forbidden(NS(status=403,reason="Forbidden"),"denied")
        channel.set_permissions=AsyncMock(side_effect=error)
        channel.send=AsyncMock()
        cog=AutoLock(NS(db=db,get_channel=lambda _:channel,get_cog=lambda _:None))
        cog._permitted=AsyncMock(return_value=True)
        db.execute("INSERT INTO autolock_channels(guild_id,channel_id) VALUES(1,2)")
        await cog._lock_after_delay(1,2,0)
        row=lambda: db.execute("SELECT * FROM autolock_channels").fetchone()
        self.assertEqual((row()["locked_by_autolock"],row()["original_send_messages"]),(1,1))
        ctx=NS(guild=channel.guild,channel=channel,reply=AsyncMock())
        await AutoLock.stopautolock.callback(cog,ctx)
        self.assertEqual(row()["enabled"],1)
        channel.set_permissions.side_effect=None
        await AutoLock.stopautolock.callback(cog,ctx)
        self.assertEqual((row()["enabled"],row()["locked_by_autolock"]),(0,0))
        self.assertIs(channel.set_permissions.call_args.kwargs["overwrite"].send_messages,True)

class BallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=memory_db();self.addCleanup(self.db.close)
        self.cog=BallTrack(NS(db=self.db))
        self.cog.active.add(2)
        self.cog._arm_if_end=Mock()
    async def test_partial_edit_merges_and_explicit_empty(self):
        c=self.cog
        c._save(1,2,3,"create","text",[{"title":"status"}],[{"type":1}])
        await c.on_raw_message_edit(NS(channel_id=2,message_id=3,guild_id=1,data={"embeds":[]}))
        last=self.db.execute("SELECT * FROM ball_raw ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((last["content"],json.loads(last["embeds"]),json.loads(last["components"])),("text",[],[{"type":1}]))
        await c.on_raw_message_edit(NS(channel_id=2,message_id=99,guild_id=1,data={"content":"unknown"}))
        await c.on_raw_message_edit(NS(channel_id=2,message_id=3,guild_id=1,data={"author":{"id":"999"},"content":"other"}))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ball_raw").fetchone()[0],2)
    async def test_raw_and_global_emoji_cache_invalidation(self):
        c=self.cog
        c._info_rows=Mock(return_value=[])
        match=dict(message_id=3,versions=1,start=0,end=float("inf"))
        guild=NS(members=[])
        c._save(1,2,3,"create","",[{"title":"status"}],[])
        with patch("cogs.statistics.balltrack.ballparse.analyse",side_effect=lambda *a,**k:object()) as analyse,patch("cogs.statistics.balltrack.ballparse.match_info",return_value={}):
            first=c._result_info(2,match,guild)[0]
            self.assertIs(c._result_info(2,match,guild)[0],first)
            c._save(1,2,4,"create","",[{"title":"AFK"}],[])
            second=c._result_info(2,match,guild)[0]
            self.assertIsNot(second,first)
            self.db.execute("INSERT INTO ball_emoji(emoji_id,kind,value) VALUES('123','runs',4)")
            self.assertIsNot(c._result_info(2,match,guild)[0],second)
            self.assertEqual(analyse.call_count,3)

class AuctionTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_button_and_modal_cannot_bid_new_lot(self):
        lot=dict(id=1,current_team=None,current_player=2,view_message=100)
        eng=NS(latest=lambda _:lot,live=lambda _:lot,place_bid=Mock())
        lock=asyncio.Lock()
        cog=NS(eng=eng,_lock=lambda _:lock,posting=set())
        interaction=NS(guild_id=1,user=NS(id=5),message=NS(id=99),response=NS(defer=AsyncMock()),followup=NS(send=AsyncMock()))
        await Auction.button_bid(cog,interaction,None)
        await Auction.button_bid(cog,interaction,None,nomination_message_id=98)
        eng.place_bid.assert_not_called()
        self.assertEqual(interaction.followup.send.await_count,2)
        self.assertIn("no longer active",interaction.followup.send.call_args.args[0])
