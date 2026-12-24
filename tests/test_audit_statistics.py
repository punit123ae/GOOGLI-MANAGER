"""Server stats reset and re-import."""
import sqlite3
import unittest
from types import SimpleNamespace as NS
from unittest import mock
from unittest.mock import AsyncMock

from cogs.statistics import stats
from cogs.tournaments import comp_settings

GUILD, OTHER = 1, 2
ROWS = [(10, 20, 12, 0, 0, 0, 0)]


class ResetStatsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.cog = stats.Stats(NS(db=self.db))
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS stats_imports(source_message_id INTEGER PRIMARY KEY, guild_id INTEGER,"
            " imported_by INTEGER, imported_at REAL, competition TEXT);"
            "CREATE TABLE IF NOT EXISTS player_match_stats(source_message_id INTEGER, user_id INTEGER, runs INTEGER,"
            " balls_faced INTEGER, runs_conceded INTEGER, balls_bowled INTEGER, wickets INTEGER, not_out INTEGER,"
            " PRIMARY KEY(source_message_id, user_id));")
        patch = mock.patch.object(comp_settings, "require", return_value=NS(fielding_enabled=True))
        patch.start()
        self.addCleanup(patch.stop)

    def store(self, source, guild):
        self.cog.store_import(source, guild, 5, "MAIN TOURNAMENT", ROWS, {10: {"taken": 1, "dropped": 0}},
                              {10: 1}, {10: "Alpha"})

    def count(self, table, source):
        return self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE source_message_id=?", (source,)).fetchone()[0]

    def revision(self, guild):
        row = self.db.execute("SELECT revision FROM lb_stats_revision WHERE guild_id=?", (guild,)).fetchone()
        return row[0] if row else 0

    async def reset(self):
        view = stats.ResetServerStatsView(self.cog, GUILD, 5)
        interaction = NS(user=NS(id=5), response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))
        await view.confirm_reset.callback(interaction)

    async def test_reset_removes_fielding_and_match_can_be_imported_again(self):
        self.store(100, GUILD)
        self.store(200, OTHER)
        before = self.revision(GUILD)
        await self.reset()
        for table in ("stats_imports", "player_match_stats", "player_match_fielding", "match_teams"):
            self.assertEqual(self.count(table, 100), 0, table)
            self.assertEqual(self.count(table, 200), 1, table)
        self.assertGreater(self.revision(GUILD), before)
        self.store(100, GUILD)
        self.assertEqual(self.count("player_match_fielding", 100), 1)

    async def test_rows_orphaned_by_an_older_reset_do_not_block_import(self):
        self.db.execute("INSERT INTO player_match_fielding VALUES (100, 10, 3, 1, 1)")
        self.store(100, GUILD)
        row = self.db.execute("SELECT opportunities FROM player_match_fielding WHERE source_message_id=100").fetchone()
        self.assertEqual(row[0], 1)
