"""Sports-only planner regression tests (no Discord, network or legacy database)."""
import copy
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from PIL import Image

from cogs.tournaments import tournament_planner as p


def league(name="Group stage",source="all",groups=2,legs=1,top=2,**kw):
    return dict(competition="Main",name=name,source=source,kind="league",groups=groups,legs=legs,top=top,**kw)

def ko(name="Playoffs",source="all",competition="Main",**kw):
    return dict(competition=competition,name=name,source=source,kind="knockout",**kw)

def make(n,specs):
    plan=p.validate_plan("Test tournament",[f"Team {i:02d}" for i in range(n)],specs)
    p.refresh(plan)
    return plan

def win_all(plan,stage):
    while True:
        pending=[f for f in stage["fixtures"] if f["winner"] is None]
        if not pending:
            return
        for f in pending:
            p.record_result(plan,f["id"],"a" if f["a"]<f["b"] else "b")


class PlannerTest(unittest.TestCase):
    def test_round_robin_every_size_and_legs(self):
        for n in range(2,65):
            for legs in (1,2):
                for groups in {1,n//2,max(1,n//3)}:
                    with self.subTest(n=n,legs=legs,groups=groups):
                        plan=make(n,[league(groups=groups,legs=legs,top=1)])
                        stage=plan["stages"][0]
                        pairs=Counter(tuple(sorted((f["a"],f["b"]))) for f in stage["fixtures"])
                        self.assertEqual(len(stage["fixtures"]),p.fixture_count(stage))
                        self.assertTrue(all(v==legs for v in pairs.values()))
                        self.assertEqual(set(stage["entrants"]),{t for pool in stage["pools"] for t in pool})
                        for group,pool in enumerate(stage["pools"],1):
                            for team in pool:
                                games=[f for f in stage["fixtures"] if team in (f["a"],f["b"])]
                                self.assertEqual(len(games),(len(pool)-1)*legs)
                                self.assertEqual(len({f["round"] for f in games}),len(games))
                                self.assertTrue(all(f["group"]==group and f["a"]!=f["b"] for f in games))

    def test_knockout_every_size(self):
        for n in range(2,65):
            with self.subTest(n=n):
                plan=make(n,[ko()])
                stage=plan["stages"][0]
                win_all(plan,stage)
                self.assertEqual(len(stage["fixtures"]),n-1)
                self.assertEqual(stage["qualified"],["Team 00"])
                self.assertEqual(len(stage["eliminated"]),n-1)
                self.assertEqual(max(f["round"] for f in stage["fixtures"]),p.rounds_count(stage))
                self.assertEqual(len({f["id"] for f in stage["fixtures"]}),n-1)
                for rnd in range(1,p.rounds_count(stage)+1):
                    teams=[t for f in stage["fixtures"] if f["round"]==rnd for t in (f["a"],f["b"])]
                    self.assertEqual(len(set(teams)),len(teams))

    def test_multi_competition_routes(self):
        plan=make(12,[league(),ko(source=[1,"qualified"]),ko("Side playoffs",[1,"eliminated"],"Side")])
        root,main,side=plan["stages"]
        self.assertIsNone(main["entrants"])
        self.assertIsNone(side["entrants"])
        win_all(plan,root)
        self.assertEqual(len(main["entrants"]),4)
        self.assertEqual(len(side["entrants"]),8)
        self.assertFalse(set(main["entrants"]) & set(side["entrants"]))
        win_all(plan,main)
        win_all(plan,side)
        self.assertEqual(len(main["fixtures"]),3)
        self.assertEqual(len(side["fixtures"]),7)
        self.assertEqual(len(main["qualified"]),1)
        self.assertEqual(len(side["qualified"]),1)

    def test_independent_competition_subset(self):
        plan=p.validate_plan("Example",["One","Two","Three","Four"],
            [league(groups=1,top=2),ko(source={"teams":["Two","Four"]},competition="Separate")])
        p.refresh(plan)
        self.assertEqual(plan["stages"][1]["entrants"],["Two","Four"])
        self.assertEqual(len(plan["stages"][1]["fixtures"]),1)
        with self.assertRaises(p.PlanError):
            p.validate_plan("Example",["One","Two"],[ko(source={"teams":["One","Unknown"]})])

    def test_tie_requires_staff_before_advancing(self):
        plan=make(3,[league(groups=1,top=2),ko(source=[1,"qualified"])])
        root,child=plan["stages"]
        winners={"Team 00":"Team 01","Team 01":"Team 02","Team 02":"Team 00"}
        for f in list(root["fixtures"]):
            winner=f["a"] if winners[f["a"]]==f["b"] else f["b"]
            p.record_result(plan,f["id"],"a" if f["a"]==winner else "b")
        self.assertEqual(p.stage_state(root),"Waiting for tie-break confirmation")
        self.assertIsNone(child["entrants"])
        with self.assertRaises(p.PlanError):
            p.resolve_tie(plan,1,1,["Team 00","Team 00","Team 02"])
        p.resolve_tie(plan,1,1,["Team 02","Team 00","Team 01"])
        self.assertEqual(child["entrants"],["Team 02","Team 00"])

    def test_tie_order_cannot_override_points(self):
        plan=make(4,[league(groups=1,top=2)])
        stage=plan["stages"][0]
        win_all(plan,stage)
        self.assertEqual(stage["qualified"],["Team 00","Team 01"])
        with self.assertRaises(p.PlanError):
            p.resolve_tie(plan,1,1,list(reversed(stage["entrants"])))

    def test_dates_and_invalid_sources(self):
        plan=make(6,[league(groups=1,top=2,start="2027-01-01",interval=2),ko(source=[1,"qualified"],start="2027-01-10")])
        self.assertEqual({f["date"] for f in plan["stages"][0]["fixtures"]},
                         {"2027-01-01","2027-01-03","2027-01-05","2027-01-07","2027-01-09"})
        for specs in ([ko(source=[1,"qualified"])],[league(groups=4)],[league(groups=1,top=7)],[ko(start="2027-02-30")],
                      [league(groups=1,top=2,start="2027-01-01"),ko(source=[1,"qualified"],start="2027-01-02")]):
            with self.subTest(specs=specs),self.assertRaises(p.PlanError):
                make(6,specs)

    def test_duplicate_teams_stages_and_match_results(self):
        with self.assertRaises(p.PlanError):
            p.validate_plan("Example",["Alpha","ALPHA"],[ko()])
        with self.assertRaises(p.PlanError):
            make(4,[ko(),ko()])
        plan=make(4,[ko()])
        fixture=plan["stages"][0]["fixtures"][0]
        p.record_result(plan,fixture["id"],"a")
        with self.assertRaises(p.PlanError):
            p.record_result(plan,fixture["id"],"b")

    def test_correction_only_before_progression(self):
        plan=make(4,[ko()])
        first,second=plan["stages"][0]["fixtures"]
        p.record_result(plan,first["id"],"a")
        p.correct_result(plan,first["id"],"b")
        self.assertEqual(first["winner"],first["b"])
        p.record_result(plan,second["id"],"a")
        with self.assertRaises(p.PlanError):
            p.correct_result(plan,first["id"],"a")

    def test_correction_blocked_when_child_activated(self):
        plan=make(4,[league(groups=1,top=2),ko(source=[1,"qualified"])])
        stage=plan["stages"][0]
        win_all(plan,stage)
        self.assertIsNotNone(plan["stages"][1]["entrants"])
        with self.assertRaises(p.PlanError):
            p.correct_result(plan,stage["fixtures"][0]["id"],"b")

    def test_render_structure(self):
        plan=make(12,[league(),ko(source=[1,"qualified"]),ko("Side",[1,"eliminated"],"Side")])
        img=Image.open(p.structure_image(plan))
        self.assertEqual(img.format,"PNG")
        self.assertGreaterEqual(img.width,1200)
        self.assertGreater(img.height,300)
        img.verify()

    def test_store_server_isolation_revision_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"planner.db"
            store=p.TournamentStore(path)
            plan=make(4,[ko()])
            self.assertIsNone(store.current(11))
            store.create(11,copy.deepcopy(plan))
            store.create(22,copy.deepcopy(plan))
            first=store.current(11)
            other=store.current(22)
            sid,rev,body=first
            p.record_result(body,body["stages"][0]["fixtures"][0]["id"],"a")
            store.save(11,sid,rev,body)
            self.assertEqual(store.current(22),other)
            with self.assertRaises(p.PlanError):
                store.save(11,sid,rev,body)
            with self.assertRaises(p.PlanError):
                store.create(11,plan,expected=first[:2])
            store.create(11,copy.deepcopy(plan),expected=store.current(11)[:2])
            self.assertNotEqual(store.current(11)[0],sid)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM seasons").fetchone()[0],3)
            self.assertEqual(p.TournamentStore(path).current(11),store.current(11))

    def test_invalid_plan_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=p.TournamentStore(Path(tmp)/"planner.db")
            with self.assertRaises(p.PlanError):
                make(4,[league(groups=3)])
            self.assertIsNone(store.current(1))


if __name__=="__main__":
    unittest.main()
