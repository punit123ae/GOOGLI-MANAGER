"""The active planner is authoritative without rewriting historical records."""
import importlib
import importlib.util
from datetime import datetime, timezone, timedelta
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cogs.tournaments import comp_settings, tournament_bridge as bridge, tournament_flow as flow, tournament_planner as p

HAS_DISCORD = importlib.util.find_spec("discord") is not None
if HAS_DISCORD:
    from cogs.tournaments import tournament_admin as admin, tournament_publish as publish, competitions as comps


def make():
    return p.validate_plan("Cup", ["A", "B", "C", "D"], [
        dict(competition="Main", name="Groups", source="all", kind="league", groups=1, legs=1, top=2),
        dict(competition="Side", name="Groups", source="all", kind="league", groups=1, legs=1, top=2),
    ])


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path=Path(tmp.name)/"planner.db"
        self.store=p.TournamentStore(path)
        self.flow=flow.FlowStore(path)
        self.cog=SimpleNamespace(store=self.store,flow=self.flow)
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.bot=SimpleNamespace(db=db,get_cog=lambda _:self.cog)
        self.cog.bot=self.bot
        self.store.create(1,make())
        self.sid,self.rev,self.plan=self.store.current(1)

    def test_select_real_stages_and_reject_ambiguity(self):
        state=bridge.active(self.bot,1)
        with self.assertRaisesRegex(p.PlanError,"Ambiguous"):
            bridge.resolve_stage(self.plan,"Groups")
        self.assertEqual(bridge.resolve_stage(self.plan,"Side / Groups")["id"],2)
        self.assertEqual(bridge.selected_stage(state,1)["id"],1)
        bridge.remember_stage(state,1,bridge.resolve_stage(self.plan,"#2"))
        self.assertEqual(bridge.selected_stage(bridge.active(self.bot,1),1)["id"],2)
        self.assertIsNone(bridge.active(self.bot,2))
        self.store.create(1,make(),expected=(self.sid,self.rev))
        self.assertEqual(bridge.selected_stage(bridge.active(self.bot,1),1)["id"],1)

    def test_result_updates_shared_status(self):
        stage=self.plan["stages"][0]
        match=stage["fixtures"][0]
        before=len(bridge.pending_matches(self.plan,stage))
        p.record_result(self.plan,match["id"],"a")
        self.store.save(1,self.sid,self.rev,self.plan)
        _,_,_,fresh=bridge.active(self.bot,1)
        self.assertEqual(len(bridge.pending_matches(fresh,fresh["stages"][0])),before-1)
        self.assertIn("2 pts"," ".join(bridge.team_status(fresh,match["a"])))
        self.assertIn("Group A"," ".join(bridge.group_lines(fresh["stages"][0])))
        self.assertEqual(bridge.team_status(fresh,"Unregistered"),[])
        pages=flow.table_pages(fresh["stages"][0],10)
        self.assertEqual(sum(row["points"] for page in pages for row in page[3]),2)

    def test_team_status_displays_nrr_for_nrr_stage(self):
        _,_,plan=self.store.current(1)
        p.set_ranking(plan,"Main","nrr")
        lines=bridge.team_status(plan,"A")
        self.assertIn("NRR N/A"," ".join(lines))
        self.assertNotIn("RPWR"," ".join(lines))

    def test_bindings_and_schedule_scope(self):
        fixture=self.plan["stages"][0]["fixtures"][0]
        fid=fixture["id"]
        self.flow.release(1,self.sid,[(fid,99)])
        self.flow.save_post(1,self.sid,"schedule:1:1:1:0",98,123)
        self.assertEqual(self.flow.schedule_post(1,self.sid,98,123),"schedule:1:1:1:0")
        self.assertIsNone(self.flow.schedule_post(2,self.sid,98,123))
        self.assertIsNone(self.flow.schedule_post(1,self.sid,99,123))
        source=SimpleNamespace(id=123,channel=SimpleNamespace(id=99))
        target=(self.cog,self.sid,fixture,"MAIN",{})
        guild=SimpleNamespace(id=1)
        with self.assertRaisesRegex(p.PlanError,"Run `\\+compsettings`, select this competition"):
            bridge.reserve_manual_stats(guild,source,target)
        self.assertIsNone(self.flow.raw_binding(1,self.sid,fid))
        comp_settings.confirm(self.bot.db,1,"MAIN",5,ranking="tiebreak",fielding_enabled=False)
        bridge.reserve_manual_stats(guild,source,target)
        bridge.reserve_manual_stats(guild,source,target)
        self.assertEqual(self.flow.raw_binding(1,self.sid,fid),(123,99))
        self.assertEqual(self.flow.raw_fixture(1,self.sid,123),fid)
        with self.assertRaises(p.PlanError):
            bridge.reserve_manual_stats(guild,SimpleNamespace(id=124,channel=source.channel),target)
        self.store.create(1,make(),expected=(self.sid,self.rev))
        self.assertFalse(self.flow.bind_raw(1,self.sid,"S1-M2",125,99))
        with self.assertRaises(p.PlanError):
            bridge.reserve_manual_stats(guild,source,target)

    def test_legacy_when_no_active_season(self):
        self.assertIsNone(bridge.active(self.bot,2))
        self.assertIsNone(bridge.active(SimpleNamespace(get_cog=lambda _:None),1))


