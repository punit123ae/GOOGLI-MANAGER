"""SQLite adapter fixture tests. Run on bot checkout with actual cogs.statistics.stats if available.
For the standalone website source bundle, use independent known-value formula fixtures.
Never read a production database or start Discord.
"""
import hashlib, hmac, importlib.util, json, sqlite3, sys, tempfile, types, unittest
from pathlib import Path
from contextlib import closing
ROOT=Path(__file__).resolve().parents[1]; CODE=ROOT/'bot'/'cogs' if (ROOT/'bot'/'cogs').exists() else ROOT/'cogs'
# Dependency-free test-only harness for source bundle. In repository CI import real formulas.
BUNDLE=not (Path(__file__).resolve().parents[1]/'cogs/statistics/stats.py').exists()
if BUNDLE:
    package=types.ModuleType('cogs'); package.__path__=[str(CODE)]; sys.modules['cogs']=package
    stats=types.ModuleType('cogs.statistics.stats')
    def totals(rs): return {'runs':sum(r['runs'] for r in rs)}
    def fantasy(rs,t=None):
        bp=0; wp=0; nb=sum(r['balls_bowled'] for r in rs); nw=sum(r['wickets'] for r in rs);penalty=1 if nw==0 and nb>5 else .5
        for r in rs:
            if r['runs'] or r['balls_faced']:bp+=r['runs']-.1*r['balls_faced']+(30 if r['runs']>=100 else 15 if r['runs']>=50 else 0)-(15 if not r['runs'] and not r['not_out'] else 0)
            if r['balls_bowled']:wp+=r['wickets']*18-r['runs_conceded']*penalty-.1*r['balls_bowled']+(30 if r['wickets']>=9 else 20 if r['wickets']>=7 else 15 if r['wickets']>=5 else 6 if r['wickets']>=3 else 0)
        return bp,wp,bp+wp
    stats.totals=totals; stats.fantasy_raw_points=fantasy; sys.modules['cogs.statistics.stats']=stats
    # WebsiteSync definition imports discord.py. Stub the decorators only; actual data functions are tested.
    d=types.ModuleType('discord');ex=types.ModuleType('discord.ext');ex.commands=types.SimpleNamespace(Cog=object)
    def loop(**kw):
        def deco(fn):fn.before_loop=lambda f:f;return fn
        return deco
    ex.tasks=types.SimpleNamespace(loop=loop);d.ext=ex;sys.modules['discord']=d;sys.modules['discord.ext']=ex
else:
    sys.path.insert(0,str(ROOT))
