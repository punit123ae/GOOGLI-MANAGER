import tempfile
import unittest
from pathlib import Path

from cogs.tournaments import tournament_core as tc
from cogs.automation import automation_steps as st


class FakeServices:
    def stats_competition(self, match):
        return match["competition"]

    """Records calls; every behaviour a test needs can be switched on a field."""

    def __init__(self):
        self.calls = []
        self.points_status = "new"
        self.stored_winner = None
        self.imported = set()
        self.identity = (True, "")
        self.live_tracked = False
        self.fielding = [(1, 2, 0)]
        self.fielding_applied = False
        self.prediction = 7
        self.fail_publish = 0
        self.competitions = {"MAIN TOURNAMENT", "THE LAST GATE", "CUSTOM CUP"}

    async def publish_result(self, m, w, l):
        self.calls.append(("publish", m["match_no"], w))
        if self.fail_publish:
            self.fail_publish -= 1
            raise OSError("discord is down")
        return "posted"

    async def record_points(self, m, w, l, resync):
        self.calls.append(("points", m["match_no"], w, resync))
        return self.points_status, "stage mismatch" if self.points_status == "conflict" else None

    async def stored_points_winner(self, m):
        return self.stored_winner

    async def refresh_points_images(self, g):
        self.calls.append(("images", g))

    async def stats_imported(self, g, source):
        return source in self.imported

    async def competition_exists(self, g, c):
        return c in self.competitions

    async def competition_label(self, g, c):
        return c.title()

    async def stats_identity_ok(self, m, source):
        return self.identity

    async def import_stats(self, m, source, competition):
        self.calls.append(("import", source, competition))
        self.imported.add(source)
        return "imported 10 players"

    async def channel_live_tracked(self, cid):
        return self.live_tracked

    async def fielding_rows(self, g, source):
        return [] if self.fielding_applied else self.fielding      # the real service hides already-synced matches

    async def apply_fielding(self, g, source, rows):
        self.calls.append(("fielding", source))
        done_before, self.fielding_applied = self.fielding_applied, True
        return not done_before

    async def refresh_leaderboards(self, g):
        self.calls.append(("lb", g))
        return "leaderboards refreshed"

    async def find_prediction(self, m):
        return self.prediction

    async def score_predictions(self, m, number):
        self.calls.append(("predict", number, m["winner_key"]))
        return "scored"

    async def refresh_qualification(self, m):
        self.calls.append(("qualify", m["match_no"]))
        return "qualification recalculated"

    async def post_report(self, m):
        self.calls.append(("report", m["match_no"]))

    async def open_prediction(self, m):
        self.calls.append(("open", m["match_no"]))
        return 7 if m["team_a_key"] != "unreg" else None

    async def close_prediction(self, m, n):
        self.calls.append(("close", n))

    async def announce_status(self, m):
        self.calls.append(("announce", m["status"]))


