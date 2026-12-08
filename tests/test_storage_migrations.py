import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from cogs.reserve_storage import reserve_db_path, legacy_reserve_path
from cogs.stage_rename import rename_stage


class ReserveTests(unittest.TestCase):
    def test_isolation_and_legacy_preservation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            legacy = legacy_reserve_path(root)
            legacy.write_bytes(b"legacy must not be touched")
            for guild in (100, 200):
                with closing(sqlite3.connect(reserve_db_path(guild, root))) as db:
                    db.execute("CREATE TABLE reservations(id INTEGER PRIMARY KEY, stage TEXT, team TEXT)")
                    db.execute("INSERT INTO reservations VALUES (1, 'Stage 1', ?)", (str(guild),))
                    db.commit()
            with closing(sqlite3.connect(reserve_db_path(100, root))) as db:
                db.execute("DELETE FROM reservations")
                db.commit()
            with closing(sqlite3.connect(reserve_db_path(200, root))) as db:
                self.assertEqual(db.execute("SELECT * FROM reservations").fetchall(), [(1, 'Stage 1', '200')])
            self.assertEqual(legacy.read_bytes(), b"legacy must not be touched")

    def test_invalid_ids(self):
        for value in (None, True, 0, -1, '100', '../../other', 2**64):
            with self.subTest(value=value), self.assertRaises(ValueError):
                reserve_db_path(value)

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'reserve_matches_100.db').symlink_to(legacy_reserve_path(root))
            with self.assertRaises(ValueError):
                reserve_db_path(100, root)


class StageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.groups = sqlite3.connect(self.root/'groups.db')
        self.addCleanup(self.groups.close)
        self.groups.executescript('''CREATE TABLE tournament_stages(guild_id,stage_key,stage_name,PRIMARY KEY(guild_id,stage_key));
        CREATE TABLE stage_formats(guild_id,stage_key);
        CREATE TABLE group_styles(guild_id,group_key);
        CREATE TABLE team_groups(guild_id,team_name_key,group_key);
        CREATE TABLE generated_fixtures(guild_id,group_key);
        INSERT INTO tournament_stages VALUES(1,'old','Old'),(2,'old','Old');
        INSERT INTO group_styles VALUES(1,'old::a'),(2,'old::a');
        INSERT INTO team_groups VALUES(1,'old::team','old::a');
        INSERT INTO generated_fixtures VALUES(1,'old::a');
        INSERT INTO stage_formats VALUES(1,'old');''')
        with closing(sqlite3.connect(self.root/'points.db')) as db:
            db.executescript('''CREATE TABLE team_points(guild_id,team_name_key);
            CREATE TABLE team_match_history(guild_id,team_name_key);
            CREATE TABLE imported_match_results(guild_id,winner_team_key,loser_team_key);
            CREATE TABLE points_settings(guild_id,stage_key);
            INSERT INTO team_points VALUES(1,'old::team'),(2,'old::team');
            INSERT INTO team_match_history VALUES(1,'old::team');
            INSERT INTO imported_match_results VALUES(1,'old::team','old::other');
            INSERT INTO points_settings VALUES(1,'old');''')
        with closing(sqlite3.connect(self.root/'reserve.db')) as db:
            db.executescript('''CREATE TABLE reservations(stage_name);
            CREATE TABLE reserve_stage_schedule_state(stage_name);
            CREATE TABLE reserve_stage_limits(stage_name PRIMARY KEY);
            INSERT INTO reservations VALUES('Old');
            INSERT INTO reserve_stage_limits VALUES('Old');''')

    def apply(self):
        rename_stage(self.groups,1,'old','Old','new','New',self.root/'points.db',self.root/'reserve.db')

    def test_all_databases(self):
        self.apply()
        self.assertEqual(self.groups.execute('SELECT guild_id,stage_key FROM tournament_stages ORDER BY guild_id').fetchall(),[(1,'new'),(2,'old')])
        with closing(sqlite3.connect(self.root/'points.db')) as db:
            self.assertEqual(db.execute('SELECT * FROM team_points ORDER BY guild_id').fetchall(),[(1,'new::team'),(2,'old::team')])
            self.assertEqual(db.execute('SELECT * FROM imported_match_results').fetchall(),[(1,'new::team','new::other')])
        with closing(sqlite3.connect(self.root/'reserve.db')) as db:
            self.assertEqual(db.execute('SELECT * FROM reserve_stage_limits').fetchall(),[('New',)])

    def test_collision_rolls_back_every_database(self):
        with closing(sqlite3.connect(self.root/'reserve.db')) as db:
            db.execute("INSERT INTO reserve_stage_limits VALUES('New')"); db.commit()
        with self.assertRaises(sqlite3.IntegrityError): self.apply()
        self.assertEqual(self.groups.execute('SELECT stage_key FROM tournament_stages WHERE guild_id=1').fetchone()[0],'old')
        with closing(sqlite3.connect(self.root/'points.db')) as db:
            self.assertEqual(db.execute('SELECT stage_key FROM points_settings').fetchone()[0],'old')
        with closing(sqlite3.connect(self.root/'reserve.db')) as db:
            self.assertEqual(db.execute('SELECT stage_name FROM reservations').fetchone()[0],'Old')

    def test_wal_refused_before_changes(self):
        with closing(sqlite3.connect(self.root/'points.db')) as db:
            db.execute('PRAGMA journal_mode=WAL')
        with self.assertRaises(RuntimeError): self.apply()
        self.assertEqual(self.groups.execute('SELECT stage_key FROM tournament_stages WHERE guild_id=1').fetchone()[0],'old')
