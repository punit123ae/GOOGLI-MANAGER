import tempfile
from pathlib import Path
from datetime import date
import unittest

from cogs.tournaments import tournament_flow as f, tournament_planner as p


def plan(n=4,**kw):
    x=p.validate_plan("Cup",[f"Team {i}" for i in range(n)],[dict(competition="Main",name="League",source="all",kind="league",groups=1,legs=2,top=2,**kw)])
    p.refresh(x)
    return x


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=f.FlowStore(Path(self.tmp.name)/"planner.db")

    def test_stopped_default_no_job(self):
        self.assertEqual(self.store.mode(1,"stats"),"stopped")
        self.assertIsNone(self.store.enqueue(1,10,"stats","x",{}))
        self.assertEqual(self.store.rows(1,10),[])

    def test_automatic_and_approval(self):
        self.store.set_mode(1,"stats","approval")
        jid=self.store.enqueue(1,10,"stats","x",{"fixture":"S1-M1"})
        self.assertIsNone(self.store.claim(1,10))
        self.assertFalse(self.store.decide(2,10,jid,True))
        self.assertFalse(self.store.decide(1,11,jid,True))
        self.assertTrue(self.store.decide(1,10,jid,True))
        job=self.store.claim(1,10)
        self.assertEqual(job["id"],jid)
        self.store.finish(job,"done","ok")
        self.assertEqual(self.store.rows(1,10)[0]["state"],"done")
        self.assertTrue(self.store.done(1,10,"stats","x"))

    def test_modes_stop_pending_and_approval(self):
        self.store.set_mode(1,"schedule","automatic")
        self.store.enqueue(1,10,"schedule","x",{})
        self.store.set_mode(1,"schedule","approval")
        self.assertEqual(self.store.rows(1,10)[0]["state"],"approval")
        self.assertIsNone(self.store.claim(1,10))
        self.store.set_mode(1,"schedule","stopped")
        self.assertEqual(self.store.rows(1,10)[0]["state"],"stopped")
        self.assertIsNone(self.store.claim(1,10))

    def test_manual_job_and_idempotency(self):
        a=self.store.enqueue(1,10,"schedule","x",{},True)
        b=self.store.enqueue(1,10,"schedule","x",{},True)
        self.assertEqual(a,b)
        job=self.store.claim(1,10)
        self.store.finish(job,"done")
        self.store.enqueue(1,10,"schedule","x",{},True)
        self.assertIsNone(self.store.claim(1,10))

    def test_scope_and_post_pointers(self):
        self.store.put(1,"channel:results",100)
        self.assertIsNone(self.store.get(2,"channel:results"))
        self.store.save_post(1,10,"result:a",100,200)
        self.assertEqual(self.store.post(1,10,"result:a"),(100,200))
        self.assertIsNone(self.store.post(2,10,"result:a"))
        self.assertIsNone(self.store.post(1,11,"result:a"))

    def test_interrupted_job_not_replayed(self):
        self.store.set_mode(1,"results","automatic")
        self.store.enqueue(1,10,"results","x",{})
        self.store.claim(1,10)
        restarted=f.FlowStore(self.store.path)
        self.assertEqual(restarted.rows(1,10)[0]["state"],"error")
        self.assertIsNone(restarted.claim(1,10))

    def test_raw_binding_unique_and_guild_scoped(self):
        self.store.release(1,10,[("S1-M1",99),("S1-M2",98)])
        self.assertEqual(self.store.released(1,10,99,True),[("S1-M1",99)])
        self.assertTrue(self.store.bind_raw(1,10,"S1-M1",123,99))
        self.assertFalse(self.store.bind_raw(1,10,"S1-M1",124,99))
        self.assertFalse(self.store.bind_raw(1,10,"S1-M2",123,98))
        self.assertEqual(self.store.released(1,10,99,True),[])
        self.assertEqual(self.store.released(2,10),[])

    def test_identify_requires_both_teams_and_no_ambiguity(self):
        x=plan()
        stage=x["stages"][0]
        fixture=stage["fixtures"][0]
        pair=[r for r in stage["fixtures"] if {r["a"],r["b"]}=={fixture["a"],fixture["b"]}]
        rosters={name.casefold():{i+1} for i,name in enumerate(x["teams"])}
        uids=[next(iter(rosters[fixture[a].casefold()])) for a in ("a","b")]
        self.assertIsNotNone(f.identify_fixture(x,[(fixture["id"],99)],99,uids,rosters))
        self.assertIsNone(f.identify_fixture(x,[(fixture["id"],99)],98,uids,rosters))
        self.assertIsNone(f.identify_fixture(x,[(fixture["id"],99)],99,uids+[100],rosters))
        self.assertIsNone(f.identify_fixture(x,[(r["id"],99) for r in pair],99,uids,rosters))

    def test_due_rounds_never_open_future_round(self):
        x=plan(start="2027-01-01",interval=2)
        self.assertEqual(list(f.current_rounds(x,date(2026,12,31))),[])
        self.assertEqual([r for _,r in f.current_rounds(x,date(2027,1,1))],[1])
        for r in x["stages"][0]["fixtures"]:
            if r["round"]==1:
                p.record_result(x,r["id"],"a")
        self.assertEqual(list(f.current_rounds(x,date(2027,1,1))),[])
        self.assertEqual([r for _,r in f.current_rounds(x,date(2027,1,3))],[2])

    def test_point_pages_existing_format_and_history(self):
        x=plan(n=14)
        st=x["stages"][0]
        for r in st["fixtures"][:2]:
            p.record_result(x,r["id"],"a")
        pages=f.table_pages(st,11)
        self.assertEqual([len(r[3]) for r in pages],[11,3])
        rows=[r for page in pages for r in page[3]]
        self.assertEqual(sum(r["matches_won"] for r in rows),2)
        self.assertEqual(sum(r["matches_lost"] for r in rows),2)
        self.assertEqual(sum(r["points"] for r in rows),4)
        self.assertEqual(sum(len(r["history"]) for r in rows),4)

    def test_match_number_unique_across_competitions(self):
        x=p.validate_plan("Cup",["A","B","C","D"],[
            dict(competition="Main",name="Group",source="all",kind="league",groups=1,legs=1,top=2),
            dict(competition="Side",name="Final",source={"teams":["A","B"]},kind="knockout")])
        p.refresh(x)
        numbers=[f.match_no(x,r["id"]) for st in x["stages"] for r in st["fixtures"]]
        self.assertEqual(numbers,list(range(1,8)))

    def test_lock_delay_does_not_block_other_jobs(self):
        import time
        self.store.set_mode(1,"lock","automatic")
        self.store.set_mode(1,"stats","automatic")
        self.store.enqueue(1,10,"lock","a",{"due":time.time()+1000})
        self.store.enqueue(1,10,"stats","a",{})
        job=self.store.claim(1,10)
        self.assertEqual(job["feature"],"stats")
        self.store.finish(job,"done")
        self.assertIsNone(self.store.claim(1,10))

    def test_match_numbers_follow_round_then_group(self):
        x=p.validate_plan("Cup",[f"T{i}" for i in range(8)],
            [dict(competition="Main",name="Groups",source="all",kind="league",groups=2,legs=1,top=2)])
        p.refresh(x)
        st=x["stages"][0]
        first=[r for r in st["fixtures"] if r["round"]==1]
        self.assertEqual([f.match_no(x,r["id"]) for r in first],[1,2,3,4])
        later=[r for r in st["fixtures"] if r["round"]==2]
        self.assertEqual([f.match_no(x,r["id"]) for r in later],[5,6,7,8])