def fx(a, b, no, **kw):
    return dict(stage_key="stage 1", stage_name="Stage 1", group_key="stage 1::a", round_no=1, match_no=no,
                team_a=a.title(), team_b=b.title(), team_a_key=a, team_b_key=b, channel_id=500, **kw)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.core = tc.Core(str(Path(tmp.name) / "a.db"))
        self.svc = FakeServices()
        self.pipe = st.Pipeline(self.core, self.svc)
        self.uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]

    def go(self, winner="hv", modes=None, configured=True):
        if configured and self.core.config(1, "competition") is None:
            self.core.set_config(1, "competition", "MAIN TOURNAMENT")
        for f in tc.FEATURES:
            self.core.set_mode(1, f, (modes or {}).get(f, "automatic"))
        rev, kind = self.core.record_result(self.uid, winner)
        self.core.enqueue_result_pipeline(1, self.uid, rev)
        return rev

    def states(self):
        return {(j["step"], j["revision"]): j["state"] for j in self.core.jobs_for(1, self.uid)}

    async def test_full_happy_path_in_order(self):
        self.core.attach(self.uid, stats_source_id=555)
        self.go()
        await st.drain(self.core, self.pipe)
        s = self.states()
        self.assertTrue(all(v == "done" for k, v in s.items()), s)
        order = [c[0] for c in self.svc.calls if c[0] in ("publish", "points", "import", "fielding", "lb", "predict", "qualify", "report")]
        self.assertLess(order.index("publish"), order.index("points"))
        self.assertLess(order.index("import"), order.index("fielding"))
        self.assertLess(order.index("points"), order.index("qualify"))
        self.assertLess(order.index("import"), order.index("predict"))

    async def test_nothing_runs_when_everything_is_disabled(self):
        self.go(modes={f: "disabled" for f in tc.FEATURES})
        self.assertEqual(await st.drain(self.core, self.pipe), 0)
        self.assertEqual(self.svc.calls, [])

    async def test_running_twice_does_not_repeat_work(self):
        self.core.attach(self.uid, stats_source_id=555)
        rev = self.go()
        await st.drain(self.core, self.pipe)
        before = len(self.svc.calls)
        self.core.enqueue_result_pipeline(1, self.uid, rev)         # duplicate event
        self.core.record_result(self.uid, "hv")                     # duplicate verification
        await st.drain(self.core, self.pipe)
        self.assertEqual(len(self.svc.calls), before)

    async def test_failed_step_blocks_only_its_dependants_and_retry_continues(self):
        self.core.attach(self.uid, stats_source_id=555)
        self.svc.points_status = "conflict"
        self.go()
        t = 0.0
        for _ in range(8):                                           # exhaust retries (backoff skipped via fake clock)
            job = self.core.claim(now=1e12)
            if job is None:
                break
            await st.execute(self.core, self.pipe, job)
        s = self.states()
        self.assertEqual(s[("points_table", 1)], "failed")
        self.assertEqual(s[("results", 1)], "done")
        self.assertEqual(s[("qualification", 1)], "pending")          # waits for points, not run
        self.assertEqual(s[("stats_import", 1)], "done")              # independent branch finished
        self.svc.points_status = "new"
        failed = [j for j in self.core.jobs_for(1, self.uid) if j["state"] == "failed"][0]
        self.assertTrue(self.core.retry(failed["job_id"]))
        publishes_before = [c for c in self.svc.calls if c[0] == "publish"]
        await st.drain(self.core, self.pipe)
        self.assertEqual([c for c in self.svc.calls if c[0] == "publish"], publishes_before)   # not repeated
        self.assertEqual(self.states()[("qualification", 1)], "done")

    async def test_transient_error_is_retried_without_losing_the_job(self):
        self.svc.fail_publish = 1
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"results": "automatic"})
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("results", 1)], "pending")   # scheduled for a retry
        job = self.core.claim(now=1e12)
        await st.execute(self.core, self.pipe, job)
        self.assertEqual(self.states()[("results", 1)], "done")

    async def test_stats_wait_then_import_when_the_message_arrives(self):
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"stats_import": "automatic", "fielding": "automatic"})
        self.core.set_config(1, "competition", "MAIN TOURNAMENT")
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("stats_import", 1)], "waiting")
        self.assertEqual(self.states()[("fielding", 1)], "pending")   # blocked behind stats, nothing ran
        self.core.attach(self.uid, stats_source_id=555)
        self.core.wake(1, self.uid, "stats_import")
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("stats_import", 1)], "done")
        self.assertEqual(self.states()[("fielding", 1)], "done")

    async def test_unverifiable_stats_ask_staff_instead_of_guessing(self):
        self.svc.identity = (False, "players do not match both squads")
        self.core.attach(self.uid, stats_source_id=555)
        self.core.set_config(1, "competition", "MAIN TOURNAMENT")
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"stats_import": "automatic"})
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("stats_import", 1)], "awaiting_approval")
        self.assertNotIn("import", [c[0] for c in self.svc.calls])
        job = [j for j in self.core.jobs_for(1, self.uid) if j["step"] == "stats_import"][0]
        self.core.approve(job["job_id"])
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("stats_import", 1)], "done")

    async def test_unconfigured_competition_asks_staff(self):
        self.core.attach(self.uid, stats_source_id=555)
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"stats_import": "automatic"}, configured=False)
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("stats_import", 1)], "awaiting_approval")

    async def test_unknown_competition_fails_loudly(self):
        self.core.attach(self.uid, stats_source_id=555, competition="DELETED CUP")
        self.core.set_config(1, "competition", "x")
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"stats_import": "automatic"})
        for _ in range(4):
            job = self.core.claim(now=1e12)
            if job:
                await st.execute(self.core, self.pipe, job)
        self.assertEqual(self.states()[("stats_import", 1)], "failed")

    async def test_import_uses_the_matchs_own_competition(self):
        self.core.attach(self.uid, stats_source_id=555, competition="THE LAST GATE")
        self.core.set_config(1, "competition", "THE LAST GATE")
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"stats_import": "automatic"})
        await st.drain(self.core, self.pipe)
        self.assertIn(("import", 555, "THE LAST GATE"), self.svc.calls)

    async def test_live_tracked_stadium_is_not_double_counted(self):
        self.svc.live_tracked = True
        self.core.attach(self.uid, stats_source_id=555)
        self.core.set_config(1, "competition", "MAIN TOURNAMENT")
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"stats_import": "automatic", "fielding": "automatic"})
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("fielding", 1)], "skipped")
        self.assertNotIn("fielding", [c[0] for c in self.svc.calls])

    async def test_correction_reruns_dependants_once_and_keeps_old_post(self):
        self.core.attach(self.uid, stats_source_id=555)
        self.go()
        await st.drain(self.core, self.pipe)
        rev, kind = self.core.record_result(self.uid, "ds")
        self.assertEqual((rev, kind), (2, "corrected"))
        self.core.enqueue_result_pipeline(1, self.uid, rev)
        await st.drain(self.core, self.pipe)
        s = self.states()
        self.assertEqual(s[("results", 2)], "skipped")                # no second public post
        self.assertEqual(s[("points_table", 2)], "done")
        self.assertIn(("points", 24, "Ds", True), self.svc.calls)    # resync=True: replaces, never double-counts
        self.assertEqual(len([c for c in self.svc.calls if c[0] == "import"]), 1)   # stats not imported twice
        self.assertEqual(len([c for c in self.svc.calls if c[0] == "fielding"]), 1)
        self.assertIn(("predict", 7, "ds"), self.svc.calls)          # predictions re-scored with the new winner

    async def test_points_table_with_a_different_stored_winner_fails_not_overwrites(self):
        self.svc.points_status = "duplicate"
        self.svc.stored_winner = "ds"
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"points_table": "automatic"})
        for _ in range(4):
            job = self.core.claim(now=1e12)
            if job:
                await st.execute(self.core, self.pipe, job)
        self.assertEqual(self.states()[("points_table", 1)], "failed")
        failed = self.core.jobs_for(1, self.uid)[0]
        self.assertIn("DIFFERENT winner", [j for j in self.core.jobs_for(1, self.uid) if j["state"] == "failed"][0]["note"])

    async def test_duplicate_points_with_same_winner_is_fine(self):
        self.svc.points_status = "duplicate"
        self.svc.stored_winner = "hv"
        self.go(modes={f: "disabled" for f in tc.FEATURES} | {"points_table": "automatic"})
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.states()[("points_table", 1)], "done")

    async def test_cancelled_match_skips_result_steps(self):
        self.core.set_status(self.uid, "cancelled")
        for f in tc.FEATURES:
            self.core.set_mode(1, f, "automatic")
        self.core.enqueue_result_pipeline(1, self.uid, 1)
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.svc.calls, [])

    async def test_prediction_lifecycle(self):
        self.core.set_mode(1, "predictions", "automatic")
        self.core.enqueue(1, self.uid, "predictions_open")
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.core.match(self.uid)["prediction_number"], 7)
        self.core.enqueue(1, self.uid, "predictions_close")
        await st.drain(self.core, self.pipe)
        self.assertIn(("close", 7), self.svc.calls)

    async def test_prediction_for_unregistered_team_is_skipped(self):
        uid = self.core.register_fixtures(1, [fx("unreg", "ds", 30)])["created"][0]
        self.core.set_mode(1, "predictions", "automatic")
        self.core.enqueue(1, uid, "predictions_open")
        await st.drain(self.core, self.pipe)
        self.assertEqual(self.core.jobs_for(1, uid)[0]["state"], "skipped")

    async def test_servers_do_not_affect_each_other(self):
        other = self.core.register_fixtures(2, [fx("hv", "ds", 24)])["created"][0]
        for f in tc.FEATURES:
            self.core.set_mode(2, f, "automatic")      # server 2 opts in, server 1 never did
        rev, _ = self.core.record_result(self.uid, "hv")
        self.core.enqueue_result_pipeline(1, self.uid, rev)
        rev2, _ = self.core.record_result(other, "ds")
        self.core.enqueue_result_pipeline(2, other, rev2)
        await st.drain(self.core, self.pipe)
        self.assertTrue(all(j["state"] == "skipped" for j in self.core.jobs_for(1, self.uid)))
        self.assertTrue(any(j["state"] == "done" for j in self.core.jobs_for(2, other)))
        self.assertTrue(all(c[1] != 1 for c in self.svc.calls if c[0] in ("images", "lb")))


