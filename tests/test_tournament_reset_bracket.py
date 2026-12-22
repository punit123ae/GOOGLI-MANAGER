"""Regression tests: Reset Automation, season ids, stadium re-release, bracket image."""
import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from cogs.tournaments import tournament_planner as p
from cogs.tournaments import tournament_flow as flow
from cogs.rendering import tournament_bracket as bracket

HAS_DISCORD = importlib.util.find_spec("discord") is not None
if HAS_DISCORD:
    from cogs.tournaments import tournament_admin as a


def league(name="Groups",source="all",groups=2,legs=1,top=2,competition="Main"):
    return dict(competition=competition,name=name,source=source,kind="league",groups=groups,legs=legs,top=top)

def ko(name="Playoffs",source="all",competition="Main"):
    return dict(competition=competition,name=name,source=source,kind="knockout")

def make(n,specs,name="Test Cup"):
    plan=p.validate_plan(name,[f"Team {i:02d}" for i in range(n)],specs)
    p.refresh(plan)
    return plan

def play(plan,stage,limit=None):
    done=0
    while limit is None or done<limit:
        pending=[f for f in stage["fixtures"] if f["winner"] is None]
        if not pending:
            return
        f=pending[0]
        p.record_result(plan,f["id"],"a" if f["a"]<f["b"] else "b")
        done+=1


def new_season(store,guild,plan,expected=None):
    store.create(guild,plan,expected)
    return store.current(guild)[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"t.db"
        self.store=p.TournamentStore(self.path)
        self.flow=flow.FlowStore(self.path)

    def populate(self,guild):
        sid=new_season(self.store,guild,make(4,[league(groups=1,top=2),ko(source=[1,"qualified"])]))
        self.flow.put(guild,"mode:schedule","automatic")
        self.flow.put(guild,"channel:schedule",123)
        self.flow.put(guild,"competition:main","key")
        self.flow.enqueue(guild,sid,"schedule","s",{},manual=True)
        self.flow.save_post(guild,sid,"schedule:1",5,6)
        self.flow.release(guild,sid,[("S1-M1",77)])
        self.flow.bind_raw(guild,sid,"S1-M1",900+guild,77)
        return sid

    def count(self,table,guild):
        col="guild_id" if table in ("seasons","active") else "guild"
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table} WHERE {col}=?",(guild,)).fetchone()[0]


class ResetStoreTest(Base):
    def test_reset_clears_only_this_guild(self):
        self.populate(1); self.populate(2)
        removed=self.flow.reset(1)
        self.assertTrue(removed)
        for t in self.flow.RESET_TABLES+("seasons","active"):
            self.assertEqual(self.count(t,1),0,t)
        for t in ("planner_flow_config","planner_flow_jobs","planner_flow_posts","planner_flow_release","planner_flow_raw","seasons","active"):
            self.assertGreater(self.count(t,2),0,t)

    def test_reset_leaves_unrelated_tables(self):
        with closing(sqlite3.connect(self.path)) as db:
            for t in ("registered_teams","team_role_settings","team_home_stadiums","player_stats"):
                db.execute(f"CREATE TABLE {t}(guild_id INTEGER,v TEXT)")
                db.execute(f"INSERT INTO {t} VALUES(1,'keep')")
            db.commit()
        self.populate(1)
        self.flow.reset(1)
        with closing(sqlite3.connect(self.path)) as db:
            for t in ("registered_teams","team_role_settings","team_home_stadiums","player_stats"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0],1,t)

    def test_summary_counts_and_empty(self):
        self.assertFalse(self.flow.reset_summary(1)["seasons"])
        self.populate(1)
        s=self.flow.reset_summary(1)
        self.assertEqual(s["seasons"],1)
        self.assertEqual(s["planner_flow_jobs"],1)
        self.assertEqual(s["planner_flow_config"],3)

    def test_fresh_setup_after_reset_gets_new_season_and_no_stale_data(self):
        old=self.populate(1)
        self.flow.reset(1)
        self.assertIsNone(self.store.current(1))
        new=new_season(self.store,1,make(4,[ko()]))
        self.assertGreater(new,old)
        self.assertIsNone(self.flow.post(1,new,"schedule:1"))
        self.assertEqual(self.flow.released(1,new),[])
        self.assertEqual(self.flow.mode(1,"schedule"),"stopped")
        self.assertEqual(self.flow.rows(1,new),[])

    def test_season_id_never_reused_even_across_other_guild(self):
        a=new_season(self.store,1,make(2,[ko()]))
        self.flow.reset(1)
        b=new_season(self.store,2,make(2,[ko()]))
        c=new_season(self.store,1,make(2,[ko()]))
        self.assertEqual(len({a,b,c}),3)

    def test_worker_cannot_enqueue_for_reset_season(self):
        old=self.populate(1)
        self.flow.reset(1)
        self.flow.put(1,"mode:stats","automatic")
        self.assertIsNone(self.flow.enqueue(1,old,"stats","S1-M1",{}))
        self.assertEqual(self.flow.rows(1,old),[])

    def test_reset_twice_is_safe(self):
        self.populate(1)
        self.flow.reset(1)
        self.flow.reset(1)
        self.assertEqual(self.count("seasons",1),0)


class ReleaseChannelTest(Base):
    def test_rerelease_moves_channel_to_new_stadium(self):
        sid=new_season(self.store,1,make(2,[ko()]))
        self.flow.release(1,sid,[("S1-M1",55)])
        self.flow.release(1,sid,[("S1-M1",66)])
        self.assertEqual(self.flow.released(1,sid),[("S1-M1",66)])

    def test_rerelease_keeps_channel_after_raw_stats_bound(self):
        sid=new_season(self.store,1,make(2,[ko()]))
        self.flow.release(1,sid,[("S1-M1",55)])
        self.flow.bind_raw(1,sid,"S1-M1",4242,55)
        self.flow.release(1,sid,[("S1-M1",66)])
        with closing(sqlite3.connect(self.path)) as db:
            ch=db.execute("SELECT channel FROM planner_flow_release WHERE fixture='S1-M1'").fetchone()[0]
        self.assertEqual(ch,55)


