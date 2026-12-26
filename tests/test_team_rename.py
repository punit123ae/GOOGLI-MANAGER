import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path
import json
import unittest
from cogs.teams.team_rename import rename_team, RenameError
from cogs.teams.disband_roles import role_is_protected


class TeamRenameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.db = sqlite3.connect(base / 'registration.db')
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE registered_teams(id INTEGER PRIMARY KEY,guild_id INTEGER,name TEXT,name_key TEXT,status TEXT,UNIQUE(guild_id,name_key));
        INSERT INTO registered_teams VALUES(1,7,'Old Team','old team','approved');
        INSERT INTO registered_teams VALUES(2,8,'Old Team','old team','approved');
        CREATE TABLE team_role_settings(team_id INTEGER,role_id INTEGER);
        CREATE TABLE team_base_role_settings(guild_id INTEGER,role_id INTEGER);
        """)
        self.paths = {name: base / (name + '.db') for name in ('groups','points','stats','planner')}
        self.populate('groups', """
        CREATE TABLE team_groups(guild_id INTEGER,team_name_key TEXT,team_name TEXT,group_key TEXT,PRIMARY KEY(guild_id,team_name_key));
        INSERT INTO team_groups VALUES(7,'stage_1::old team','Old Team','stage_1::a');
        INSERT INTO team_groups VALUES(8,'stage_1::old team','Old Team','stage_1::a');
        CREATE TABLE team_home_stadiums(guild_id INTEGER,team_name_key TEXT,team_name TEXT,channel_id INTEGER);
        INSERT INTO team_home_stadiums VALUES(7,'old team','Old Team',123);
        CREATE TABLE generated_fixtures(id INTEGER PRIMARY KEY,guild_id INTEGER,team_one TEXT,team_two TEXT);
        INSERT INTO generated_fixtures VALUES(20,7,'Old Team','Opponent');
        """)
        self.populate('points', """
        CREATE TABLE team_points(guild_id INTEGER,team_name_key TEXT,matches_won INTEGER,PRIMARY KEY(guild_id,team_name_key));
        INSERT INTO team_points VALUES(7,'stage_1::old team',4);
        CREATE TABLE team_match_history(id INTEGER PRIMARY KEY,guild_id INTEGER,team_name_key TEXT,result TEXT);
        INSERT INTO team_match_history VALUES(11,7,'stage_1::old team','W');
        CREATE TABLE imported_match_results(guild_id INTEGER,winner_team_key TEXT,loser_team_key TEXT);
        INSERT INTO imported_match_results VALUES(7,'stage_1::old team','stage_1::opponent');
        """)
        self.populate('stats', """
        CREATE TABLE stats_imports(source_message_id INTEGER,guild_id INTEGER);
        INSERT INTO stats_imports VALUES(100,7),(101,8);
        CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);
        INSERT INTO match_teams VALUES(100,1,'Old Team'),(101,1,'Old Team');
        CREATE TABLE recorded_scores(id INTEGER PRIMARY KEY,guild_id INTEGER,competition TEXT,scope TEXT,match_key TEXT,team_a TEXT,team_b TEXT,a_runs INTEGER);
        INSERT INTO recorded_scores VALUES(30,7,'main','stage:stage_1|','stage_1::a|old team|opponent|1','Old Team','Opponent',150);
        CREATE TABLE recorded_score_log(guild_id INTEGER,competition TEXT,scope TEXT,match_key TEXT,old_json TEXT,new_json TEXT);
        INSERT INTO recorded_score_log VALUES(7,'main','stage:stage_1|','stage_1::a|old team|opponent|1',NULL,'original');
        """)
        plan = {"name":"Old Team", "teams":["Old Team","Opponent"],"stages":[{"name":"Old Team",
            "source":{"teams":["Old Team","Opponent"]},"entrants":["Old Team","Opponent"],
            "pools":[["Old Team","Opponent"]],"qualified":["Old Team"],"eliminated":["Opponent"],
            "tie_orders":{"1":["Old Team","Opponent"]},
            "fixtures":[{"id":"S1-M1","a":"Old Team","b":"Opponent","winner":"Old Team",
                         "score":{"team_a":"Old Team","team_b":"Opponent","a":[150,3,60,0]},
                         "stats":{"source":100,"teams":{"Old Team":{"runs":150},"Opponent":{"runs":100}}}}]}]}
        self.populate('planner', 'CREATE TABLE seasons(id INTEGER PRIMARY KEY,guild_id INTEGER,revision INTEGER,body TEXT);')
        with sqlite3.connect(self.paths['planner']) as conn:
            conn.execute('INSERT INTO seasons VALUES(1,7,5,?)',(json.dumps(plan),))

    def populate(self, name, sql):
        with sqlite3.connect(self.paths[name]) as conn:
            conn.executescript(sql)

    def query(self, name, sql):
        with sqlite3.connect(self.paths[name]) as conn:
            return conn.execute(sql).fetchall()

    def rename(self):
        rename_team(self.db,7,1,'Old Team','New Team',paths=self.paths)

    def test_preserves_ids_scores_and_other_servers(self):
        self.rename()
        self.assertEqual(self.db.execute("SELECT id,name FROM registered_teams ORDER BY id").fetchall(),[(1,'New Team'),(2,'Old Team')])
        self.assertEqual(self.query('groups','SELECT guild_id,team_name_key,team_name FROM team_groups ORDER BY guild_id'),[(7,'stage_1::new team','New Team'),(8,'stage_1::old team','Old Team')])
        self.assertEqual(self.query('points','SELECT team_name_key,matches_won FROM team_points'),[('stage_1::new team',4)])
        self.assertEqual(self.query('points','SELECT id,team_name_key,result FROM team_match_history'),[(11,'stage_1::new team','W')])
        self.assertEqual(self.query('stats','SELECT team_name FROM match_teams ORDER BY source_message_id'),[('New Team',),('Old Team',)])
        self.assertEqual(self.query('stats','SELECT id,match_key,team_a,a_runs FROM recorded_scores'),[(30,'stage_1::a|new team|opponent|1','New Team',150)])
        self.assertEqual(self.query('stats','SELECT match_key,new_json FROM recorded_score_log'),[('stage_1::a|new team|opponent|1','original')])
        revision, body = self.query('planner','SELECT revision,body FROM seasons')[0]
        plan = json.loads(body); stage = plan['stages'][0]; fixture = stage['fixtures'][0]
        self.assertEqual((revision,plan['name'],stage['name'],fixture['id'],fixture['winner']), (6,'Old Team','Old Team','S1-M1','New Team'))
        self.assertEqual(fixture['score']['a'],[150,3,60,0])
        self.assertEqual(stage['qualified'],['New Team'])
        self.assertEqual(fixture['stats']['teams']['New Team'],{'runs':150})
        self.assertEqual(self.db.execute('SELECT old_name,new_name FROM team_name_changes').fetchone(),('Old Team','New Team'))

    def test_collision_rolls_back_all_databases(self):
        self.populate('points',"INSERT INTO team_points VALUES(7,'stage_2::new team',1);")
        with self.assertRaises(RenameError):
            self.rename()
        self.assertEqual(self.db.execute('SELECT name FROM registered_teams WHERE id=1').fetchone(),('Old Team',))
        self.assertEqual(self.query('groups','SELECT team_name FROM team_groups WHERE guild_id=7'),[('Old Team',)])

    def test_role_protection_is_server_scoped(self):
        self.db.execute('INSERT INTO team_role_settings VALUES(2,123)')
        self.assertFalse(role_is_protected(self.db,7,123,1))
        self.db.execute("INSERT INTO registered_teams VALUES(3,7,'Other','other','approved')")
        self.db.execute('INSERT INTO team_role_settings VALUES(3,123)')
        self.assertTrue(role_is_protected(self.db,7,123,1))
        self.assertFalse(role_is_protected(self.db,7,456,1))
        self.db.execute('INSERT INTO team_base_role_settings VALUES(7,456)')
        self.assertTrue(role_is_protected(self.db,7,456,1))


class DisbandCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_exclusive_and_shared_team_roles(self):
        from types import SimpleNamespace as N
        from unittest.mock import AsyncMock
        from cogs.teams.membership import TeamCommandsB

        class Role:
            def __init__(self, role_id):
                self.id = role_id
                self.managed = False

            def is_default(self):
                return False

            def __ge__(self, other):
                return self.id >= other.id

        for shared in (False, True):
            with self.subTest(shared=shared):
                db = sqlite3.connect(":memory:")
                self.addCleanup(db.close)
                db.row_factory = sqlite3.Row
                db.executescript("""
                    CREATE TABLE registered_teams(id INTEGER,guild_id INTEGER,name TEXT,captain_id INTEGER,status TEXT);
                    INSERT INTO registered_teams VALUES(1,7,'Alpha',10,'approved');
                    CREATE TABLE team_role_settings(team_id INTEGER,role_id INTEGER);
                    INSERT INTO team_role_settings VALUES(1,5);
                    CREATE TABLE team_players(team_id INTEGER);
                    CREATE TABLE team_join_requests(team_id INTEGER);
                    CREATE TABLE team_base_role_settings(guild_id INTEGER,role_id INTEGER);
                """)
                if shared:
                    db.executescript("INSERT INTO registered_teams VALUES(2,7,'Beta',20,'approved');"
                                     "INSERT INTO team_role_settings VALUES(2,5);")
                role, other_role = Role(5), Role(6)
                member = N(id=10, roles=[role, other_role], remove_roles=AsyncMock())
                guild = N(id=7, get_role=lambda rid: role, get_member=lambda uid: member,
                          me=N(guild_permissions=N(manage_roles=True), top_role=Role(100)))
                ctx = N(guild=guild, reply=AsyncMock())
                cog = N(db=db, _command_allowed=AsyncMock(return_value=True),
                        _team=lambda *a: db.execute("SELECT * FROM registered_teams WHERE id=1").fetchone(),
                        _team_player_ids=lambda i: {10}, _sync_base_role_member=AsyncMock(),
                        bot=N(get_user=lambda uid: N(id=uid)), _dm=AsyncMock())
                await TeamCommandsB.disband_team.callback(cog, ctx, team_name="Alpha")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM registered_teams WHERE id=1").fetchone()[0], 0)
                if shared:
                    member.remove_roles.assert_not_awaited()
                else:
                    member.remove_roles.assert_awaited_once_with(role, reason="Team disbanded")
                cog._sync_base_role_member.assert_awaited_once()
