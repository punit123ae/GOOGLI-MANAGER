"""Recorded scorecards after their linked statistics import is removed."""
import sqlite3
import unittest

from cogs.matches import match_scores as ms


class RemovedImportTests(unittest.TestCase):
    def test_score_stays_correctable_after_linked_import_is_removed(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE stats_imports (source_message_id INTEGER, guild_id INTEGER, competition TEXT)")
        db.execute("INSERT INTO stats_imports VALUES (5, 1, 'CUP')")
        first = ms.parse_form("A", "B", "100/2 20", "90/3 20", "20", "none", "A")
        ms.record(db, 1, "CUP", "stage:x|", "k", first, 9, source=5)
        db.execute("DELETE FROM stats_imports")
        fixed = ms.parse_form("A", "B", "101/2 20", "90/3 20", "20", "none", "A")
        self.assertEqual(ms.record(db, 1, "CUP", "stage:x|", "k", fixed, 9, correct=True), "corrected")
        self.assertIsNone(ms.get(db, 1, "CUP", "stage:x|", "k")[1])


if __name__ == "__main__":
    unittest.main()