class FixtureReadTests(unittest.TestCase):
    def test_numbers_match_schedule_and_reserves_are_kept_apart(self):
        import os
        import sqlite3
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gdb = os.path.join(tmp.name, "g.db")
        c = sqlite3.connect(gdb)
        c.executescript("""
        CREATE TABLE group_styles (guild_id INTEGER, group_key TEXT, group_name TEXT, position INTEGER);
        CREATE TABLE generated_fixtures (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER, group_key TEXT,
            round_no INTEGER, day_no INTEGER, team_one TEXT, team_two TEXT, generated_at TEXT);
        CREATE TABLE tournament_stages (guild_id INTEGER, stage_key TEXT, stage_name TEXT, created_at TEXT);
        CREATE TABLE team_home_stadiums (guild_id INTEGER, team_name_key TEXT, team_name TEXT, channel_id INTEGER);
        """)
        c.execute("INSERT INTO tournament_stages VALUES (1,'stage 1','Stage 1','2026-01-01')")
        c.execute("INSERT INTO group_styles VALUES (1,'stage 1::a','A',1)")
        c.execute("INSERT INTO group_styles VALUES (1,'stage 1::b','B',2)")
        rows = [("stage 1::a", 1, "Hv", "Ds"), ("stage 1::b", 1, "Kt", "Ab"), ("stage 1::a", 2, "Ds", "Kt")]
        for g, d, a, b in rows:
            c.execute("INSERT INTO generated_fixtures (guild_id, group_key, round_no, day_no, team_one, team_two, generated_at) "
                      "VALUES (1,?,?,?,?,?,'x')", (g, d, d, a, b))
        c.execute("INSERT INTO team_home_stadiums VALUES (1,'hv','Hv',900)")
        c.commit()
        c.close()
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        fixtures = st.read_fixtures(1, group_db=gdb)
        numbers = {(f["team_a"], f["team_b"]): f["match_no"] for f in fixtures}
        self.assertEqual(numbers, {("Hv", "Ds"): 1, ("Kt", "Ab"): 2, ("Ds", "Kt"): 3})
        self.assertEqual([f["channel_id"] for f in fixtures if f["team_a"] == "Hv"], [900])


if __name__ == "__main__":
    unittest.main()