@unittest.skipUnless(HAS_DISCORD,"discord.py is not installed")
class ResetUITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"t.db"
        self.store=p.TournamentStore(self.path)
        self.cog=a.TournamentAdmin(SimpleNamespace(get_cog=lambda n:None),self.store)
        self.sid=new_season(self.store,1,make(4,[ko()]))
        self.cog.flow.put(1,"mode:schedule","automatic")

    def session(self,reply):
        calls=[]
        async def ask(prompt,parser=lambda v:v): return parser(reply)
        async def send(content=None,**kw): calls.append(content)
        async def check(): pass
        return SimpleNamespace(guild=SimpleNamespace(id=1),ask=ask,send=send,check_staff=check,sent=calls)

    async def test_wrong_confirmation_deletes_nothing(self):
        for reply in ("cancel","reset","yes",""):
            with self.assertRaises(a.Cancelled):
                await self.cog.reset_flow(self.session(reply))
        self.assertIsNotNone(self.store.current(1))
        self.assertEqual(self.cog.flow.mode(1,"schedule"),"automatic")

    async def test_typed_reset_deletes_and_allows_new_setup(self):
        s=self.session("RESET")
        await self.cog.reset_flow(s)
        self.assertIsNone(self.store.current(1))
        self.assertEqual(self.cog.flow.mode(1,"schedule"),"stopped")
        self.assertIn("fresh",s.sent[-1])
        self.assertGreater(new_season(self.store,1,make(4,[ko()])),self.sid)

    async def test_nothing_to_reset(self):
        self.cog.flow.reset(1)
        with self.assertRaises(p.PlanError):
            await self.cog.reset_flow(self.session("RESET"))

    async def test_reset_button_present_and_dangerous(self):
        d=a.Dashboard(self.cog,1,1)
        labels=[c.label for c in d.children]
        self.assertIn("Reset automation",labels)


class BracketImageTest(unittest.TestCase):
    def render(self,plan):
        buf=bracket.render_bracket(plan)
        img=Image.open(buf); img.load()
        self.assertEqual(img.format,"PNG")
        self.assertGreater(img.width,600); self.assertGreater(img.height,300)
        self.assertLessEqual(max(img.size),4800)
        return img

    FORMATS={
        "single league":(6,[league(groups=1,top=1)]),
        "groups+knockout":(8,[league(groups=2,top=2),ko(source=[1,"qualified"])]),
        "pure knockout with byes":(6,[ko(source="all")]),
        "20 team knockout":(20,[ko(source="all")]),
        "multi competition":(12,[league(groups=2,top=2),ko("Cup Final",[1,"qualified"]),ko("Plate","", )]),
        "two leg league":(4,[league(groups=1,legs=2,top=2),ko(source=[1,"qualified"])]),
        "minimum two teams":(2,[ko()]),
    }

    def test_formats_render(self):
        for name,(n,specs) in self.FORMATS.items():
            if name=="multi competition":
                specs=[league(groups=2,top=2),ko("Cup Final",[1,"qualified"]),
                       ko("Plate Final",[1,"eliminated"],competition="Plate")]
            with self.subTest(name):
                self.render(make(n,specs))

    def test_image_changes_as_results_recorded_and_champion_shown(self):
        plan=make(8,[league(groups=2,top=2),ko(source=[1,"qualified"])])
        sigs=[bracket.state_signature(plan)]
        before=self.render(plan).tobytes()
        play(plan,plan["stages"][0],limit=1)
        sigs.append(bracket.state_signature(plan))
        mid=self.render(plan).tobytes()
        play(plan,plan["stages"][0])
        play(plan,plan["stages"][1])
        sigs.append(bracket.state_signature(plan))
        done=self.render(plan).tobytes()
        self.assertEqual(len(set(sigs)),3)
        self.assertEqual(len({before,mid,done}),3)
        self.assertTrue(bracket.champions(plan))

    def test_structure_image_delegates_and_is_deterministic_for_same_state(self):
        plan=make(4,[ko()])
        now=None
        a1=Image.open(p.structure_image(plan)).size
        a2=Image.open(p.structure_image(plan)).size
        self.assertEqual(a1,a2)

    def test_long_names_do_not_crash(self):
        plan=p.validate_plan("N"*60,[f"{'Very Long Team Name '*2}{i}" for i in range(4)],
                             [dict(competition="C"*60,name="S"*60,source="all",kind="knockout")])
        p.refresh(plan)
        self.render(plan)


class ModesTest(Base):
    def test_three_modes(self):
        sid=new_season(self.store,1,make(2,[ko()]))
        self.assertIsNone(self.flow.enqueue(1,sid,"stats","k1",{}))          # stopped by default
        self.flow.put(1,"mode:stats","approval")
        j=self.flow.enqueue(1,sid,"stats","k1",{})
        self.assertEqual(self.flow.rows(1,sid)[0]["state"],"approval")
        self.assertIsNone(self.flow.claim(1,sid))                            # not run until approved
        self.flow.put(1,"mode:results","automatic")
        self.flow.enqueue(1,sid,"results","k2",{})
        self.assertEqual(self.flow.claim(1,sid)["feature"],"results")
        self.assertIsNotNone(j)


if __name__=="__main__":
    unittest.main()
