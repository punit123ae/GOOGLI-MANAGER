"""+result team resolution."""
import pathlib
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.automation.autoresults import AutoResults
from cogs.matches import results


class ResolveTeamTests(unittest.TestCase):
    def test_full_name_wins_over_prefix_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "team_registration.db")
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE registered_teams (guild_id INTEGER, name TEXT, name_key TEXT, status TEXT)")
            db.executemany("INSERT INTO registered_teams VALUES (1, ?, ?, 'approved')",
                           [("Mumbai", "mumbai"), ("Mumbai Indians", "mumbai indians")])
            db.commit()
            db.close()
            with patch.object(results, "_team_database_path", return_value=path):
                self.assertEqual(results._resolve_approved_team(1, "mumbai"), ("Mumbai", []))
                self.assertEqual(results._resolve_approved_team(1, "Mumbai Indians")[0], "Mumbai Indians")
                self.assertEqual(results._resolve_approved_team(1, "mum"), (None, ["Mumbai", "Mumbai Indians"]))


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_preview_is_shown_completely(self):
        status, ctx = SimpleNamespace(edit=AsyncMock()), SimpleNamespace(send=AsyncMock())
        lines = [f"`{n}` " + "x" * 160 for n in range(30)] + ["Reply `yes` to post"]
        await AutoResults._show_preview(ctx, status, lines)
        shown = [status.edit.call_args.kwargs["content"]] + [c.args[0] for c in ctx.send.call_args_list]
        self.assertEqual("\n".join(shown), "\n".join(lines))
        self.assertTrue(all(len(page) <= 2000 for page in shown))


if __name__ == "__main__":
    unittest.main()
