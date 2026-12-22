"""Guild-isolated reserve storage; the legacy shared database is never opened by live commands."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from cogs.shared.paths import PROJECT_ROOT

ROOT = PROJECT_ROOT
LEDGER = 'reserve_legacy_mappings.db'


def reserve_db_path(guild_id: int, root: Path = ROOT) -> Path:
    if isinstance(guild_id, bool) or not isinstance(guild_id, int) or not 0 < guild_id < 2**64:
        raise ValueError('A valid Discord guild ID is required for reserve storage')
    path = Path(root).resolve() / f'reserve_matches_{guild_id}.db'
    if path.is_symlink():
        raise ValueError('Reserve database cannot be a symlink')
    return path


def legacy_reserve_path(root: Path = ROOT) -> Path:
    return Path(root).resolve() / 'reserve_matches.db'


SCHEMA = """
CREATE TABLE IF NOT EXISTS reserve_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1), total_limit INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO reserve_settings (id, total_limit) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS reserve_stage_limits (
    stage_name TEXT PRIMARY KEY COLLATE NOCASE, total_limit INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reserving_team TEXT NOT NULL COLLATE NOCASE,
    opposing_team TEXT NOT NULL COLLATE NOCASE,
    stage_name TEXT NOT NULL DEFAULT 'Stage 1',
    created_by_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS generated_schedule (
    reservation_id INTEGER PRIMARY KEY, day_number INTEGER NOT NULL,
    FOREIGN KEY (reservation_id) REFERENCES reservations(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS schedule_state (
    id INTEGER PRIMARY KEY CHECK (id = 1), is_generated INTEGER NOT NULL DEFAULT 0,
    channel_id INTEGER, message_ids TEXT);
INSERT OR IGNORE INTO schedule_state (id,is_generated,channel_id,message_ids) VALUES (1,0,NULL,NULL);
CREATE TABLE IF NOT EXISTS reserve_stage_schedule_state (
    stage_name TEXT PRIMARY KEY COLLATE NOCASE, is_generated INTEGER NOT NULL DEFAULT 0,
    channel_id INTEGER, message_ids TEXT);
INSERT OR IGNORE INTO reserve_stage_schedule_state (stage_name) VALUES ('Stage 1');
"""


def _init_schema(conn):
    version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version == 1:
        return
    if version != 0:
        raise RuntimeError('Unsupported reserve schema version')
    # DDL and schema version are committed together; interrupted creation is repeatable.
    conn.executescript('BEGIN IMMEDIATE;\n' + SCHEMA + '\nPRAGMA user_version=1;\nCOMMIT;')


@contextmanager
def open_reserve_db(guild_id: int, root: Path = ROOT):
    path = reserve_db_path(guild_id, root)
    with closing(sqlite3.connect(path, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        _init_schema(conn)
        with conn:
            yield conn


def _digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def read_legacy(root=ROOT):
    path = legacy_reserve_path(root)
    if not path.is_file() or path.is_symlink():
        raise ValueError('Legacy reserve database is missing or is a symlink')
    if any(Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal')):
        raise RuntimeError('Stop the bot cleanly before reading the legacy database')
    digest = _digest(path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as conn:
        if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('Legacy reserve database failed integrity check')
        cols = {r[1] for r in conn.execute('PRAGMA table_info(reservations)')}
        stage = 'stage_name' if 'stage_name' in cols else "'Stage 1'"
        rows = {r[0]: tuple(r) for r in conn.execute(
            f'SELECT id,reserving_team,opposing_team,{stage},created_by_id,created_at FROM reservations ORDER BY id')}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        days = dict(conn.execute('SELECT reservation_id,day_number FROM generated_schedule')) if 'generated_schedule' in tables else {}
    if digest != _digest(path):
        raise RuntimeError('Legacy database changed while reading')
    return digest, rows, days


def import_legacy(mapping, root=ROOT, *, confirmed_stopped=False):
    """Copy only explicitly assigned IDs; legacy DB stays byte-for-byte intact.

    Mapping: JSON object of guild ID strings to arrays of legacy reservation IDs.
    Existing target-ID collisions are rejected, never overwritten. The ledger makes
    interrupted imports repeatable and prevents one legacy ID being assigned twice.
    """
    if not confirmed_stopped:
        raise RuntimeError('Explicit confirmation that the bot is stopped is required')
    root = Path(root).resolve()
    digest, rows, days = read_legacy(root)
    if not isinstance(mapping, dict):
        raise ValueError('Mapping must be a JSON object')
    assignments = {}
    for key, ids in mapping.items():
        if not isinstance(key, str) or not key.isdecimal() or str(int(key)) != key or not isinstance(ids, list):
            raise ValueError('Map canonical guild ID strings to arrays of reservation IDs')
        gid = int(key)
        reserve_db_path(gid, root)
        for rid in ids:
            if type(rid) is not int or rid not in rows or rid in assignments:
                raise ValueError('Unknown or duplicate legacy reservation ID')
            assignments[rid] = gid
    ledger = root / LEDGER
    if ledger.is_symlink():
        raise ValueError('Mapping ledger cannot be a symlink')
    with closing(sqlite3.connect(ledger, timeout=10)) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS mapping_meta (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS imported_reserves (legacy_id INTEGER PRIMARY KEY, guild_id TEXT NOT NULL)')
        prior = conn.execute('SELECT digest FROM mapping_meta WHERE id=1').fetchone()
        if prior and prior[0] != digest:
            raise RuntimeError('Legacy database differs from the previously reviewed source')
        conn.execute('INSERT OR IGNORE INTO mapping_meta VALUES(1,?)', (digest,))
        conn.commit()
        existing = {rid:int(gid) for rid,gid in conn.execute('SELECT legacy_id,guild_id FROM imported_reserves')}
        if any(rid in existing and existing[rid] != gid for rid,gid in assignments.items()):
            raise ValueError('A legacy reservation is already assigned to a different server')
        pending = {rid:gid for rid,gid in assignments.items() if rid not in existing}
        # Prepare and check all target schemas and IDs before importing records.
        for gid in sorted(set(pending.values())):
            with open_reserve_db(gid, root) as dst:
                for rid in (r for r,g in pending.items() if g == gid):
                    if dst.execute('SELECT 1 FROM reservations WHERE id=?',(rid,)).fetchone():
                        raise ValueError(f'Reservation ID collision in server {gid}: {rid}; no records overwritten')
        copied = 0
        for gid in sorted(set(pending.values())):
            path = reserve_db_path(gid, root)
            conn.execute('ATTACH DATABASE ? AS target', (str(path),))
            try:
                for schema in ('main','target'):
                    if conn.execute(f'PRAGMA {schema}.journal_mode').fetchone()[0].lower() not in ('delete','truncate','persist'):
                        raise RuntimeError('Offline import requires rollback journal mode')
                    conn.execute(f'PRAGMA {schema}.synchronous=FULL')
                conn.execute('BEGIN IMMEDIATE')
                for rid,g in pending.items():
                    if g != gid:
                        continue
                    conn.execute('INSERT INTO target.reservations(id,reserving_team,opposing_team,stage_name,created_by_id,created_at) VALUES(?,?,?,?,?,?)', rows[rid])
                    if rid in days:
                        conn.execute('INSERT INTO target.generated_schedule VALUES(?,?)',(rid,days[rid]))
                    conn.execute('INSERT INTO imported_reserves VALUES(?,?)',(rid,str(gid)))
                    copied += 1
                conn.commit()
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.execute('DETACH DATABASE target')
        return {'copied':copied,'previously_mapped':len(existing),'unresolved':sorted(set(rows)-set(existing)-set(pending))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['inspect','import'])
    parser.add_argument('--root',type=Path,default=ROOT)
    parser.add_argument('--mapping',type=Path)
    parser.add_argument('--confirm-stopped',action='store_true')
    args=parser.parse_args()
    if args.operation=='inspect':
        _,rows,days=read_legacy(args.root)
        for rid,row in rows.items():
            print(json.dumps({'id':rid,'host':row[1],'opponent':row[2],'stage':row[3],'day':days.get(rid)}))
    else:
        if not args.mapping:
            parser.error('--mapping is required')
        print(json.dumps(import_legacy(json.loads(args.mapping.read_text(encoding='utf-8')),args.root,confirmed_stopped=args.confirm_stopped)))


if __name__=='__main__':
    main()
