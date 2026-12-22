"""Preserve existing imported results while separating match numbers by stage."""


def migrate_imported_results(conn):
    if 'stage_scope' in {r[1] for r in conn.execute('PRAGMA table_info(imported_match_results)')}:
        return
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        columns = {r[1] for r in conn.execute('PRAGMA table_info(imported_match_results)')}
        if 'stage_scope' in columns:
            return
        conn.execute('ALTER TABLE imported_match_results RENAME TO imported_match_results_legacy_migration')
        conn.execute('''CREATE TABLE imported_match_results (
            guild_id INTEGER NOT NULL, stage_scope TEXT NOT NULL, match_no TEXT NOT NULL,
            winner_team_key TEXT NOT NULL, loser_team_key TEXT NOT NULL, imported_by INTEGER NOT NULL,
            imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(guild_id,stage_scope,match_no))''')
        conn.execute('''INSERT INTO imported_match_results
            (guild_id,stage_scope,match_no,winner_team_key,loser_team_key,imported_by,imported_at)
            SELECT guild_id,CASE WHEN instr(winner_team_key,'::')>1 AND instr(loser_team_key,'::')>1
                AND substr(winner_team_key,1,instr(winner_team_key,'::')-1)=substr(loser_team_key,1,instr(loser_team_key,'::')-1)
                THEN substr(winner_team_key,1,instr(winner_team_key,'::')-1) ELSE '' END,
                match_no,winner_team_key,loser_team_key,imported_by,imported_at
            FROM imported_match_results_legacy_migration''')
        conn.execute('DROP TABLE imported_match_results_legacy_migration')


def unresolved_match(conn, guild_id, match_no):
    return conn.execute("SELECT 1 FROM imported_match_results WHERE guild_id=? AND stage_scope='' AND match_no=?", (guild_id,match_no)).fetchone() is not None


def assign_legacy_scope(conn, guild_id, match_no, stage_scope):
    """Explicit owner-confirmed association only. Does not alter W/L or history."""
    if not stage_scope or '::' in stage_scope:
        raise ValueError('Invalid stage scope')
    with conn:
        cursor = conn.execute("UPDATE imported_match_results SET stage_scope=? WHERE guild_id=? AND match_no=? AND stage_scope=''",(stage_scope,guild_id,match_no))
    return cursor.rowcount
