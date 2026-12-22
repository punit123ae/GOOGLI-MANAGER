import sqlite3
import unittest
from cogs.standings.result_scope import migrate_imported_results, unresolved_match, assign_legacy_scope

class Tests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:');self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE imported_match_results(guild_id INTEGER,match_no TEXT,winner_team_key TEXT,loser_team_key TEXT,imported_by INTEGER,imported_at TEXT,PRIMARY KEY(guild_id,match_no))')
        self.db.executemany('INSERT INTO imported_match_results VALUES(?,?,?,?,?,?)',[(1,'1','s1::a','s1::b',5,'2026-01-01'),(1,'2','a','b',5,'2026-01-02'),(2,'1','s2::x','s2::y',6,'2026-01-03')]);self.db.commit()
    def test_migrate_and_repeat(self):
        migrate_imported_results(self.db);migrate_imported_results(self.db)
        self.assertEqual(self.db.execute('SELECT guild_id,stage_scope,match_no FROM imported_match_results ORDER BY guild_id,match_no').fetchall(),[(1,'s1','1'),(1,'','2'),(2,'s2','1')])
        self.db.execute('INSERT INTO imported_match_results VALUES(?,?,?,?,?,?,?)',(1,'s2','1','s2::a','s2::b',5,'2026-02-01'))
        with self.assertRaises(sqlite3.IntegrityError):self.db.execute('INSERT INTO imported_match_results VALUES(?,?,?,?,?,?,?)',(1,'s2','1','s2::a','s2::b',5,'2026-02-01'))
    def test_unresolved_explicit_assignment(self):
        migrate_imported_results(self.db);self.assertTrue(unresolved_match(self.db,1,'2'));self.assertFalse(unresolved_match(self.db,2,'2'))
        self.assertEqual(assign_legacy_scope(self.db,1,'2','s1'),1);self.assertFalse(unresolved_match(self.db,1,'2'));self.assertEqual(assign_legacy_scope(self.db,1,'2','s1'),0)
    def test_assignment_collision(self):
        migrate_imported_results(self.db);self.db.execute('INSERT INTO imported_match_results VALUES(?,?,?,?,?,?,?)',(1,'s1','2','s1::a','s1::b',5,'2026-02-01'));self.db.commit()
        with self.assertRaises(sqlite3.IntegrityError):assign_legacy_scope(self.db,1,'2','s1')
        self.assertTrue(unresolved_match(self.db,1,'2'));self.assertEqual(self.db.execute('SELECT COUNT(*) FROM imported_match_results').fetchone()[0],4)
