"""+result team resolution."""
import pathlib
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