from cogs.integrations import website_data as wd, website_sync as ws
class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.addCleanup(self.temp.cleanup)
        with closing(sqlite3.connect(self.root/'matches.db')) as db:
            db.executescript('''CREATE TABLE stats_imports(source_message_id INTEGER,guild_id INTEGER,competition TEXT,imported_at REAL);
            CREATE TABLE player_match_stats(source_message_id INTEGER,user_id INTEGER,runs INTEGER,balls_faced INTEGER,wickets INTEGER,balls_bowled INTEGER,runs_conceded INTEGER,not_out INTEGER);
            CREATE TABLE player_match_fielding(source_message_id INTEGER,user_id INTEGER,catches_taken INTEGER,catches_dropped INTEGER);
            CREATE TABLE match_teams(source_message_id INTEGER,user_id INTEGER,team_name TEXT);
            CREATE TABLE competition_catalog(guild_id INTEGER,storage_key TEXT,label TEXT,archived INTEGER);
            CREATE TABLE matches(id TEXT,guild_id INTEGER,team_a_id INTEGER,team_b_id INTEGER,status TEXT,start_time REAL);
            CREATE TABLE qualify_settings(guild_id INTEGER,spots INTEGER);
            CREATE TABLE fielding_stats(guild_id INTEGER,user_id INTEGER,catches_caught INTEGER,catches_dropped INTEGER);
            INSERT INTO stats_imports VALUES(1,100,'MAIN TOURNAMENT',1700000000),(2,100,'MAIN TOURNAMENT',1700000100),(3,100,'OLD',1700000200),(4,200,'MAIN TOURNAMENT',1700000300);
            INSERT INTO player_match_stats VALUES(1,9,50,10,0,6,12,1),(2,9,0,1,3,6,10,0),(3,9,100,30,0,0,0,1),(4,9,999,9,0,0,0,1);
            INSERT INTO player_match_fielding VALUES(1,9,1,0),(2,9,0,1),(3,9,2,0),(4,9,999,0);
            INSERT INTO fielding_stats VALUES(100,9,3,1),(200,9,999,0);
            INSERT INTO match_teams VALUES(1,9,'Falcons'),(2,9,'Falcons'),(4,9,'PRIVATE');
            INSERT INTO competition_catalog VALUES(100,'MAIN TOURNAMENT','Main',0),(100,'OLD','Old',1),(200,'MAIN TOURNAMENT','PRIVATE',0);
            INSERT INTO matches VALUES('m1',100,1,2,'scheduled',1700000000),('m2',200,3,4,'PRIVATE',1700000000);
            INSERT INTO qualify_settings VALUES(100,1);''')
        with closing(sqlite3.connect(self.root/'team_registration.db')) as db:db.executescript('''CREATE TABLE registered_teams(id INTEGER,guild_id INTEGER,name TEXT,captain_id INTEGER,vice_captain_id INTEGER,status TEXT);CREATE TABLE team_players(team_id INTEGER,user_id INTEGER);CREATE TABLE player_team_transfers(id INTEGER,guild_id INTEGER,user_id INTEGER,old_team_name TEXT,new_team_name TEXT,transferred_at TEXT);INSERT INTO registered_teams VALUES(1,100,'Falcons',9,NULL,'approved'),(2,200,'PRIVATE',9,NULL,'approved');INSERT INTO player_team_transfers VALUES(1,100,9,'Old club','Falcons','2025-01-01T00:00:00+00:00'),(2,200,9,'PRIVATE','PRIVATE','2025-01-01T00:00:00+00:00');''')
        with closing(sqlite3.connect(self.root/'groups_schedule.db')) as db:db.executescript('''CREATE TABLE tournament_stages(guild_id INTEGER,stage_key TEXT,stage_name TEXT,created_at INTEGER);CREATE TABLE group_styles(guild_id INTEGER,group_key TEXT,group_name TEXT,position INTEGER);CREATE TABLE team_groups(guild_id INTEGER,group_key TEXT,team_name TEXT,team_name_key TEXT);CREATE TABLE generated_fixtures(id INTEGER,guild_id INTEGER,group_key TEXT,team_one TEXT,team_two TEXT,day_no INTEGER);CREATE TABLE stage_formats(guild_id INTEGER,stage_key TEXT,matches_per_pair INTEGER);INSERT INTO tournament_stages VALUES(100,'s','Stage',0),(100,'t','Second',1),(200,'s','PRIVATE',0);INSERT INTO group_styles VALUES(100,'s::a','Group',0),(100,'t::a','Group',1),(200,'s::a','PRIVATE',0);INSERT INTO team_groups VALUES(100,'s::a','Falcons','s::falcons'),(100,'s::a','Ravens','s::ravens'),(100,'t::a','Falcons','t::falcons'),(100,'t::a','Ravens','t::ravens'),(200,'s::a','PRIVATE','s::private');INSERT INTO generated_fixtures VALUES(1,100,'s::a','Falcons','Ravens',1),(2,100,'s::a','Falcons','Ravens',2),(3,100,'t::a','Falcons','Ravens',1);''')
        with closing(sqlite3.connect(self.root/'points_table.db')) as db:db.executescript('''CREATE TABLE team_points(guild_id INTEGER,team_name_key TEXT,matches_won INTEGER,matches_lost INTEGER);CREATE TABLE team_match_history(guild_id INTEGER,team_name_key TEXT);CREATE TABLE imported_match_results(guild_id INTEGER,winner_team_key TEXT,loser_team_key TEXT,stage_scope TEXT);INSERT INTO team_points VALUES(100,'falcons',1,0),(100,'ravens',0,1),(100,'t::falcons',2,0),(100,'t::ravens',0,2),(200,'s::falcons',99,0);INSERT INTO imported_match_results VALUES(100,'falcons','ravens',''),(200,'falcons','ravens','');''')
        with closing(sqlite3.connect(self.root/'auction.db')) as db:db.executescript('''CREATE TABLE auctions(id INTEGER,guild_id INTEGER,name TEXT);CREATE TABLE auction_teams(id INTEGER,auction_id INTEGER,guild_id INTEGER,name TEXT);CREATE TABLE auction_players(id INTEGER,auction_id INTEGER,team_id INTEGER,name TEXT,status TEXT);INSERT INTO auctions VALUES(1,100,'Draft'),(2,200,'PRIVATE');INSERT INTO auction_teams VALUES(1,1,100,'Falcons'),(2,2,200,'PRIVATE');INSERT INTO auction_players VALUES(1,1,1,'Player','sold'),(2,2,2,'PRIVATE','sold');''')
    def pid(self,u):return ws.private_player_id('a'*40,100,u)
    def base(self,archived=False):
        d=ws.extract(self.root,100,archived)
        for p in d['players']:p['id']=self.pid(p['id'])
        return d
    def test_extract_scope_and_archive(self):
        a=self.base();self.assertEqual(len(a['players']),1);self.assertEqual(a['players'][0]['runs'],50);self.assertEqual(a['players'][0]['catches'],3);self.assertEqual(a['players'][0]['trend'],[50,0]);self.assertEqual(len(a['teams']),1);self.assertEqual(len(a['matches']),1);self.assertNotIn('PRIVATE',json.dumps(a));self.assertEqual(len(self.base(True)['players']),2);self.assertTrue(self.base(True)['competitions'][1]['archived'])
    def test_real_scoring_and_history(self):
        ratings,reports=wd.score_rows(self.root,100,{'MAIN TOURNAMENT'},self.pid);r=ratings[0];self.assertEqual(r['player'],self.pid(9));self.assertEqual(r['bat_fantasy'],48.9);self.assertEqual(r['bowl_fantasy'],47.8);self.assertEqual(r['fantasy'],101.7);self.assertEqual(r['best_runs'],50);self.assertEqual(r['best_wickets'],3);self.assertEqual(r['fifties'],1);self.assertEqual(len(reports),2);self.assertNotEqual(sum(m['rows'][0][-1] for m in reports),r['fantasy']);self.assertTrue(all(m['rows'][0][1]=='Falcons' for m in reports))
    def test_rating_uses_the_shared_engine_and_competition_setting(self):
        from cogs.statistics.player_ratings import rate_player
        with closing(wd.db_open(self.root / "matches.db")) as db:
            rows = db.execute("SELECT * FROM player_match_stats WHERE source_message_id IN (1, 2)").fetchall()
        for enabled in (True, False):
            with closing(sqlite3.connect(self.root / "matches.db")) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS competition_settings(guild_id, competition, fielding_enabled)")
                db.execute("DELETE FROM competition_settings")
                db.execute("INSERT INTO competition_settings VALUES(100,'MAIN TOURNAMENT',?)", (enabled,))
            ratings, _ = wd.score_rows(self.root, 100, {"MAIN TOURNAMENT"}, self.pid)
            expected = rate_player(rows, 3, 1, fielding_enabled=enabled)
            self.assertEqual(tuple(ratings[0][key] for key in ("bat", "bowl", "field", "overall", "role")),
                             (expected.batting, expected.bowling, expected.fielding, expected.overall, expected.role))
    def test_standings_stage_and_scope(self):
        a,b=wd.standings(self.root,100);self.assertEqual(a['rows'][0],['Falcons',1,0,2]);self.assertEqual(a['remaining'],[['Falcons','Ravens',2]]);self.assertEqual(b['rows'][0],['Falcons',2,0,4]);self.assertEqual(b['remaining'],[['Falcons','Ravens',1]]);self.assertEqual(a['spots'],1);self.assertNotIn('PRIVATE',json.dumps([a,b]))
    def test_transfers_auction_and_failure(self):
        self.assertEqual(wd.transfers(self.root,100,self.pid),[[self.pid(9),'Old club','Falcons',1735689600.0]]);self.assertEqual(wd.auction_archive(self.root,100),[dict(auction='Draft',team='Falcons',player='Player',status='sold')]);a=wd.enrich(self.root,100,self.pid,self.base());self.assertTrue(a['details']['available']['ratings']);self.assertFalse(a['details']['available']['tracked']);(self.root/'groups_schedule.db').unlink();self.assertTrue(wd.enrich(self.root,100,self.pid,self.base())['details']['available']['ratings'])
    def test_no_writes_and_signing(self):
        before=(self.root/'matches.db').read_bytes();wd.enrich(self.root,100,self.pid,self.base());self.assertEqual((self.root/'matches.db').read_bytes(),before);p=b'{"guild":"100"}';s=ws.signing_headers(100,'a'*40,p,1700000000);self.assertEqual(s['X-GM-Signature'],hmac.new(b'a'*40,b'100\n1700000000\n'+p,hashlib.sha256).hexdigest());self.assertNotEqual(ws.private_player_id('a'*40,100,9),ws.private_player_id('a'*40,200,9));self.assertEqual(ws.sync_keys({100,200},'a'*40,'{}'),{})
if __name__=='__main__':unittest.main(verbosity=2)
