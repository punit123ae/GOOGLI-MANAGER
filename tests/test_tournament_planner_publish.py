"""Real discord.py view/renderer checks, with remote API calls mocked."""
import importlib
from datetime import datetime, timezone, timedelta
import json
import os
import importlib.util
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cogs.tournaments import tournament_planner as p, tournament_flow as flow, comp_settings
from PIL import Image

HAS_DISCORD=importlib.util.find_spec("discord") is not None
if HAS_DISCORD:
    import discord
    from cogs.tournaments import tournament_admin as admin, tournament_publish as publish

def make(n=4):
    plan=p.validate_plan("Cup",[f"T{i}" for i in range(n)],[
        dict(competition="Main",name="Group Stage",source="all",kind="league",groups=1,legs=1,top=2)])
    p.refresh(plan)
    return plan

@unittest.skipUnless(HAS_DISCORD,"discord.py is not installed")
class PublishTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=p.TournamentStore(Path(self.tmp.name)/"planner.db")
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.cogs={}
        self.bot=SimpleNamespace(db=self.db,get_cog=lambda n:self.cogs.get(n),get_guild=lambda n:None,
                                 user=SimpleNamespace(id=999))
        self.admin=admin.TournamentAdmin(self.bot,self.store)
        self.pub=self.admin.publisher
        self.plan=make()
        self.store.create(1,self.plan)
        self.sid=self.store.current(1)[0]
        self.channel=Mock(spec=discord.TextChannel)
        self.channel.id=55
        self.channel.mention="<#55>"
        self.channel.send=AsyncMock()
        self.roles={10+i:SimpleNamespace(id=10+i,mention=f"<@&{10+i}>") for i in range(4)}
        self.guild=SimpleNamespace(id=1,name="Kashmir Titans",get_role=lambda n:self.roles.get(n),
                                   get_channel=lambda n:self.channel if n==55 else None,
                                   get_member=lambda n:SimpleNamespace(id=n,name=f"P{n}",display_name=f"P{n}"),
                                   me=SimpleNamespace(id=999,name="Googli"))
        self.team_roles={t.casefold():10+i for i,t in enumerate(self.plan["teams"])}
        self.stadiums={t.casefold():55 for t in self.plan["teams"]}

    async def test_real_schedule_parser(self):
        from cogs.matches.matchday import parse_fixtures
        with patch.object(publish,"display_brand",return_value="Kashmir Titans"):
            messages=publish.schedule_messages(self.guild,self.plan,self.plan["stages"][0],1,self.team_roles,self.stadiums,strict=True)
        self.assertEqual(len(messages),1)
        content=messages[0][2]
        rnd,fixtures=parse_fixtures(content)
        self.assertEqual(str(rnd),"1")
        self.assertEqual(len(fixtures),2)
        self.assertEqual([r["match_no"] for r in fixtures],["1","2"])
        self.assertTrue(all(r["channel_id"]==55 for r in fixtures))
        self.assertIn("## __GROUP A__",content)
        self.assertTrue(len(content)<2000)

    async def test_missing_stadium_stops_publication(self):
        with patch.object(publish,"display_brand",return_value="KT"):
            with self.assertRaises(p.PlanError):
                publish.schedule_messages(self.guild,self.plan,self.plan["stages"][0],1,self.team_roles,{},strict=True)

    async def test_points_background_real_renderer(self):
        mod=importlib.import_module("cogs.standings.points_table")
        self.cogs["PointsTable"]=mod.PointsTable.__new__(mod.PointsTable)
        with patch.object(publish,"display_brand",return_value="Kashmir Titans"):
            pages=await publish.point_pages(self.bot,self.guild,make(14))
        self.assertEqual(len(pages),2)
        self.assertEqual(pages[1][2],1)
        for page in pages:
            img=Image.open(BytesIO(page[-1]))
            self.assertEqual(img.size,(1672,941))   # Tie Breakers now use the Normal 10-per-page design
            self.assertEqual(img.format,"PNG")
            img.verify()

    async def test_classic_background_remains_available_as_backup(self):
        from cogs.rendering import points_table_designs as designs
        mod=importlib.import_module("cogs.standings.points_table")
        self.cogs["PointsTable"]=mod.PointsTable.__new__(mod.PointsTable)
        with patch.object(designs,"CLASSIC_NORMAL",True),patch.object(publish,"display_brand",return_value="Kashmir Titans"):
            pages=await publish.point_pages(self.bot,self.guild,make(14))
        self.assertEqual([Image.open(BytesIO(p[-1])).size for p in pages],[(1376,768)]*2)

    async def test_upsert_edits_same_message(self):
        msg=SimpleNamespace(id=77,edit=AsyncMock())
        self.channel.send.return_value=msg
        self.channel.fetch_message=AsyncMock(return_value=msg)
        await self.pub.upsert(self.guild,self.sid,"points:1:1:0",self.channel,"first")
        await self.pub.upsert(self.guild,self.sid,"points:1:1:0",self.channel,"second")
        self.channel.send.assert_awaited_once()
        msg.edit.assert_awaited_once()
        self.assertEqual(msg.edit.call_args.kwargs["content"],"second")

    async def test_modes_and_schedule_views(self):
        modes=admin.ModeView(self.admin,1,1)
        self.assertEqual(len(modes.menu.options),10)
        self.assertTrue(all(opt.description=="Stopped" for opt in modes.menu.options))
        channels=admin.ChannelView(self.admin,1,1)
        self.assertIn("All leaderboard images",channels.caption())
        schedule=admin.ScheduleView(self.admin,1,1,self.sid,self.plan)
        self.assertEqual(len(schedule.menu.options),3)
        self.assertEqual(schedule.selected,(1,1))

    async def test_stopped_worker_has_no_implicit_actions(self):
        await self.admin.tick(self.guild)
        self.assertEqual(self.admin.flow.rows(1,self.sid),[])

    async def test_result_publication_uses_legacy_format(self):
        fixture=self.plan["stages"][0]["fixtures"][0]
        p.record_result(self.plan,fixture["id"],"a")
        self.admin.flow.put(1,"channel:results",55)
        with patch.object(self.pub,"upsert",AsyncMock()) as send:
            await self.pub.run(self.guild,self.sid,self.plan,
                {"feature":"results","payload":__import__("json").dumps({"fixture":fixture["id"],"winner":fixture["winner"]})})
        text=send.call_args.args[4]
        self.assertIn("# __Match 1__",text)
        self.assertIn(f"> ***{fixture['winner']} won the match***",text)
        with patch.object(self.pub,"upsert",AsyncMock()) as send:
            await self.pub.run(self.guild,self.sid,self.plan,
                {"feature":"results","payload":__import__("json").dumps({"fixture":fixture["id"],"winner":"Wrong"})})
            send.assert_not_awaited()

    async def test_stats_import_once_report_and_leaderboards(self):
        from cogs.statistics import stats, lb
        fixture=self.plan["stages"][0]["fixtures"][0]
        uids=[1,2]
        row_a=(1,30,15,0,0,0,True)
        row_b=(2,0,0,20,12,1,False)
        self.db.execute("CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,competition TEXT,imported_by INTEGER)")
        def store_import(source,guid,author,competition,*args):
            self.db.execute("INSERT INTO stats_imports VALUES(?,?,?,?)",(source,guid,competition,author))
            self.db.commit()
        cog=SimpleNamespace(db=self.db,store_import=Mock(side_effect=store_import),
                            _match_team_snapshot=lambda *args:{1:fixture["a"],2:fixture["b"]})
        self.cogs["Stats"]=cog
        self.admin.flow.put(1,"channel:stats",55)
        for key in ("highest","wickets","fantasy"):
            self.admin.flow.set_mode(1,key,"automatic")
        src=SimpleNamespace(guild=self.guild,author=SimpleNamespace(id=publish.TRUSTED_STATS_AUTHOR),
                            id=123,content=publish.RAW_MARKER,jump_url="https://discord.com/channels/1/55/123")
        self.channel.fetch_message=AsyncMock(return_value=src)
        roster={1:{"name":fixture["a"],"members":[1]},2:{"name":fixture["b"],"members":[2]}}
        payload={"fixture":fixture["id"],"source":123,"channel":55}
        with patch.object(publish,"team_locations",return_value=(self.team_roles,self.stadiums)), \
             patch.object(stats,"parse_raw_stats",return_value=[row_a,row_b]), \
             patch.object(lb,"_team_rosters",return_value=roster), \
             patch.object(self.pub,"upsert",AsyncMock()) as send:
            with self.assertRaisesRegex(p.PlanError, "Run `\\+compsettings`, select this competition"):
                await self.pub.import_stats(self.guild,self.sid,self.plan["stages"][0],fixture,payload)
            self.channel.fetch_message.assert_not_awaited()
            cog.store_import.assert_not_called()
            comp_settings.confirm(self.db, 1, "MAIN TOURNAMENT", ranking="nrr", fielding_enabled=True)
            await self.pub.import_stats(self.guild,self.sid,self.plan["stages"][0],fixture,payload)
            await self.pub.import_stats(self.guild,self.sid,self.plan["stages"][0],fixture,payload)
            self.assertIn("30 runs",send.call_args.kwargs["embed"].description)
        cog.store_import.assert_called_once()
        self.assertEqual({r["feature"] for r in self.admin.flow.rows(1,self.sid)},{"highest","wickets","fantasy"})

    async def test_leaderboard_uses_original_view_and_three_metrics(self):
        from cogs.statistics import lb
        comp_settings.confirm(self.db, 1, "MAIN TOURNAMENT", ranking="nrr", fielding_enabled=True)
        self.admin.flow.put(1,"channel:leaderboards",55)
        cog=SimpleNamespace(bot=self.bot,_rows=lambda *args:{},
                            _fielding_rows=lambda *args:{},_batter_impact_rows=lambda *args:{},
                            avatar_bytes=AsyncMock(return_value=None),guild_icon_bytes=AsyncMock(return_value=None))
        self.cogs["LeaderboardCog"]=cog
        # Verify the exact +lb renderer is invoked with the selected metric.
        async def fake_payload(view):
            called.append((view.category,view.metric_key,view.metric_label))
            return None,discord.File(BytesIO(b"fake"),filename="leaderboard.jpg")
        called=[]
        with patch.object(lb.LeaderboardView,"make_payload",fake_payload),patch.object(self.pub,"upsert",AsyncMock()) as send:
            for metric in ("highest","wickets","fantasy"):
                await self.pub.leaderboard(self.guild,self.sid,metric,"MAIN TOURNAMENT")
        self.assertEqual(called,[("Batting","runs","Runs"),("Bowling","wickets","Wickets"),("Fantasy Points","fantasy","Total Fantasy Points")])
        self.assertEqual(send.await_count,3)
        self.assertEqual([call.args[4].splitlines()[0] for call in send.await_args_list],
                         ["**HIGHEST RUNS**","**HIGHEST WICKETS**","**MOST FANTASY POINTS**"])

    async def test_runs_aggregate_ranking_not_best_innings(self):
        from cogs.statistics import lb
        comp_settings.confirm(self.db, 1, "MAIN TOURNAMENT", ranking="nrr", fielding_enabled=False)
        self.admin.flow.put(1,"channel:leaderboards",55)
        row={"match":1,"imported_at":1.0,"runs":60,"balls_faced":24,
             "runs_conceded":20,"balls_bowled":12,"wickets":2,"not_out":False}
        rows={1:[row,dict(row,match=2,runs=40)],2:[dict(row,runs=90)]}
        self.cogs["LeaderboardCog"]=SimpleNamespace(bot=self.bot,_rows=lambda *args:rows,
                            _fielding_rows=lambda *args:{},_batter_impact_rows=lambda *args:{})
        async def inspect(view):
            self.assertEqual(view._generic_ranking(rows),[(1,100),(2,90)])
            return None,discord.File(BytesIO(b"fake"),filename="leaderboard.jpg")
        with patch.object(lb.LeaderboardView,"make_payload",inspect),patch.object(self.pub,"upsert",AsyncMock()):
            await self.pub.leaderboard(self.guild,self.sid,"highest","MAIN TOURNAMENT")

    async def test_scorecard_approval_records_winner_and_updates_standings(self):
        from cogs.tournaments import tournament_winner as w
        fixture=self.plan["stages"][0]["fixtures"][0]
        self.admin.flow.release(1,self.sid,[(fixture["id"],55)])
        self.admin.flow.set_mode(1,"winner","approval")
        self.admin.flow.set_mode(1,"results","automatic")
        self.admin.flow.set_mode(1,"points","automatic")
        self.admin.flow.put(1,"channel:results",55)
        source=SimpleNamespace(id=123,channel=self.channel,guild=self.guild,
            created_at=datetime.now(timezone.utc),author=SimpleNamespace(id=w.TRUSTED_AUTHOR,bot=True),
            webhook_id=None,content="Result Scorecard",embeds=[],
            attachments=[SimpleNamespace(filename="result.png",content_type="image/png",
                            url="https://cdn.discordapp.com/attachments/55/999/result.png")])
        self.channel.fetch_message=AsyncMock(return_value=source)
        session=AsyncMock()
        self.cogs["AutoResults"]=SimpleNamespace(_new_session=lambda:session,
            _download=AsyncMock(return_value=b"scorecard"),_ocr=AsyncMock(
                return_value=f"{fixture['a']} vs {fixture['b']} {fixture['a']} won the game by 5 runs"))
        with patch.object(publish,"team_locations",return_value=(self.team_roles,self.stadiums)),patch.dict(os.environ,{"OCR_SPACE_API_KEY":"test"}):
            await self.admin.on_message(source)
            await self.admin.on_message(source)
            job=self.admin.flow.claim(1,self.sid)
            self.assertEqual(job["feature"],"winner_scan")
            self.admin.flow.finish(job,"done",await self.pub.run(self.guild,self.sid,self.plan,job))
            proposals=self.admin.flow.rows(1,self.sid,("approval",))
            self.assertEqual(len(proposals),1)
            self.assertEqual(proposals[0]["feature"],"winner")
            self.assertIsNone(p.find_match(self.store.current(1)[2],fixture["id"])[1]["winner"])
            self.assertIsNone(self.admin.flow.claim(1,self.sid))
            self.assertTrue(self.admin.flow.decide(1,self.sid,proposals[0]["id"],True))
            job=self.admin.flow.claim(1,self.sid)
            self.admin.flow.finish(job,"done",await self.pub.run(self.guild,self.sid,self.plan,job))
            _,revision,plan=self.store.current(1)
            stage,saved=p.find_match(plan,fixture["id"])
            self.assertEqual(revision,1)
            self.assertEqual(saved["winner"],fixture["a"])
            self.assertEqual(saved["result_evidence"]["margin"],"won by 5 runs")
            self.assertEqual(saved["flow_event"]["features"],["results","points"])
            self.assertEqual(next(r for r in p.standings(stage,1) if r["team"]==fixture["a"])["wins"],1)
            with patch.object(self.pub,"upsert",AsyncMock()) as send:
                await self.pub.run(self.guild,self.sid,plan,{"feature":"results","payload":json.dumps({"fixture":fixture["id"],"winner":fixture["a"]})})
                self.assertIn(f"[{fixture['a']}](https://discord.com/channels/1/55/123) won by 5 runs",send.call_args.args[4])
            self.assertIn("no result overwritten",await self.pub.run(self.guild,self.sid,plan,job))
            p.correct_result(plan,fixture["id"],"b")
            self.assertNotIn("result_evidence",saved)

    async def test_stale_scorecard_not_queued(self):
        from cogs.tournaments import tournament_winner as w
        fixture=self.plan["stages"][0]["fixtures"][0]
        self.admin.flow.release(1,self.sid,[(fixture["id"],55)])
        self.admin.flow.set_mode(1,"winner","automatic")
        message=SimpleNamespace(id=123,channel=self.channel,guild=self.guild,
            created_at=datetime.now(timezone.utc)-timedelta(days=1),
            author=SimpleNamespace(id=w.TRUSTED_AUTHOR,bot=True),webhook_id=None,
            content="Result Scorecard",embeds=[],attachments=[SimpleNamespace(filename="result.png",content_type="image/png",
            url="https://cdn.discordapp.com/attachments/55/999/result.png")])
        with patch.object(publish,"team_locations",return_value=(self.team_roles,self.stadiums)):
            await self.admin.observe_scorecard(message)
        self.assertEqual(self.admin.flow.rows(1,self.sid),[])

    async def test_real_leaderboard_images(self):
        from cogs.statistics import lb
        comp_settings.confirm(self.db, 1, "MAIN TOURNAMENT", ranking="nrr", fielding_enabled=False)
        self.admin.flow.put(1,"channel:leaderboards",55)
        row={"match":1,"imported_at":1.0,"runs":48,"balls_faced":24,
             "runs_conceded":20,"balls_bowled":12,"wickets":2,"not_out":False}
        cog=lb.LeaderboardCog(self.bot)
        cog._rows=lambda *args:{1:[row]}
        self.cogs["LeaderboardCog"]=cog
        with patch("cogs.shared.brand.display_brand",return_value="Kashmir Titans"),patch.object(self.pub,"upsert",AsyncMock()) as send:
            for metric in ("highest","wickets","fantasy"):
                await self.pub.leaderboard(self.guild,self.sid,metric,"MAIN TOURNAMENT")
                card=send.call_args.args[5]
                im=Image.open(card.fp)
                self.assertEqual((im.format,im.size),("JPEG",(1024,1535)))
                im.verify()

    async def test_planner_lock_keeps_recovery_record_and_legacy_mode(self):
        from cogs.automation.autolock import AutoLock
        self.db.row_factory=sqlite3.Row
        cog=AutoLock(self.bot)
        self.cogs["TournamentAdmin"]=self.admin
        self.channel.guild=SimpleNamespace(id=1,default_role=object())
        self.channel.overwrites_for=Mock(return_value=SimpleNamespace(send_messages=True))
        with patch.object(cog,"_set_channel_permission",AsyncMock()) as setter:
            await cog.planner_lock(self.channel)
            setter.assert_awaited_once()
        row=self.db.execute("SELECT * FROM autolock_channels").fetchone()
        self.assertEqual((row["enabled"],row["locked_by_autolock"],row["original_send_messages"]),(0,1,1))
        self.admin.flow.release(1,self.sid,[(self.plan["stages"][0]["fixtures"][0]["id"],55)])
        self.db.execute("UPDATE autolock_channels SET enabled=1")
        self.db.commit()
        with patch.object(cog,"_set_channel_permission",AsyncMock()) as setter:
            await cog._apply_lock(1,55)
            setter.assert_not_awaited()

    async def test_raw_listener_trusted_home_stadium_and_release(self):
        from cogs.statistics import stats, lb
        fixture=self.plan["stages"][0]["fixtures"][0]
        self.admin.flow.set_mode(1,"stats","approval")
        self.admin.flow.set_mode(1,"lock","automatic")
        self.admin.flow.release(1,self.sid,[(fixture["id"],55)])
        roster={1:{"name":fixture["a"],"members":[1]},2:{"name":fixture["b"],"members":[2]}}
        message=SimpleNamespace(guild=self.guild,channel=self.channel,author=SimpleNamespace(id=0),id=123,
                                content=publish.RAW_MARKER)
        with patch.object(publish,"team_locations",return_value=(self.team_roles,self.stadiums)), \
             patch.object(stats,"parse_raw_stats",return_value=[(1,0,0,0,0,0,False),(2,0,0,0,0,0,False)]), \
             patch.object(lb,"_team_rosters",return_value=roster):
            await self.admin.on_message(message)
            self.assertEqual(self.admin.flow.rows(1,self.sid),[])
            message.author.id=publish.TRUSTED_STATS_AUTHOR
            message.channel=SimpleNamespace(id=56)
            await self.admin.on_message(message)
            self.assertEqual(self.admin.flow.rows(1,self.sid),[])
            message.channel=self.channel
            await self.admin.on_message(message)
            await self.admin.on_message(message)
        jobs={r["feature"]:r["state"] for r in self.admin.flow.rows(1,self.sid)}
        self.assertEqual(jobs,{"stats":"approval","lock":"pending"})

    async def test_open_match_never_supersedes_unrelated_negotiation(self):
        import json
        fixture=self.plan["stages"][0]["fixtures"][0]
        self.admin.flow.release(1,self.sid,[(fixture["id"],55)])
        self.db.row_factory=sqlite3.Row
        self.db.execute("CREATE TABLE matchday_negotiations(id INTEGER,guild_id INTEGER,channel_id INTEGER,status TEXT,match_no TEXT,role_a_id INTEGER,role_b_id INTEGER,team_a_name TEXT,team_b_name TEXT,match_id TEXT,opened_at REAL)")
        md=SimpleNamespace(db=self.db,_open_one=AsyncMock(return_value=(True,"Opened")))
        self.cogs["MatchDay"]=md
        payload={"feature":"open","payload":json.dumps({"fixture":fixture["id"]})}
        with patch.object(publish,"team_locations",return_value=(self.team_roles,self.stadiums)):
            self.db.execute("INSERT INTO matchday_negotiations VALUES(1,1,55,'open','99',12,13,'Unknown','Other',NULL,0)")
            with self.assertRaises(p.PlanError):
                await self.pub.run(self.guild,self.sid,self.plan,payload)
            md._open_one.assert_not_awaited()
            self.db.execute("DELETE FROM matchday_negotiations")
            await self.pub.run(self.guild,self.sid,self.plan,payload)
            md._open_one.assert_awaited_once()

    async def test_stats_import_not_marked_done_when_rpwr_cannot_save(self):
        from cogs.statistics import stats, lb
        fixture=self.plan["stages"][0]["fixtures"][0]
        row_a=(1,30,15,20,12,1,True)
        row_b=(2,20,12,30,15,1,False)
        self.db.execute("CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id INTEGER,competition TEXT,imported_by INTEGER)")
        stored=[]
        def store_import(source,guid,author,competition,*args):
            stored.append(source)
            self.db.execute("INSERT INTO stats_imports VALUES(?,?,?,?)",(source,guid,competition,author))
            self.db.commit()
        cog=SimpleNamespace(db=self.db,store_import=Mock(side_effect=store_import),
                            _match_team_snapshot=lambda *args:{1:fixture["a"],2:fixture["b"]})
        self.cogs["Stats"]=cog
        comp_settings.confirm(self.db,1,"MAIN TOURNAMENT",ranking="nrr",fielding_enabled=True)
        self.admin.flow.put(1,"channel:stats",55)
        self.admin.flow.set_mode(1,"stats","automatic")
        src=SimpleNamespace(guild=self.guild,author=SimpleNamespace(id=publish.TRUSTED_STATS_AUTHOR),
                            id=321,content=publish.RAW_MARKER,jump_url="https://discord.com/channels/1/55/321")
        self.channel.fetch_message=AsyncMock(return_value=src)
        roster={1:{"name":fixture["a"],"members":[1]},2:{"name":fixture["b"],"members":[2]}}
        payload={"fixture":fixture["id"],"source":321,"channel":55}
        self.admin.flow.release(1,self.sid,[(fixture["id"],55)])
        self.admin.flow.enqueue(1,self.sid,"stats",fixture["id"],payload)
        with patch.object(publish,"team_locations",return_value=(self.team_roles,self.stadiums)), \
             patch.object(stats,"parse_raw_stats",return_value=[row_a,row_b]), \
             patch.object(lb,"_team_rosters",return_value=roster), \
             patch.object(self.pub,"upsert",AsyncMock()) as send, \
             patch.object(self.admin.store,"save",side_effect=p.PlanError("plan changed")):
            await self.admin.tick(self.guild)
        job=next(r for r in self.admin.flow.rows(1,self.sid) if r["feature"]=="stats")
        self.assertEqual(job["state"],"error",job)
        self.assertIn("Ranking statistics were not recorded",job["note"])
        send.assert_not_awaited()
        saved=p.find_match(self.admin.store.current(1)[2],fixture["id"])[1]
        self.assertNotIn("stats",saved)
        self.assertTrue(stored)
