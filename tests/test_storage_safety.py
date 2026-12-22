import os, sqlite3, tempfile, unittest, zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from cogs.storage import storage_safety as storage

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

    def test_retired_storage_is_excluded_and_purged_only_offline(self):
        for name in ('custom_image_commands.db', 'custom_embeds.db'):
            with closing(sqlite3.connect(self.root/name)) as db:
                db.execute('CREATE TABLE sample(x)'); db.commit()
        (self.root/'noteam_state.json').write_text('{}')
        (self.root/'custom_embeds.db-wal').touch()
        self.assertFalse(set(storage.inventory(self.root)) & storage.RETIRED_STORAGE)
        with self.assertRaises(RuntimeError):
            storage.purge_retired(self.root)
        self.assertTrue((self.root/'custom_embeds.db').exists())
        removed = storage.purge_retired(self.root, confirmed_stopped=True)
        self.assertEqual(set(removed), set(storage.RETIRED_STORAGE) | {'custom_embeds.db-wal'})
        self.assertEqual(self.value('matches.db'), 1)
        self.assertEqual(storage.purge_retired(self.root, confirmed_stopped=True), [])

    def test_retired_storage_does_not_follow_symlinks(self):
        (self.root/'custom_embeds.db').symlink_to(self.root/'matches.db')
        with self.assertRaises(ValueError):
            storage.purge_retired(self.root, confirmed_stopped=True)
        self.assertEqual(self.value('matches.db'), 1)

    def test_old_manifest_restores_only_active_storage(self):
        import hashlib, json
        storage.create_backup(self.root, self.archive)
        old = self.root/'backups/old.zip'
        data = b'{}'
        with zipfile.ZipFile(self.archive) as src, zipfile.ZipFile(old, 'w') as dst:
            manifest = json.loads(src.read(storage.MANIFEST))
            for name in src.namelist():
                if name != storage.MANIFEST:
                    dst.writestr(name, src.read(name))
            dst.writestr('noteam_state.json', data)
            manifest['files'].append({'path':'noteam_state.json', 'size':len(data), 'sha256':hashlib.sha256(data).hexdigest()})
            dst.writestr(storage.MANIFEST, json.dumps(manifest))
        self.assertIn('noteam_state.json', storage.validate_backup(self.root, old))
        restored = storage.restore_offline(self.root, old, confirmed_stopped=True)
        self.assertNotIn('noteam_state.json', restored)
        self.assertFalse((self.root/'noteam_state.json').exists())

if __name__=='__main__':unittest.main(verbosity=2)
