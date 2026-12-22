"""Discord-facing parts of the automation cog, driven with fakes (no network, no Discord)."""
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from cogs.tournaments import tournament_core as tc


def points_db():
    conn = sqlite3.connect("points_table.db")
    conn.row_factory = sqlite3.Row
    return conn


def connect_points_db():           # looked up on this module by the cog, like the real PointsTable module
    return points_db()


class FakePoints:
    pass


FakePoints.__module__ = __name__


def fx(a, b, no, stage="stage 1", **kw):
    return dict(stage_key=stage, stage_name=stage.title(), group_key=f"{stage}::a", round_no=1, match_no=no,
                team_a=a.title(), team_b=b.title(), team_a_key=a, team_b_key=b, channel_id=kw.get("channel_id", 500))


class CogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.cwd)
        conn = points_db()
        conn.execute("CREATE TABLE imported_match_results (guild_id INTEGER, stage_scope TEXT, match_no TEXT, "
                     "winner_team_key TEXT, loser_team_key TEXT, imported_by INTEGER)")
        conn.commit()
        conn.close()
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE stats_imports (source_message_id INTEGER PRIMARY KEY, guild_id INTEGER, imported_by INTEGER,
            imported_at REAL, competition TEXT);
        CREATE TABLE match_teams (source_message_id INTEGER, user_id INTEGER, team_name TEXT);
        """)
        self.bot = NS(db=db, user=NS(id=99), guilds=[], get_cog=lambda name: FakePoints() if name == "PointsTable" else None,
                      get_guild=lambda gid: None)
        from cogs.automation.automation import Automation
        self.cog = Automation(self.bot)
        self.core = self.cog.core

    def add_result(self, guild, scope, no, winner, loser):
        conn = points_db()
        conn.execute("INSERT INTO imported_match_results VALUES (?,?,?,?,?,1)",
                     (guild, scope, str(no), f"{scope}::{winner}", f"{scope}::{loser}"))
        conn.commit()
        conn.close()

    def jobs(self, uid):
        return {(j["step"], j["revision"]): j["state"] for j in self.core.jobs_for(1, uid)}

    async def test_staff_result_is_linked_without_a_second_post(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        for f in tc.FEATURES:
            self.core.set_mode(1, f, "automatic")
        self.add_result(1, "stage 1", 24, "hv", "ds")
        self.assertEqual(await self.cog.reconcile_results(1), 1)
        self.assertEqual(self.core.match(uid)["status"], "completed")
        self.assertEqual(self.jobs(uid)[("results", 1)], "skipped")       # staff already posted it
        self.assertEqual(self.jobs(uid)[("points_table", 1)], "pending")
        self.assertEqual(await self.cog.reconcile_results(1), 0)           # running again changes nothing
        self.assertEqual(len(self.core.jobs_for(1, uid)), len(tc.RESULT_STEPS) + 1)   # + predictions_close

    async def test_edited_result_becomes_one_correction(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        self.add_result(1, "stage 1", 24, "hv", "ds")
        await self.cog.reconcile_results(1)
        conn = points_db()
        conn.execute("UPDATE imported_match_results SET winner_team_key='stage 1::ds', loser_team_key='stage 1::hv'")
        conn.commit()
        conn.close()
        self.assertEqual(await self.cog.reconcile_results(1), 1)
        self.assertEqual(self.core.match(uid)["result_revision"], 2)
        self.assertEqual(await self.cog.reconcile_results(1), 0)

    async def test_stages_and_servers_never_mix(self):
        a = self.core.register_fixtures(1, [fx("hv", "ds", 5, stage="stage 1")])["created"][0]
        b = self.core.register_fixtures(1, [fx("hv", "ds", 5, stage="the last gate")])["created"][0]
        c = self.core.register_fixtures(2, [fx("hv", "ds", 5, stage="stage 1")])["created"][0]
        self.add_result(1, "the last gate", 5, "ds", "hv")
        await self.cog.reconcile_results(1)
        self.assertEqual(self.core.match(a)["result_revision"], 0)
        self.assertEqual(self.core.match(b)["winner_key"], "ds")
        self.assertEqual(self.core.match(c)["result_revision"], 0)

    async def test_legacy_unscoped_and_unknown_rows_are_not_guessed(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        self.add_result(1, "", 24, "hv", "ds")                 # no stage: ambiguous
        self.add_result(1, "stage 1", 24, "someone else", "ds")  # winner is not in the fixture
        self.add_result(1, "stage 1", 77, "hv", "ds")          # unknown match number
        self.assertEqual(await self.cog.reconcile_results(1), 0)
        self.assertEqual(self.core.match(uid)["result_revision"], 0)

    async def test_stats_link_uses_staffs_competition_and_never_guesses(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        self.bot.db.execute("INSERT INTO stats_imports VALUES (1000, 1, 5, 1.0, 'THE LAST GATE')")
        self.bot.db.executemany("INSERT INTO match_teams VALUES (1000, ?, ?)", [(1, "Hv"), (2, "Ds")])
        ctx = NS(guild=NS(id=1), channel=NS(id=500), message=NS(reference=NS(message_id=1000)))
        await self.cog.link_stats(ctx)
        row = self.core.match(uid)
        self.assertEqual((row["stats_source_id"], row["competition"]), (1000, "THE LAST GATE"))
        # a second import of the same pair cannot attach to a match that already has stats
        self.bot.db.execute("INSERT INTO stats_imports VALUES (1001, 1, 5, 2.0, 'MAIN TOURNAMENT')")
        self.bot.db.executemany("INSERT INTO match_teams VALUES (1001, ?, ?)", [(1, "Hv"), (2, "Ds")])
        await self.cog.link_stats(NS(guild=NS(id=1), channel=NS(id=500), message=NS(reference=NS(message_id=1001))))
        self.assertEqual(self.core.match(uid)["stats_source_id"], 1000)

    async def test_two_open_candidates_means_no_link(self):
        self.core.register_fixtures(1, [fx("hv", "ds", 24), dict(fx("hv", "ds", 30), round_no=4)])
        self.bot.db.execute("INSERT INTO stats_imports VALUES (1000, 1, 5, 1.0, 'MAIN TOURNAMENT')")
        self.bot.db.executemany("INSERT INTO match_teams VALUES (1000, ?, ?)", [(1, "Hv"), (2, "Ds")])
        await self.cog.link_stats(NS(guild=NS(id=1), channel=NS(id=500), message=NS(reference=NS(message_id=1000))))
        self.assertTrue(all(m["stats_source_id"] is None for m in self.core.matches(1)))

    async def test_failed_import_is_not_linked(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        await self.cog.link_stats(NS(guild=NS(id=1), channel=NS(id=500), message=NS(reference=NS(message_id=4242))))
        self.assertIsNone(self.core.match(uid)["stats_source_id"])

    async def test_verify_result_is_idempotent_and_wakes_worker(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        match = self.core.match(uid)
        self.assertEqual(await self.cog.verify_result(match, "hv", published=False), "new")
        self.assertTrue(self.cog.wake.is_set())
        self.assertEqual(await self.cog.verify_result(self.core.match(uid), "hv", published=False), "unchanged")
        self.assertEqual(await self.cog.verify_result(self.core.match(uid), "ds", published=False), "corrected")
        self.assertEqual(self.core.match(uid)["result_revision"], 2)

    async def test_unconfigured_server_stays_silent(self):
        """Nothing is switched on: results are tracked but no work is queued to run."""
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        await self.cog.verify_result(self.core.match(uid), "hv", published=False)
        self.assertIsNone(self.core.claim())

    async def test_subscribers_receive_events_and_errors_are_contained(self):
        seen = []
        self.cog.subscribe("match_completed", lambda g, u, p: seen.append((g, u)))
        self.cog.subscribe("match_completed", lambda g, u, p: 1 / 0)
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24)])["created"][0]
        await self.cog.verify_result(self.core.match(uid), "hv", published=False)
        self.assertEqual(seen, [(1, uid)])

    async def test_raw_stats_message_is_matched_to_the_right_match(self):
        uid = self.core.register_fixtures(1, [fx("hv", "ds", 24), fx("kt", "ab", 25)])["created"][0]
        tdb = sqlite3.connect("team_registration.db")
        tdb.executescript("""
        CREATE TABLE registered_teams (id INTEGER PRIMARY KEY, guild_id INTEGER, name TEXT, captain_id INTEGER,
            vice_captain_id INTEGER, status TEXT);
        CREATE TABLE team_players (team_id INTEGER, user_id INTEGER);
        INSERT INTO registered_teams VALUES (1,1,'Hv',10,NULL,'approved'),(2,1,'Ds',20,NULL,'approved'),
            (3,1,'Kt',30,NULL,'approved'),(4,1,'Ab',40,NULL,'approved');
        INSERT INTO team_players VALUES (1,11),(2,21),(3,31),(4,41);
        """)
        tdb.commit()
        tdb.close()
        fake_stats = types.ModuleType("cogs.statistics.stats")
        fake_stats.parse_raw_stats = lambda text: [(10, 5, 5, 0, 0, 0, 0), (11, 1, 1, 0, 0, 0, 0), (20, 0, 0, 3, 6, 1, 0)]
        msg = NS(id=777, guild=NS(id=1), channel=NS(id=500), content="Raw statistics of the match:")
        with patch.dict(sys.modules, {"cogs.statistics.stats": fake_stats}):
            await self.cog._raw_stats_seen(msg)
        self.assertEqual(self.core.match(uid)["stats_source_id"], 777)
        # players from outside both squads: no match is guessed
        fake_stats.parse_raw_stats = lambda text: [(900, 5, 5, 0, 0, 0, 0), (901, 1, 1, 0, 0, 0, 0)]
        with patch.dict(sys.modules, {"cogs.statistics.stats": fake_stats}):
            await self.cog._raw_stats_seen(NS(id=778, guild=NS(id=1), channel=NS(id=500), content="Raw statistics of the match:"))
        self.assertTrue(all(m["stats_source_id"] in (None, 777) for m in self.core.matches(1)))


if __name__ == "__main__":
    unittest.main()
