"""Regression checks for the real setranking -> points paths and registered logos."""
import importlib
import io
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image
from cogs.tournaments import competitions as comps, comp_settings, tournament_admin as admin
from cogs.standings import ranking, setranking
from cogs.tournaments import tournament_planner as planner, tournament_flow as flow, tournament_publish as publish
from cogs.rendering import points_table_designs as designs
from tests.test_ranking_rpwr import league_plan, play_all
from tests.test_nrr_designs import nrr_stats, TUP


class RankingCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.store = planner.TournamentStore(Path(self.tmp.name) / "planner.db")
        self.cogs = {}
        self.bot = NS(db=self.db, get_cog=self.cogs.get)
        self.admin = admin.TournamentAdmin(self.bot, self.store)
        self.mod = importlib.import_module("cogs.standings.points_table")
        self.points = self.mod.PointsTable.__new__(self.mod.PointsTable)
        self.points.bot = self.bot
        self.points._sync_points_images = AsyncMock()
        self.cogs.update(TournamentAdmin=self.admin, PointsTable=self.points)
        self.ctx = NS(guild=NS(id=1, name="Test"), author=NS(id=7,guild_permissions=NS(manage_guild=True)), channel=NS(id=2),
                      reply=AsyncMock(), send=AsyncMock())
        self.cmd = setranking.SetRanking(self.bot)

    async def open_view(self):
        await self.cmd.set_ranking.callback(self.cmd, self.ctx)
        return self.ctx.reply.call_args.kwargs["view"]

    async def choose(self, view, method):
        inter = NS(guild=self.ctx.guild, user=self.ctx.author,
                   response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))
        await view.choose_method(inter, method)
        if not view.unlinked and not view.settings().configured:
            await view.choose_fielding(inter, True)
        await view.save.callback(inter)
        self.assertIn("Settings saved", view.notice)
        if not view.unlinked:
            self.assertEqual(comp_settings.require(self.db, 1, view.selected).ranking, method)

    async def points_header(self):
        self.ctx.send.reset_mock()
        await self.points.points.callback(self.points, self.ctx)
        args = self.ctx.send.call_args.kwargs
        with Image.open(args["file"].fp) as image:
            return image.crop((1130, 280, 1340, 325)).tobytes(), args["content"]

    async def test_mapped_stage_is_selected_not_the_server_default(self):
        other = comps.create(self.db, 1, "Winter Cup")
        plan = league_plan("tiebreak")
        plan["stages"][0]["competition"] = "Winter"
        self.store.create(1, plan)
        self.admin.flow.put(1, "competition:winter", other)
        self.store.create(2, league_plan("tiebreak"))
        view = await self.open_view()
        self.assertEqual(view.selected, other)
        headers = set()
        for method in ("nrr", "rpwr", "tiebreak"):
            await self.choose(view, method)
            header, caption = await self.points_header()
            headers.add(header)
            self.assertIn(ranking.METHODS[method][0], caption)
            self.assertEqual(ranking.get_method(self.db, 1, other), method)
            self.assertEqual(ranking.get_method(self.db, 1, comps.MAIN), "tiebreak")
            self.assertEqual(planner.stage_method(self.store.current(2)[2]["stages"][0]), "tiebreak")
        self.assertEqual(len(headers), 3)

    async def test_old_unlinked_tournament_still_changes_its_points_table(self):
        plan = league_plan("tiebreak")
        plan["stages"][0]["competition"] = "Older cup not in stats catalog"
        self.store.create(1, plan)
        view = await self.open_view()
        self.assertIsNotNone(view.unlinked)
        await self.choose(view, "nrr")
        _, caption = await self.points_header()
        self.assertIn("NRR", caption)
        self.assertEqual(ranking.get_method(self.db, 1, comps.MAIN), "tiebreak")

    async def test_completed_tables_switch_design_without_requalifying(self):
        plan = league_plan("rpwr")
        play_all(plan)
        nrr_stats(plan, TUP)
        self.assertEqual(plan["stages"][0]["qualified"], ["T3", "T1"])
        self.store.create(1, plan)
        before = self.store.current(1)[2]["stages"][0]
        view = await self.open_view()
        headers = set()
        for method, leader in (("nrr", "T1"), ("tiebreak", "T3"), ("rpwr", "T3")):
            await self.choose(view, method)
            header, caption = await self.points_header()
            headers.add(header)
            if method != "rpwr":
                self.assertIn("qualification unchanged", caption)
            stage = self.store.current(1)[2]["stages"][0]
            self.assertEqual(stage["qualified"], before["qualified"])
            self.assertEqual(stage["ranking"], before["ranking"])
            self.assertEqual(stage["fixtures"], before["fixtures"])
            rows = flow.table_pages(stage, 10)[0][3]
            self.assertEqual(rows[0]["team_name"], leader)
            if method != "tiebreak":
                self.assertIsNotNone(rows[0][method])
        self.assertEqual(len(headers), 3)


class LogoTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_rectangular_saved_logo_is_loaded_and_rendered(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "team_registration.db"
        # 3.78 MB of deterministic pixels: exceeds the previous hard 2 MB filter.
        img = Image.frombytes("RGB", (1400, 900), random.Random(1).randbytes(1400*900*3))
        out = io.BytesIO()
        img.save(out, "PNG")
        data = out.getvalue()
        self.assertGreater(len(data), 2_000_000)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE registered_teams(id INTEGER PRIMARY KEY,guild_id,name,status,logo_data)")
            db.executemany("INSERT INTO registered_teams VALUES(?,?,?,?,?)",
                           [(1,1,"Wide  Logo","approved",data),(2,2,"Other","approved",data),
                            (3,1,"Pending","pending",data),(4,1,"Invalid","approved",b"not an image")])
        with patch("cogs.statistics.lb._team_db_path", return_value=path):
            logos = publish.team_logos(1)
            self.assertEqual(set(logos), {"wide logo"})
            thumb = Image.open(io.BytesIO(logos["wide logo"]))
            self.assertGreater(thumb.width, thumb.height)
            self.assertLessEqual(max(thumb.size), 68)
            self.assertLess(len(logos["wide logo"]), 100_000)
            rows = [dict(team_name="Wide Logo", matches_won=0, matches_lost=0, points=0,
                         logo=logos["wide logo"])]
            for design in designs.DESIGNS.values():
                x, y = design.logo_x, design.row_centres[0]
                result = Image.open(designs.render(design, "A", rows))
                base = Image.open(design.background)
                self.assertNotEqual(result.crop((x-17,y-17,x+17,y+17)).tobytes(),
                                    base.crop((x-17,y-17,x+17,y+17)).tobytes())

    async def test_wide_tall_and_transparent_logos_are_not_stretched_or_clipped(self):
        for w,h in ((400,100),(100,400)):
            buf=io.BytesIO()
            Image.new("RGBA",(w,h),(255,0,0,255)).save(buf,"PNG")
            image = designs._circle_logo(buf.getvalue(),34)
            x1,y1,x2,y2 = image.getchannel("A").getbbox()
            self.assertEqual((x2-x1,y2-y1),(34,8) if w>h else (8,34))
        buf=io.BytesIO()
        Image.new("RGBA",(100,100),(255,0,0,0)).save(buf,"PNG")
        self.assertIsNone(designs._circle_logo(buf.getvalue(),34).getchannel("A").getbbox())

    async def test_url_only_logo_recovers_from_existing_safe_team_loader(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE registered_teams(id,guild_id,name,status,logo_url,logo_data,approval_channel_id,approval_message_id)")
        db.executemany("INSERT INTO registered_teams VALUES(?,?,?,?,?,NULL,NULL,NULL)",
                       [(1,1,"Wide","approved","https://example.invalid/logo.png"),
                        (2,2,"Other","approved","https://example.invalid/other.png")])
        out=io.BytesIO()
        Image.new("RGB",(300,100),"cyan").save(out,"PNG")
        team_cog = NS(db=db,_team_logo_bytes=AsyncMock(return_value=out.getvalue()))
        bot = NS(get_cog=lambda n: team_cog if n=="TeamRegistration" else None)
        with patch.object(publish,"team_logos",return_value={}):
            logos = await publish.load_team_logos(bot,NS(id=1),["Wide","Other"])
        self.assertEqual(set(logos),{"wide"})
        team_cog._team_logo_bytes.assert_awaited_once()
        self.assertEqual(team_cog._team_logo_bytes.call_args.args[1]["id"],1)