@unittest.skipUnless(HAS_DISCORD,"discord.py is not installed")
class CommandBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.store=p.TournamentStore(Path(tmp.name)/"planner.db")
        self.bot=SimpleNamespace(db=self.db,get_cog=lambda name:self.cog if name=="TournamentAdmin" else None)
        self.cog=admin.TournamentAdmin(self.bot,self.store)
        self.store.create(1,make())
        self.sid,self.rev,self.plan=self.store.current(1)
        self.ctx=SimpleNamespace(guild=SimpleNamespace(id=1),author=SimpleNamespace(id=5),
                                 channel=SimpleNamespace(id=99),send=AsyncMock(),reply=AsyncMock())

    async def test_points_commands_use_plan(self):
        mod=importlib.import_module("cogs.standings.points_table")
        obj=mod.PointsTable.__new__(mod.PointsTable)
        obj.bot=self.bot
        obj._allowed=AsyncMock(return_value=True)
        with patch.object(mod,"_stage_list",side_effect=AssertionError("legacy stage lookup")), \
             patch.object(publish,"point_pages",new=AsyncMock(return_value=[(2,1,0,"A",b"fake image")])) as render:
            await mod.PointsTable.points_stage.callback(obj,self.ctx,stage_name="#2")
            await mod.PointsTable.points.callback(obj,self.ctx)
            self.assertEqual(render.call_args.args[-1],2)
            await mod.PointsTable.missing_results.callback(obj,self.ctx)
        self.assertIn("pending result(s)",self.ctx.send.call_args.args[0])

    async def test_stage_listing_and_disabled_legacy_write(self):
        from cogs.tournaments import groups
        obj=groups.Groups.__new__(groups.Groups)
        obj.bot=self.bot
        with patch.object(groups,"connect_group_db",side_effect=AssertionError("legacy group database")):
            await groups.Groups.stages.callback(obj,self.ctx)
        self.assertIn("Side / Groups",self.ctx.send.call_args.args[0])
        self.assertTrue(await bridge.reject_legacy(self.ctx,self.bot,"Use +auto Setup."))
        self.ctx.guild.id=2
        self.assertFalse(await bridge.reject_legacy(self.ctx,self.bot,"Use +auto Setup."))

    async def test_only_current_published_schedule_opens_match(self):
        state=bridge.active(self.bot,1)
        stage=self.plan["stages"][0]
        fixture=stage["fixtures"][0]
        self.cog.flow.release(1,self.sid,[(fixture["id"],99)])
        number=flow.match_no(self.plan,fixture["id"])
        msg=SimpleNamespace(id=444,guild=self.ctx.guild,channel=self.ctx.channel,content="schedule")
        with patch.object(admin,"staff",new=AsyncMock(return_value=True)), \
             patch("cogs.matches.matchday.parse_fixtures",return_value=(1,[{"match_no":str(number)}])):
            await bridge.open_from_post(self.ctx,state,msg,str(number))
            self.assertEqual(self.cog.flow.rows(1,self.sid),[])
            self.cog.flow.save_post(1,self.sid,"schedule:1:1:1:0",99,444)
            await bridge.open_from_post(self.ctx,state,msg,str(number))
        jobs=self.cog.flow.rows(1,self.sid)
        self.assertEqual([(j["feature"],j["state"]) for j in jobs],[("open","pending")])

    async def test_manual_result_picker_uses_current_fixtures(self):
        with patch.object(admin,"staff",new=AsyncMock(return_value=True)):
            await bridge.show_results(self.ctx,bridge.active(self.bot,1))
        view=self.ctx.send.call_args.kwargs["view"]
        self.assertIsInstance(view,admin.MatchPicker)
        self.assertEqual(len(view.matches),12)

    async def test_wizard_links_existing_and_creates_new_competition(self):
        from test_tournament_planner_ui import FakeSession
        # Use a different server, to verify that no guild's existing season is replaced.
        answers=["Test Cup","all","Winter Cup","Groups",1,1,1,1,2,"1","none",2]
        with patch.object(admin,"approved_teams",return_value=["A","B","C","D"]):
            await self.cog.setup_flow(FakeSession(answers,guild=2))
        key=comps.resolve(self.db,2,"Winter Cup")
        self.assertIsNotNone(key)
        self.assertEqual(self.store.current(2)[2]["stats_competitions"], {"winter cup": key})
        self.assertIsNone(comps.resolve(self.db,1,"Winter Cup"))
        self.assertEqual(self.store.current(1)[0],self.sid)


    async def test_stats_competition_collision_rejected(self):
        other=comps.create(self.db,1,"Side")
        self.cog.flow.put(1,"competition:side",comps.MAIN)
        with self.assertRaisesRegex(p.PlanError,"share a stats competition"):
            self.cog.publisher.stats_competition(self.ctx.guild,self.plan["stages"][0])
        self.cog.flow.put(1,"competition:side",other)
        self.assertEqual(self.cog.publisher.stats_competition(self.ctx.guild,self.plan["stages"][0]),comps.MAIN)

    async def test_historical_mapping_cannot_use_newer_season_link(self):
        old_key = comps.create(self.db, 1, "Old tournament stats")
        new_key = comps.create(self.db, 1, "New tournament stats")
        self.cog.flow.put(1, "competition:main", old_key)
        self.cog.flow.put(1, "competition:side", new_key)
        links = self.cog._stats_links(1, self.plan)
        replacement = make()
        replacement["stats_competitions"] = {"main": new_key, "side": None}
        self.store.create(1, replacement, expected=(self.sid, self.rev), previous_links=links)
        self.cog.flow.put(1, "competition:main", new_key)
        self.assertEqual(self.cog.stats_key_for(1, "Main"), new_key)
        self.assertIsNone(self.cog.stats_key_for(1, "Side"))
        entries = bridge.team_history(self.bot, 1, "A")
        old_main = [entry for entry in entries if entry["competition_label"] == "Main"][-1]
        self.assertEqual(old_main["competition_key"], old_key)
        unmapped = make()
        p.refresh(unmapped)
        self.assertIsNone(self.cog.stats_key_for(1, "Main", plan=unmapped, historical=True))
        self.db.executescript("""CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id,competition);""")
        unmapped["stages"][0]["fixtures"][0]["stats"] = {"source": 7}
        self.db.execute("INSERT INTO stats_imports VALUES (7,2,?)", (new_key,))
        self.assertIsNone(self.cog.stats_key_for(1, "Main", plan=unmapped, historical=True))
        self.db.execute("UPDATE stats_imports SET guild_id=1, competition=? WHERE source_message_id=7", (old_key,))
        self.assertEqual(self.cog.stats_key_for(1, "Main", plan=unmapped, historical=True), old_key)

    async def test_manual_stats_link_released_fixture_once(self):
        from cogs.tournaments import comp_settings
        from cogs.statistics.stats import Stats
        fixture=self.plan["stages"][0]["fixtures"][0]
        self.cog.flow.release(1,self.sid,[(fixture["id"],99)])
        rosters={i:{"name":name,"members":[100+i]} for i,name in enumerate(self.plan["teams"])}
        users={r["name"]:r["members"][0] for r in rosters.values()}
        rows=[(users[fixture["a"]],50,20,40,20,1,0),(users[fixture["b"]],40,20,50,20,1,0)]
        source=SimpleNamespace(id=222,guild=self.ctx.guild,channel=self.ctx.channel,
                               author=SimpleNamespace(id=publish.TRUSTED_STATS_AUTHOR),
                               content=publish.RAW_MARKER + "\n```python\n" +
                               "\n".join(",".join(map(str, row)) for row in rows) + "\n```",
                               created_at=datetime.now(timezone.utc)+timedelta(seconds=1))
        self.db.executescript("""
            CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id,imported_by,imported_at,competition);
            CREATE TABLE player_match_stats(source_message_id,user_id,runs,balls_faced,runs_conceded,balls_bowled,wickets,not_out);
        """)
        stats = Stats(self.bot)
        stats.command_allowed = AsyncMock(return_value=True)
        stats.replied_message = AsyncMock(return_value=source)
        stats._match_team_snapshot = lambda *_: {uid: name for name, uid in users.items()}
        stats.send_raw_stats_report = AsyncMock()
        self.ctx.guild.get_member = lambda _: None
        with patch.object(publish,"team_locations",return_value=({}, {publish.norm(fixture["a"]):99})), \
             patch("cogs.statistics.lb._team_rosters",return_value=rosters), \
             patch("cogs.statistics.stats.CompetitionImportView", side_effect=AssertionError("fixture sets the scope")):
            target=await bridge.stats_target(self.bot,self.ctx.guild,source,rows)
            self.assertEqual(target[2]["id"],fixture["id"])
            self.assertEqual(target[3],comps.MAIN)
            with self.assertRaisesRegex(p.PlanError, "Run `\\+compsettings`, select this competition"):
                bridge.reserve_manual_stats(self.ctx.guild, source, target)
            comp_settings.confirm(self.db, 1, comps.MAIN, ranking="tiebreak", fielding_enabled=False)
            await Stats.add_stats.callback(stats, self.ctx)
            self.assertIn("Imported **Main Tournament**", self.ctx.send.call_args.args[0])
            self.assertTrue(any("Recorded" in call.args[0] for call in self.ctx.send.call_args_list))
            self.assertEqual(self.cog.flow.raw_binding(1, self.sid, fixture["id"]), (source.id, self.ctx.channel.id))
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM stats_imports").fetchone()[0], 1)
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM player_match_stats").fetchone()[0], 2)
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM player_match_fielding").fetchone()[0], 0)
            rev=self.store.current(1)[1]
            await Stats.add_stats.callback(stats, self.ctx)
            self.assertIn("Already recorded", self.ctx.reply.call_args.args[0])
            self.assertEqual(self.store.current(1)[1],rev)
            stats.send_raw_stats_report.assert_awaited_once()
            wrong=SimpleNamespace(**vars(source))
            wrong.id=223
            with self.assertRaises(p.PlanError):
                await bridge.stats_target(self.bot,self.ctx.guild,wrong,rows)
            wrong=SimpleNamespace(**vars(source))
            wrong.created_at-=timedelta(days=1)
            with self.assertRaises(p.PlanError):
                await bridge.stats_target(self.bot,self.ctx.guild,wrong,rows)
