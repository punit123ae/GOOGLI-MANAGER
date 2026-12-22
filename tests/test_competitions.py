import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch, AsyncMock, Mock
from cogs.tournaments import competitions as c
from cogs.shared import brand
from cogs.statistics.lb import LeaderboardCog

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id,competition,imported_at);
        INSERT INTO stats_imports VALUES(1,10,'MAIN TOURNAMENT',1),(2,10,'THE LAST GATE',2),(3,20,'MAIN TOURNAMENT',3);
        CREATE TABLE batter_catch_events(guild_id,competition,user_id,result);
        CREATE TABLE player_match_fielding(source_message_id,user_id,catches_taken,catches_dropped);
        INSERT INTO player_match_fielding VALUES(2,5,2,1);
        CREATE TABLE fielding_stats(guild_id,user_id,catches_caught,catches_dropped);
        INSERT INTO fielding_stats VALUES(10,5,40,0);""")
    def test_discovery_and_isolation(self):
        self.assertEqual(set(c.catalog(self.db,10)),{c.MAIN,c.GATE})
        self.assertEqual(set(c.catalog(self.db,20)),{c.MAIN})
        self.assertIsNone(c.resolve(self.db,20,"Last Gate"))
        self.assertEqual([x.value for x in c.options(self.db,20)],[c.MAIN])
    def test_create_rename_archive_restore(self):
        k=c.create(self.db,10,"Summer")
        self.assertNotEqual(k,c.create(self.db,20,"Summer"))
        with self.assertRaises(ValueError):c.create(self.db,10,"summer")
        self.db.execute("INSERT INTO stats_imports VALUES(4,10,?,4)",(k,));self.db.commit()
        c.rename(self.db,10,k,"Winter")
        self.assertEqual(c.resolve(self.db,10,"Winter"),k)
        c.archive(self.db,10,k)
        self.assertIsNone(c.resolve(self.db,10,"Winter"))
        self.assertEqual(self.db.execute("SELECT competition FROM stats_imports WHERE source_message_id=4").fetchone()[0],k)
        c.restore(self.db,10,k)
        self.assertEqual(c.resolve(self.db,10,"Winter"),k)
    def test_reserved_names(self):
        key=c.create(self.db,20,"Summer")
        for name in (" MAIN ","  Kashmir Titans S1  ","COMP:abc","__competition_next__"):
            with self.assertRaises(ValueError): c.create(self.db,20,name)
            with self.assertRaises(ValueError): c.rename(self.db,20,key,name)
        c.archive(self.db,20,key)
        with self.assertRaises(ValueError): c.create(self.db,20," summer ")
    def test_custom_fielding_isolation(self):
        k=c.create(self.db,10,"Cup")
        self.db.execute("INSERT INTO stats_imports VALUES(4,10,?,4)",(k,))
        self.db.execute("INSERT INTO player_match_fielding VALUES(4,5,3,0)")
        cog=LeaderboardCog(NS(db=self.db))
        self.assertEqual(cog._fielding_rows(10,c.MAIN),{5:(40,0)})
        self.assertEqual(cog._fielding_rows(10,c.GATE),{5:(2,1)})
        self.assertEqual(cog._fielding_rows(10,k),{5:(3,0)})
        self.assertEqual(cog._fielding_rows(20,k),{})
    def test_dropdown_limit(self):
        for i in range(24):c.create(self.db,20,f"Cup {i}")
        self.assertEqual(len(c.options(self.db,20)),25)
        extra=c.create(self.db,20,"Another")
        self.assertEqual(c.resolve(self.db,20,"Another"),extra)
        self.assertLessEqual(len(c.options(self.db,20,extra)),25)
        self.assertIn(extra,[x.value for x in c.options(self.db,20,extra)])
        for i in range(40): c.create(self.db,20,f"Extra {i}")
        seen=set()
        for page in range(3):
            options=c.options(self.db,20,page=page)
            self.assertLessEqual(len(options),25)
            seen.update(x.value for x in options if x.value not in (c.PAGE_PREV,c.PAGE_NEXT))
        self.assertEqual(seen,set(c.catalog(self.db,20)))

class BrandTests(unittest.IsolatedAsyncioTestCase):
    async def test_persistence_and_concurrent_worker_context(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(brand,"STORE",Path(tmp)/"brands.json"),patch.object(brand,"_names",{}):
            a,b=NS(id=1,name="First"),NS(id=2,name="Second")
            brand.set_brand(1,"Alpha League")
            brand.set_brand(2,"Beta League")
            brand._names.clear()
            brand._load()
            self.assertEqual(brand.display_brand(a),"Alpha League")
            async def draw(g):
                token=brand._guild.set((g.id,g.name))
                try:
                    await asyncio.sleep(0)
                    return await asyncio.to_thread(brand.apply,"GOOGLI MANAGER")
                finally:brand._guild.reset(token)
            self.assertEqual(await asyncio.gather(draw(a),draw(b)),["ALPHA LEAGUE","BETA LEAGUE"])
            brand.set_brand(1,None)
            self.assertEqual(brand.display_brand(a),"First")
            self.assertEqual(brand.display_brand(b),"Beta League")


class RealImportTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_import_callback_and_two_leaderboard_views(self):
        from cogs.tournaments import comp_settings
        from cogs.statistics.stats import Stats
        from cogs.statistics.lb import LeaderboardView
        from cogs.statistics.fielding import CatchTracker
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE stats_imports(source_message_id INTEGER PRIMARY KEY,guild_id,imported_by,imported_at,competition);
        CREATE TABLE player_match_stats(source_message_id,user_id,runs,balls_faced,runs_conceded,balls_bowled,wickets,not_out);
        CREATE TABLE player_match_fielding(source_message_id,user_id,opportunities,catches_taken,catches_dropped);
        CREATE TABLE fielding_stats(guild_id,user_id,catches_caught,catches_dropped,PRIMARY KEY(guild_id,user_id));
        CREATE TABLE fielding_synced_matches(source_message_id PRIMARY KEY,guild_id,synced_at);
        CREATE TABLE batter_catch_channel_competition(guild_id,channel_id,competition);
        INSERT INTO stats_imports VALUES(1,10,9,1,'MAIN TOURNAMENT'),(2,10,9,2,'THE LAST GATE'),(3,20,9,3,'MAIN TOURNAMENT');
        INSERT INTO player_match_stats VALUES(1,5,11,6,0,0,0,0),(2,5,22,6,0,0,0,0),(3,5,33,6,0,0,0,0);""")
        key=c.create(db,10,"Summer Cup")
        bot=NS(db=db)
        guild=NS(id=10,name="League A",get_member=lambda _:None)
        ctx=NS(guild=guild,author=NS(id=9,guild_permissions=NS(manage_guild=True)),reply=AsyncMock(),send=AsyncMock())
        stats=NS(bot=bot,db=db,command_allowed=AsyncMock(return_value=True),replied_message=AsyncMock(return_value=NS(id=4,guild=guild,content="synthetic")),
                 _match_team_snapshot=Mock(return_value={}),send_raw_stats_report=AsyncMock())
        with patch("cogs.statistics.stats.parse_raw_stats",return_value=[(5,44,6,0,0,0,0)]),patch("cogs.statistics.stats.CatchSyncView",return_value=NS(choice=False,wait=AsyncMock())),patch("cogs.statistics.stats.CompetitionImportView",return_value=NS(choice=key,wait=AsyncMock())):
            await Stats.add_stats.callback(stats,ctx)
            self.assertIsNone(db.execute("SELECT 1 FROM stats_imports WHERE source_message_id=4").fetchone())
            self.assertEqual(ctx.reply.call_args.args[0],comp_settings.ADMIN_MESSAGE)
            comp_settings.confirm(db,10,key,9,ranking="nrr",fielding_enabled=True)
            await Stats.add_stats.callback(stats,ctx)
        self.assertEqual(db.execute("SELECT competition FROM stats_imports WHERE source_message_id=4").fetchone()[0],key)
        self.assertEqual(Stats.get_player_rows(stats,10,5,key)[0]["runs"],44)
        lb=LeaderboardCog(bot)
        self.assertEqual(lb._rows(10,c.MAIN)[5][0]["runs"],11)
        self.assertEqual(lb._rows(10,c.GATE)[5][0]["runs"],22)
        self.assertEqual(lb._rows(10,key)[5][0]["runs"],44)
        self.assertEqual(lb._rows(20,key),{})
        view=LeaderboardView(lb,ctx,competition=key)
        other=LeaderboardView(lb,NS(guild=NS(id=20,name="League B"),author=NS(id=9)))
        self.assertEqual(view.rows_by_user[5][0]["runs"],44)
        self.assertEqual(other.rows_by_user,{})
        comp_settings.confirm(db,20,c.MAIN,9,ranking="tiebreak",fielding_enabled=False)
        other.sync_settings()
        self.assertEqual(other.rows_by_user[5][0]["runs"],33)
        for v in (view,other):v.stop()
        tracker=NS(bot=bot)
        db.execute("INSERT INTO batter_catch_channel_competition VALUES(10,9,?)",(key,))
        CatchTracker._increment(tracker,10,5,"taken",9)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM fielding_stats").fetchone()[0],0)
        self.assertTrue(CatchTracker._apply_match_sync(tracker,10,4,[(5,2,0)]))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM fielding_stats").fetchone()[0],0)

class RealImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_branded_lb_render_and_cache_identity(self):
        import io
        import importlib
        from PIL import Image
        from cogs.rendering import lb_card
        from cogs.statistics.h2h import render_png
        pt=importlib.import_module("cogs.standings.points_table")
        self.assertNotEqual(pt.cache_file(1,"a::b","Alpha"),pt.cache_file(1,"a::b","Beta"))
        self.assertNotEqual(pt.cache_file(1,"a::b","Alpha"),pt.cache_file(2,"a::b","Alpha"))
        self.assertNotEqual(pt.cache_file(1,"a::b","Alpha"),pt.cache_file(1,"a__b","Alpha"))
        with patch("cogs.rendering.premium_image.caption",wraps=lb_card.art.caption) as put:
            first,second=await asyncio.gather(
                render_png(lb_card.render_card,"Cup","Batting","Runs",[],1,1,0,server_name="Alpha League"),
                render_png(lb_card.render_card,"Cup","Batting","Runs",[],1,1,0,server_name="Beta League"),
            )
            self.assertNotEqual(first,second)
            self.assertEqual(Image.open(io.BytesIO(first)).size,(1920,1080))
            self.assertIn("ALPHA LEAGUE",[x.args[2] for x in put.call_args_list])
            self.assertIn("BETA LEAGUE",[x.args[2] for x in put.call_args_list])
        a=await asyncio.to_thread(pt.make_table_image,"A",[],"Alpha League")
        b=await asyncio.to_thread(pt.make_table_image,"A",[],"Beta League")
        self.assertNotEqual(a.getvalue(),b.getvalue())
        self.assertEqual(Image.open(a).size,(1376,768))


class StatsInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_overlapping_stats_switch_is_rejected(self):
        from cogs.statistics.stats import StatsCompetitionSelect
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        entered, release=asyncio.Event(),asyncio.Event()
        async def render(*args):
            entered.set()
            await release.wait()
            return True
        view=NS(requester_id=9, member_id=5, cog=NS(db=db,_render_player_stats=AsyncMock(side_effect=render)),
                ctx=NS(guild=NS(id=10)), is_finished=Mock(return_value=False),stop=Mock())
        menu=NS(view=view,values=[c.MAIN],navigate=AsyncMock(return_value=False))
        def interaction():
            return NS(user=NS(id=9),response=NS(defer=AsyncMock(),send_message=AsyncMock()))
        first,second=interaction(),interaction()
        task=asyncio.create_task(StatsCompetitionSelect.callback(menu,first))
        await asyncio.wait_for(entered.wait(),1)
        try:
            await StatsCompetitionSelect.callback(menu,second)
            second.response.send_message.assert_awaited_once()
        finally:
            release.set()
            await task
        view.cog._render_player_stats.assert_awaited_once()
        view.stop.assert_called_once()
        self.assertFalse(view.busy)
