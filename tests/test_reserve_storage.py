import hashlib, sqlite3, tempfile, unittest
from pathlib import Path
from cogs.storage.reserve_storage import open_reserve_db, reserve_db_path, legacy_reserve_path, import_legacy
from contextlib import closing
class T(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)
  with closing(sqlite3.connect(legacy_reserve_path(self.root))) as db:
   db.executescript('CREATE TABLE reservations(id INTEGER PRIMARY KEY,reserving_team,opposing_team,stage_name,created_by_id,created_at); CREATE TABLE generated_schedule(reservation_id PRIMARY KEY,day_number);')
   db.executemany('INSERT INTO reservations VALUES(?,?,?,?,?,?)',[(1,'A','B','Stage 1',123,'2026-01-01'),(2,'C','D','Stage 1',456,'2026-01-02'),(3,'E','F','Stage 2',789,'2026-01-03')]);db.execute('INSERT INTO generated_schedule VALUES(1,2)');db.commit()
  self.original=legacy_reserve_path(self.root).read_bytes()
 def test_isolation(self):
  for gid in (10,20):
   with open_reserve_db(gid,self.root) as db:
    db.execute('INSERT INTO reservations(reserving_team,opposing_team,created_by_id) VALUES(?,?,?)',(str(gid),'B',1))
  with open_reserve_db(10,self.root) as db:db.execute('DELETE FROM reservations')
  with open_reserve_db(20,self.root) as db:self.assertEqual(db.execute('SELECT reserving_team FROM reservations').fetchone()[0],'20')
  self.assertEqual(legacy_reserve_path(self.root).read_bytes(),self.original)
 def test_explicit_import_and_restart(self):
  result=import_legacy({'10':[1],'20':[2]},self.root,confirmed_stopped=True);self.assertEqual(result['unresolved'],[3]);self.assertEqual(result['copied'],2)
  for gid,rid in ((10,1),(20,2)):
   with open_reserve_db(gid,self.root) as db:self.assertEqual(db.execute('SELECT id FROM reservations').fetchone()[0],rid)
  with open_reserve_db(10,self.root) as db:self.assertEqual(db.execute('SELECT day_number FROM generated_schedule').fetchone()[0],2)
  self.assertEqual(import_legacy({'10':[1]},self.root,confirmed_stopped=True)['copied'],0)
  self.assertEqual(legacy_reserve_path(self.root).read_bytes(),self.original)
  with self.assertRaises(ValueError):import_legacy({'20':[1]},self.root,confirmed_stopped=True)
 def test_collision_preserves_existing(self):
  with open_reserve_db(20,self.root) as db:db.execute('INSERT INTO reservations(id,reserving_team,opposing_team,created_by_id) VALUES(2,?,?,?)',('X','Y',1))
  with self.assertRaises(ValueError):import_legacy({'10':[1],'20':[2]},self.root,confirmed_stopped=True)
  with open_reserve_db(10,self.root) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0],0)
  with open_reserve_db(20,self.root) as db:self.assertEqual(db.execute('SELECT reserving_team FROM reservations').fetchone()[0],'X')
 def test_duplicate_and_stop_guard(self):
  with self.assertRaises(RuntimeError):import_legacy({'10':[1]},self.root)
  with self.assertRaises(ValueError):import_legacy({'10':[1],'20':[1]},self.root,confirmed_stopped=True)
if __name__=='__main__':unittest.main(verbosity=2)
