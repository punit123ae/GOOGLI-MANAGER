import tempfile
import unittest
from pathlib import Path

from cogs.tournaments import tournament_core as tc


def fx(a, b, no, rnd=1, stage="stage 1", group="stage 1::a", **kw):
    return dict(stage_key=stage, stage_name=stage.title(), group_key=group, round_no=rnd, match_no=no,
                team_a=a.title(), team_b=b.title(), team_a_key=a, team_b_key=b, channel_id=kw.get("channel_id", 500), **kw)


class CoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.core = tc.Core(str(Path(tmp.name) / "a.db"))
        self.g = 1

    def reg(self, *fixtures, guild=None):
        return self.core.register_fixtures(guild or self.g, list(fixtures))

    # ---- registry
    def test_register_is_idempotent_and_keeps_uid(self):
        first = self.reg(fx("hv", "ds", 1), fx("kt", "ab", 2))
        self.assertEqual(len(first["created"]), 2)
        again = self.reg(fx("hv", "ds", 1), fx("kt", "ab", 2))
        self.assertEqual((again["created"], again["updated"], again["unchanged"]), ([], 0, 2))
        self.assertEqual(len(self.core.matches(self.g)), 2)

    def test_team_order_does_not_create_a_duplicate(self):
        self.reg(fx("hv", "ds", 1))
        self.reg(fx("ds", "hv", 1))
        self.assertEqual(len(self.core.matches(self.g)), 1)

    def test_renumbering_updates_in_place(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        res = self.reg(fx("hv", "ds", 7))
        self.assertEqual(res["updated"], 1)
        self.assertEqual(self.core.match(uid)["match_no"], 7)

    def test_two_legs_in_different_rounds_are_separate_matches(self):
        self.reg(fx("hv", "ds", 1, rnd=1), fx("hv", "ds", 9, rnd=5))
        self.assertEqual(len(self.core.matches(self.g)), 2)

    def test_servers_are_isolated(self):
        self.reg(fx("hv", "ds", 1), guild=1)
        self.reg(fx("hv", "ds", 1), guild=2)
        self.assertEqual(len(self.core.matches(1)), 1)
        self.assertEqual(len(self.core.matches(2)), 1)
        self.core.set_mode(1, "results", "automatic")
        self.assertEqual(self.core.mode(2, "results"), "disabled")

    def test_reserved_fixture_has_reserved_status_and_own_key(self):
        res = self.reg(dict(fx("hv", "ds", 40), kind="reserve", reservation_id=3))
        self.assertEqual(self.core.match(res["created"][0])["status"], "reserved")

    def test_competitions_stay_separate(self):
        a = self.core.register_fixtures(1, [fx("hv", "ds", 1)], competition="MAIN TOURNAMENT")["created"][0]
        b = self.core.register_fixtures(1, [fx("hv", "ds", 1, stage="gate", group="gate::a")], competition="THE LAST GATE")["created"][0]
        self.assertNotEqual(a, b)
        self.assertEqual(self.core.match(b)["competition"], "THE LAST GATE")

    # ---- status machine
    def test_status_rules(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.assertTrue(self.core.set_status(uid, "live"))
        self.assertFalse(self.core.set_status(uid, "live"))
        self.core.set_status(uid, "postponed")
        self.core.set_status(uid, "cancelled")
        with self.assertRaises(ValueError):
            self.core.set_status(uid, "completed")
        with self.assertRaises(ValueError):
            self.core.set_status(uid, "nonsense")

    # ---- results / corrections
    def test_result_revisions(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.assertEqual(self.core.record_result(uid, "hv", 11), (1, "new"))
        self.assertEqual(self.core.match(uid)["status"], "completed")
        self.assertEqual(self.core.record_result(uid, "hv", 11), (1, "unchanged"))     # duplicate event
        self.assertEqual(self.core.record_result(uid, "ds"), (2, "corrected"))
        with self.assertRaises(ValueError):
            self.core.record_result(uid, "someone else")

    def test_correction_cancels_unfinished_old_jobs_only(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "points_table", "automatic")
        self.core.set_mode(1, "results", "automatic")
        rev, _ = self.core.record_result(uid, "hv")
        self.core.enqueue_result_pipeline(1, uid, rev)
        done = self.core.claim()
        self.core.finish(done["job_id"], "done")
        rev2, _ = self.core.record_result(uid, "ds")
        states = {(j["step"], j["revision"]): j["state"] for j in self.core.jobs_for(1, uid)}
        self.assertEqual(states[("results", 1)], "done")                      # finished work is history
        self.assertEqual(states[("points_table", 1)], "cancelled")           # unfinished work is dropped
        self.assertEqual(rev2, 2)

    # ---- queue
    def test_duplicate_events_make_one_job_per_step(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.enqueue_result_pipeline(1, uid, 1)
        self.core.enqueue_result_pipeline(1, uid, 1)
        self.assertEqual(len(self.core.jobs_for(1, uid)), len(tc.RESULT_STEPS))

    def test_modes_set_first_state(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "results", "automatic")
        self.core.set_mode(1, "points_table", "approval")
        self.core.enqueue_result_pipeline(1, uid, 1)
        st = {j["step"]: j["state"] for j in self.core.jobs_for(1, uid)}
        self.assertEqual(st["results"], "pending")
        self.assertEqual(st["points_table"], "awaiting_approval")
        self.assertEqual(st["leaderboards"], "skipped")

    def test_dependencies_and_single_runner_per_match(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        for f in ("results", "points_table", "stats_import"):
            self.core.set_mode(1, f, "automatic")
        self.core.enqueue_result_pipeline(1, uid, 1)
        first = self.core.claim()
        self.assertEqual(first["step"], "results")
        self.assertIsNone(self.core.claim())            # same match already has a running job
        self.core.finish(first["job_id"], "done")
        second = self.core.claim()
        self.assertEqual(second["step"], "points_table")  # points waits for results, then runs before stats
        self.core.finish(second["job_id"], "done")
        third = self.core.claim()
        self.assertEqual(third["step"], "stats_import")

    def test_downstream_waits_for_waiting_step(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        for f in ("stats_import", "fielding"):
            self.core.set_mode(1, f, "automatic")
        self.core.enqueue_result_pipeline(1, uid, 1)
        job = self.core.claim()
        self.assertEqual(job["step"], "stats_import")
        self.core.finish(job["job_id"], "waiting", "waiting for the raw stats message")
        self.assertIsNone(self.core.claim())            # fielding must not run yet
        self.assertEqual(self.core.wake(1, uid, "stats_import"), 1)
        self.assertEqual(self.core.claim()["step"], "stats_import")

    def test_failure_backoff_then_failed_then_retry_runs_only_that_step(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "results", "automatic")
        self.core.enqueue(1, uid, "results", 1)
        t = 1000.0
        for expected in ("retry", "retry", "failed"):
            job = self.core.claim(now=t)
            self.assertEqual(self.core.fail(job["job_id"], "boom", now=t), expected)
            t += 10_000
        self.assertEqual(self.core.job(job["job_id"])["state"], "failed")
        self.assertTrue(self.core.retry(job["job_id"]))
        self.assertFalse(self.core.retry(job["job_id"]))   # already pending
        self.assertEqual(self.core.claim(now=t)["step"], "results")

    def test_backoff_delays_the_next_try(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "results", "automatic")
        self.core.enqueue(1, uid, "results", 1)
        job = self.core.claim(now=100.0)
        self.core.fail(job["job_id"], "x", now=100.0)
        self.assertIsNone(self.core.claim(now=101.0))
        self.assertIsNotNone(self.core.claim(now=100.0 + tc.BACKOFF[0] + 1))

    def test_restart_recovery(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "results", "automatic")
        self.core.enqueue(1, uid, "results", 1)
        job = self.core.claim()
        self.assertEqual(self.core.job(job["job_id"])["state"], "running")
        reopened = tc.Core(self.core.path)               # new process, same file
        self.assertEqual(reopened.recover(), 1)
        self.assertEqual(reopened.claim()["job_id"], job["job_id"])

    def test_approval_flow(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "results", "approval")
        jid, _ = self.core.enqueue(1, uid, "results", 1)
        self.assertIsNone(self.core.claim())             # nothing runs until staff approve
        self.assertTrue(self.core.approve(jid))
        self.assertFalse(self.core.approve(jid))
        self.assertEqual(self.core.claim()["job_id"], jid)

    def test_reject_unblocks_downstream(self):
        uid = self.reg(fx("hv", "ds", 1))["created"][0]
        self.core.set_mode(1, "results", "approval")
        self.core.set_mode(1, "points_table", "automatic")
        self.core.enqueue_result_pipeline(1, uid, 1)
        res = [j for j in self.core.jobs_for(1, uid) if j["step"] == "results"][0]
        self.assertIsNone(self.core.claim())
        self.core.reject(res["job_id"])
        self.assertEqual(self.core.claim()["step"], "points_table")

    # ---- identity
    def test_identity_needs_both_squads_and_one_match(self):
        self.reg(fx("hv", "ds", 1), fx("kt", "ab", 2))
        rosters = {"hv": {1, 2, 3}, "ds": {4, 5, 6}, "kt": {7, 8}, "ab": {9, 10}}
        cands = self.core.open_matches_in_channel(1, 500)
        row, why = tc.identify_by_players(cands, rosters, [1, 2, 4, 5])
        self.assertEqual((row["match_no"], why), (1, None))
        row, why = tc.identify_by_players(cands, rosters, [1, 2, 3])          # only one team seen
        self.assertIsNone(row)
        row, why = tc.identify_by_players(cands, rosters, [1, 2, 7, 8, 40, 41, 42, 43])   # mostly strangers
        self.assertIsNone(row)

    def test_identity_refuses_ambiguous_double_header(self):
        self.reg(fx("hv", "ds", 1, rnd=1), fx("hv", "ds", 9, rnd=5))
        rosters = {"hv": {1}, "ds": {2}}
        row, why = tc.identify_by_players(self.core.open_matches_in_channel(1, 500), rosters, [1, 2])
        self.assertIsNone(row)
        self.assertIn("more than one", why)


if __name__ == "__main__":
    unittest.main()
