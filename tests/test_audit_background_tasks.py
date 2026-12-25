"""Background loops must survive one failing item."""
import asyncio
import contextlib
import io
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock

from cogs.matches.scheduling import Scheduling
from cogs.tournaments.tournament_core import Core


class SchedulerResilienceTests(unittest.TestCase):
    def test_failing_match_does_not_block_the_next(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE matches (id INTEGER, guild_id INTEGER, status TEXT, start_time REAL)")
        db.executemany("INSERT INTO matches VALUES (?, 1, 'scheduled', 0)", [(1,), (2,)])
        started = []

        async def start_match(guild, row):
            if row["id"] == 1:
                raise sqlite3.OperationalError("database is locked")
            started.append(row["id"])

        async def expire_prompts():
            pass

        cog = MagicMock(db=db, start_match=start_match, expire_prompts=expire_prompts)
        with contextlib.redirect_stderr(io.StringIO()):
            asyncio.run(Scheduling.scheduler.coro(cog))
        self.assertEqual(started, [2])


class AutomationIdleTests(unittest.TestCase):
    def test_blocked_job_does_not_count_as_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Core(f"{tmp}/automation.db")
            stats, _ = core.enqueue(1, "m", "stats_import", 1, mode="automatic")
            core.enqueue(1, "m", "fielding", 1, mode="automatic")
            core.claim()
            core.finish(stats, "waiting", "no raw statistics yet")
            self.assertIsNone(core.next_due())  # fielding is pending but cannot run
            core.wake(1, "m", "stats_import")
            self.assertEqual(core.next_due(), 0)


if __name__ == "__main__":
    unittest.main()
