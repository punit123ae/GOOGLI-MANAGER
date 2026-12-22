"""Atomic stage rename for rollback-journal SQLite databases; never guesses legacy ownership."""
from pathlib import Path


def rename_stage(conn, guild_id, old_key, old_name, new_key, new_name, points_path, reserve_path):
    if conn.in_transaction:
        raise RuntimeError('Stage rename requires a clean connection')
    if not old_key or not new_key or old_key == new_key or '::' in new_key:
        raise ValueError('Invalid stage key')
    attached = []
    try:
        for schema, path in (('pts', points_path), ('rsv', reserve_path)):
            path = Path(path)
            if path.is_file():
                conn.execute(f'ATTACH DATABASE ? AS {schema}', (str(path.resolve()),))
                attached.append(schema)
        # SQLite guarantees atomic commits across attached on-disk databases only
        # with rollback journals; refuse instead of making a risky partial change.
        for schema in ('main', *attached):
            mode = conn.execute(f'PRAGMA {schema}.journal_mode').fetchone()[0].lower()
            if mode not in ('delete', 'truncate', 'persist'):
                raise RuntimeError(f'Stage rename requires rollback journaling: {schema} uses {mode}')
            conn.execute(f'PRAGMA {schema}.synchronous=FULL')
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute('SELECT 1 FROM tournament_stages WHERE guild_id=? AND stage_key=?', (guild_id, old_key)).fetchone():
            raise ValueError('Original stage does not exist')
        if conn.execute('SELECT 1 FROM tournament_stages WHERE guild_id=? AND stage_key=?', (guild_id, new_key)).fetchone():
            raise ValueError('Destination stage already exists')
        prefix, replacement = old_key + '::', new_key + '::'
        def rewrite(table, column):
            conn.execute(f'UPDATE {table} SET {column}=? || substr({column}, ?) WHERE guild_id=? AND substr({column},1,?)=?',
                         (replacement, len(prefix)+1, guild_id, len(prefix), prefix))
        for table, column in (('group_styles','group_key'), ('team_groups','team_name_key'),
                              ('team_groups','group_key'), ('generated_fixtures','group_key')):
            rewrite(table, column)
        from cogs.tournaments.groups import ensure_stage_links
        ensure_stage_links(conn)
        conn.execute("INSERT OR IGNORE INTO legacy_stage_competitions VALUES (?, ?, NULL, ?)",
                     (guild_id, old_key, old_key))
        conn.execute("UPDATE legacy_stage_competitions SET stage_key=? WHERE guild_id=? AND stage_key=?",
                     (new_key, guild_id, old_key))
        conn.execute('UPDATE tournament_stages SET stage_key=?, stage_name=? WHERE guild_id=? AND stage_key=?', (new_key,new_name,guild_id,old_key))
        conn.execute('UPDATE stage_formats SET stage_key=? WHERE guild_id=? AND stage_key=?', (new_key,guild_id,old_key))
        if 'pts' in attached:
            for table,column in (('pts.team_points','team_name_key'), ('pts.team_match_history','team_name_key'),
                                 ('pts.imported_match_results','winner_team_key'), ('pts.imported_match_results','loser_team_key')):
                rewrite(table,column)
            conn.execute('UPDATE pts.points_settings SET stage_key=? WHERE guild_id=? AND stage_key=?', (new_key,guild_id,old_key))
            if 'stage_scope' in {row[1] for row in conn.execute('PRAGMA pts.table_info(imported_match_results)')}:
                conn.execute('UPDATE pts.imported_match_results SET stage_scope=? WHERE guild_id=? AND stage_scope=?', (new_key,guild_id,old_key))
        if 'rsv' in attached:
            for table in ('reservations','reserve_stage_schedule_state','reserve_stage_limits'):
                conn.execute(f'UPDATE rsv.{table} SET stage_name=? WHERE stage_name=? COLLATE NOCASE', (new_name, old_name))
        conn.commit()
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        for schema in reversed(attached):
            conn.execute(f'DETACH DATABASE {schema}')
