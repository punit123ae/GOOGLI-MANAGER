"""Background loops must survive one failing item."""
import asyncio
import contextlib
import io
import sqlite3
import unittest
from unittest.mock import MagicMock

from cogs.matches.scheduling import Scheduling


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


if __name__ == "__main__":
    unittest.main()
