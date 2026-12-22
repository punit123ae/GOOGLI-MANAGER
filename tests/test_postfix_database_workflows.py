import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from contextlib import closing, chdir
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from cogs.tournaments import competitions, groups
from cogs.teams import reserves, reservenumbering
from cogs.matches import matchnumbers
from cogs.storage.reserve_storage import open_reserve_db, reserve_db_path, legacy_reserve_path, import_legacy

points = importlib.import_module("cogs.standings.points_table")

class Workflows(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.group_db=self.root/"groups_schedule.db"
        self.points_db=self.root/"points_table.db"
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.bot = NS(db=db, get_cog=lambda name: None)
    async def test_old_reserve_schema_and_live_command_isolation(self):
        with closing(sqlite3.connect(legacy_reserve_path(self.root))) as db, db:
            db.execute("CREATE TABLE reservations(id INTEGER PRIMARY KEY,reserving_team,opposing_team,created_by_id,created_at)")
            db.execute("INSERT INTO reservations VALUES(9,'A','B',5,'2026-01-01')")
        original=legacy_reserve_path(self.root).read_bytes()
        self.assertEqual(import_legacy({"10":[9]},self.root,confirmed_stopped=True)["copied"],1)
        self.assertEqual(legacy_reserve_path(self.root).read_bytes(),original)
        team_path=self.root/"team_registration.db"
        with closing(sqlite3.connect(team_path)) as db,db:
            db.execute("CREATE TABLE registered_teams(guild_id,name,name_key,status)")
            db.executemany("INSERT INTO registered_teams VALUES(?,?,?,'approved')",[(g,n,n.lower()) for g in (10,20) for n in ("A","B")])
        for g in (10,20):
            with open_reserve_db(g,self.root) as db:
                db.execute("UPDATE reserve_settings SET total_limit=4")
        cog=NS(owner_only=AsyncMock(return_value=True),ask_team=AsyncMock(side_effect=["A","B","A","B"]))
        with patch.object(reserves,"_connect",side_effect=lambda gid:open_reserve_db(gid,self.root)),patch.object(reserves,"_stage_exists",return_value=True),patch.object(reserves,"TEAM_DB_PATH",team_path):
            for g in (10,20):
                await reserves.Reserves.reservematch.callback(cog,NS(guild=NS(id=g),author=NS(id=5),send=AsyncMock()),stage_name="Stage 1")
            self.assertEqual(reserves._team_counts(10,"A","Stage 1"),(2,2))
            self.assertEqual(reserves._team_counts(20,"A","Stage 1"),(1,1))
            self.assertEqual(len(reserves._schedule_days(10,4,"Stage 1")),2)
            self.assertEqual(len(reserves._schedule_days(20,4,"Stage 1")),1)
            with patch.object(matchnumbers,"reserve_db_path",side_effect=lambda gid:reserve_db_path(gid,self.root)),patch.object(reservenumbering,"reserve_db_path",side_effect=lambda gid:reserve_db_path(gid,self.root)):
                self.assertEqual(matchnumbers._reserve_ids_by_stage(10),{"stage 1":[9,10]})
                self.assertEqual([r["id"] for r in reservenumbering.load_reservations(20)[0]],[1])
    async def test_season_scope_correction_and_rename_command(self):
        with chdir(self.root),patch.object(groups,"GROUP_DB",str(self.group_db)),patch.object(points,"GROUP_DB",str(self.group_db)),patch.object(points,"POINTS_DB",self.points_db),patch.object(groups,"owner_only",new=AsyncMock(return_value=True)),patch.object(groups,"reserve_db_path",side_effect=lambda gid:reserve_db_path(gid,self.root)):
            status=NS(edit=AsyncMock())
            ctx=NS(guild=NS(id=10),send=AsyncMock(return_value=status))
            commands = NS(bot=self.bot)
            await groups.Groups.createnewstage.callback(commands, ctx, stage_name="Season 1 | Group Stage")
            second_key = competitions.create(self.bot.db, 10, "Season 2 competition")
            with self.bot.db:
                self.bot.db.execute("INSERT INTO competition_defaults VALUES (10, ?)", (second_key,))
            await groups.Groups.createnewstage.callback(commands, ctx, stage_name="Season 2 | Group Stage")
            with closing(groups.connect_group_db()) as db,db:
                for season in (1,2):
                    prefix=f"season {season} / group stage"
                    db.execute("INSERT INTO group_styles VALUES(?,?,?,?)",(10,prefix+"::a","A",0))
                    db.executemany("INSERT INTO team_groups VALUES(?,?,?,?,?,?)",[(10,prefix+"::"+team,team,prefix+"::a",5,"2026-01-01") for team in ("alpha","beta")])
            cog=points.PointsTable(self.bot)
            for season in (1,2):
                prefix=f"season {season} / group stage"
                points.set_active_stage(10,prefix)
                a=cog._find_team(10,"alpha")
                b=cog._find_team(10,"beta")
                self.assertEqual(cog._record_match(10,5,"1",a,b,False),"new")
                self.assertEqual(cog._record_match(10,5,"1",a,b,False),"duplicate")
            self.assertEqual(cog._record_match(10,5,"1",b,a,True),"corrected")
            with open_reserve_db(10,self.root) as db:
                db.execute("INSERT INTO reservations(reserving_team,opposing_team,stage_name,created_by_id) VALUES('alpha','beta','Season 2 / Group Stage',5)")
            await groups.Groups.renamestage.callback(commands,ctx,names="Season 2 / Group Stage | Season 2 / Final Group")
            self.assertIn("Renamed",status.edit.call_args.kwargs["content"])
            with closing(points.connect_points_db()) as db:
                self.assertEqual([tuple(r) for r in db.execute("SELECT stage_scope,winner_team_key FROM imported_match_results ORDER BY stage_scope")],[("season 1 / group stage","season 1 / group stage::alpha"),("season 2 / final group","season 2 / final group::beta")])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM team_match_history").fetchone()[0],4)
            with open_reserve_db(10,self.root) as db:
                self.assertEqual(db.execute("SELECT stage_name FROM reservations").fetchone()[0],"Season 2 / Final Group")
            self.assertEqual(points.get_active_stage(10)[0],"season 2 / final group")
            self.assertEqual(cog._stage_competition(10, "season 1 / group stage"), competitions.MAIN)
            self.assertEqual(cog._stage_competition(10, "season 2 / final group"), second_key)
    async def test_stage_prefix_is_literal(self):
        with patch.object(groups,"GROUP_DB",str(self.group_db)),patch.object(groups,"owner_only",new=AsyncMock(return_value=True)),patch.object(matchnumbers,"reserve_db_path",side_effect=lambda gid:reserve_db_path(gid,self.root)):
            ctx=NS(guild=NS(id=10),send=AsyncMock())
            for name in ("Stage_1","StageX1"):
                await groups.Groups.createnewstage.callback(NS(bot=self.bot),ctx,stage_name=name)
            with closing(groups.connect_group_db()) as db,db:
                for key in ("stage_1","stagex1"):
                    db.execute("INSERT INTO generated_fixtures(guild_id,group_key,round_no,day_no,team_one,team_two,generated_at) VALUES(10,?,1,1,'A','B','2026-01-01')",(key+"::a",))
            with closing(groups.connect_group_db()) as db:
                blocks={block[0]:block[3] for block in matchnumbers.stage_blocks(db,10)}
                self.assertEqual(blocks["stage_1"],1)
                self.assertEqual(blocks["stagex1"],1)
                self.assertEqual(blocks.get("stage 1",0),0)
