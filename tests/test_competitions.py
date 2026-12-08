import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from cogs import competitions as c, brand
from cogs.lb import LeaderboardCog, new_fantasy_ranking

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
        with self.assertRaises(ValueError):c.create(self.db,20,"Another")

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
