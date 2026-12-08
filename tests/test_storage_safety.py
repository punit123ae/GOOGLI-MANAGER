import os, sqlite3, tempfile, unittest, zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from cogs import storage_safety as storage

class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);(self.root/'cogs').mkdir();(self.root/'backups').mkdir()
        for name in ['matches.db','auction.db','reserve_matches.db','extra.sqlite3']:
            with closing(sqlite3.connect(self.root/name)) as db:
                db.execute('CREATE TABLE sample(x)');db.execute('INSERT INTO sample VALUES (1)');db.commit()
        (self.root/'brand_names.json').write_text('{"1":"KT"}')
        (self.root/'cogs/results_config.json').write_text('{"1":2}')
        (self.root/'.env').write_text('synthetic_secret_not_for_backup')
        self.archive=self.root/'backups/test.zip'

    def value(self,name):
        with closing(sqlite3.connect(self.root/name)) as db:return db.execute('SELECT x FROM sample').fetchone()[0]

    def change(self,name,value):
        with closing(sqlite3.connect(self.root/name)) as db:db.execute('UPDATE sample SET x=?',(value,));db.commit()

    def test_full_inventory_and_manifest(self):
        names=storage.create_backup(self.root,self.archive)
        self.assertEqual(set(names),{'matches.db','auction.db','reserve_matches.db','extra.sqlite3','brand_names.json','cogs/results_config.json'})
        with zipfile.ZipFile(self.archive) as z:
            self.assertNotIn('.env',z.namelist());self.assertIn(storage.MANIFEST,z.namelist())
        self.assertEqual(set(storage.validate_backup(self.root,self.archive)),set(names))

    def test_no_overwrite(self):
        storage.create_backup(self.root,self.archive)
        with self.assertRaises(FileExistsError):storage.create_backup(self.root,self.archive)

    def test_offline_restore_preserves_recovery(self):
        storage.create_backup(self.root,self.archive);self.change('matches.db',42)
        with self.assertRaises(RuntimeError):storage.restore_offline(self.root,self.archive)
        self.assertEqual(self.value('matches.db'),42)
        storage.restore_offline(self.root,self.archive,confirmed_stopped=True)
        self.assertEqual(self.value('matches.db'),1)
        old=next(self.root.glob('restore-complete-*'))/'originals/matches.db'
        with closing(sqlite3.connect(old)) as db:self.assertEqual(db.execute('SELECT x FROM sample').fetchone()[0],42)
        self.assertFalse((self.root/storage.RECOVERY_DIR).exists())

    def test_restore_failure_rolls_back(self):
        storage.create_backup(self.root,self.archive)
        self.change('auction.db',11);self.change('matches.db',22)
        original=storage._atomic_copy
        def fail_one(src,dst):
            if 'staged' in src.parts and dst.name=='matches.db':raise OSError('synthetic failure mid-restore')
            return original(src,dst)
        with patch.object(storage,'_atomic_copy',side_effect=fail_one):
            with self.assertRaises(OSError):storage.restore_offline(self.root,self.archive,confirmed_stopped=True)
        self.assertEqual(self.value('auction.db'),11);self.assertEqual(self.value('matches.db'),22)
        self.assertTrue(list(self.root.glob('restore-rolled-back-*')))

    def test_reject_unexpected_archive_path(self):
        with zipfile.ZipFile(self.archive,'w') as z:z.writestr('../bad.db',b'x')
        with self.assertRaises(ValueError):storage.validate_backup(self.root,self.archive)
        self.assertFalse((self.root.parent/'bad.db').exists())

    def test_legacy_archive(self):
        with zipfile.ZipFile(self.archive,'w') as z:z.write(self.root/'matches.db',arcname='matches.db')
        self.assertEqual(storage.validate_backup(self.root,self.archive),['matches.db'])

    def test_sidecar_guard(self):
        storage.create_backup(self.root,self.archive);(self.root/'matches.db-wal').touch()
        with self.assertRaises(RuntimeError):storage.restore_offline(self.root,self.archive,confirmed_stopped=True)
        self.assertEqual(self.value('matches.db'),1)


    def test_partial_restore_refused(self):
        with zipfile.ZipFile(self.archive,'w') as z:z.write(self.root/'matches.db',arcname='matches.db')
        self.change('matches.db',42)
        with self.assertRaises(ValueError):storage.restore_offline(self.root,self.archive,confirmed_stopped=True)
        self.assertEqual(self.value('matches.db'),42)

    def test_custom_noteam_config_refuses_incomplete_backup(self):
        with patch.dict(os.environ,{'NOTEAM_STATE_FILE':'other_state.json'}):
            with self.assertRaises(ValueError):storage.create_backup(self.root,self.archive)
        self.assertFalse(self.archive.exists())

if __name__=='__main__':unittest.main(verbosity=2)
