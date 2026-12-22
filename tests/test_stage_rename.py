import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from cogs.tournaments.stage_rename import rename_stage

class StageRenameTests(unittest.TestCase):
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

if __name__=='__main__': unittest.main()
