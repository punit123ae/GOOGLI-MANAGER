"""Rename a registered cricket team and its name-keyed cricket records atomically."""
from pathlib import Path
import json
import sqlite3
import time


class RenameError(ValueError):
    pass


def norm(value):
    return " ".join(str(value).split()).casefold()


def database_path(connection):
    """Return the actual main DB file; never create an empty substitute."""
    for _, name, path in connection.execute("PRAGMA database_list"):
        if name == "main" and path:
            return path
    return None


def rename_plan(plan, old_key, new_key, new_name):
    """Change labels only: fixture IDs, advance routes, results and totals stay put."""
    if any(norm(t) == new_key for t in plan["teams"]):
        raise RenameError("The new name already exists in tournament history.")
    if not any(norm(t) == old_key for t in plan["teams"]):
        return False

    def name(value):
        return new_name if isinstance(value, str) and norm(value) == old_key else value

    def names(values):
        return None if values is None else [name(v) for v in values]

    plan["teams"] = names(plan["teams"])
    for stage in plan["stages"]:
        if isinstance(stage.get("source"), dict):
            stage["source"]["teams"] = names(stage["source"]["teams"])
        for field in ("entrants", "qualified", "eliminated", "bye_teams"):
            if field in stage:
                stage[field] = names(stage[field])
        stage["pools"] = [names(pool) for pool in stage.get("pools", [])]
        stage["tie_orders"] = {key: names(order) for key, order in stage.get("tie_orders", {}).items()}
        for f in stage.get("fixtures", []):
            for field in ("a", "b", "winner"):
                f[field] = name(f.get(field))
            if f.get("score"):
                for field in ("team_a", "team_b"):
                    f["score"][field] = name(f["score"][field])
            if f.get("stats"):
                f["stats"]["teams"] = {name(k): v for k, v in f["stats"]["teams"].items()}
    return True


def rename_team(db, guild_id, team_id, old_name, new_name, *, paths):
    """Rekey named cricket records without touching numerical stats or score audit payloads.

    paths: explicit on-disk cricket databases (groups, points, stats, planner).
    Refuse an unsafe multi-database commit or name collision instead of merging histories.
    """
    old_key, new_key = norm(old_name), norm(new_name)
    if not old_key or not new_key or old_key == new_key or any(
            sep in val for val in (old_name, new_name) for sep in ("::", "|")):
        raise RenameError("Choose a different team name without :: or |.")
    if db.in_transaction:
        raise RenameError("Team storage is busy. Try again.")

    attached = []
    try:
        for schema in ("groups", "points", "stats", "planner"):
            path = paths.get(schema)
            if path and Path(path).is_file():
                db.execute(f"ATTACH DATABASE ? AS {schema}", (str(Path(path).resolve()),))
                attached.append(schema)
        if attached:
            if not database_path(db):
                raise RenameError("Team storage cannot safely update multiple databases.")
            for schema in ("main", *attached):
                mode = db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0].lower()
                if mode not in ("delete", "truncate", "persist"):
                    raise RenameError("Team storage must use rollback journaling for a safe rename.")
                db.execute(f"PRAGMA {schema}.synchronous=FULL")
        db.create_function("team_rename_norm", 1, norm)
        db.create_function("team_rename_tail", 1, lambda key: norm(str(key).rsplit("::", 1)[-1]))
        db.create_function("team_rename_key", 1, lambda key: (
            str(key).rsplit("::", 1)[0] + "::" + new_key if "::" in str(key) else new_key))
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT name_key FROM registered_teams WHERE guild_id=? AND id=? AND status='approved'",
                             (guild_id, team_id)).fetchone()
        if not current or current[0] != old_key:
            raise RenameError("The team changed. Run the command again.")
        if db.execute("SELECT 1 FROM registered_teams WHERE guild_id=? AND name_key=? AND id<>?",
                      (guild_id, new_key, team_id)).fetchone():
            raise RenameError("That team name is taken.")

        def table(schema, name):
            return schema in attached and db.execute(
                f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()

        def migrate(schema, tbl, col, *, key=False, scope="guild_id=?", params=None):
            if not table(schema, tbl):
                return
            params = (guild_id,) if params is None else params
            full = f"{schema}.{tbl}"
            fn = "team_rename_tail" if key else "team_rename_norm"
            where = f"{scope} AND {fn}({col})=?"
            if db.execute(f"SELECT 1 FROM {full} WHERE {where} LIMIT 1", (*params, new_key)).fetchone():
                raise RenameError("The new name already has cricket records. Choose another name.")
            if key:
                db.execute(f"UPDATE {full} SET {col}=team_rename_key({col}) WHERE {where}", (*params, old_key))
            else:
                db.execute(f"UPDATE {full} SET {col}=? WHERE {where}", (new_name, *params, old_key))

        for tbl in ("team_groups", "team_home_stadiums"):
            migrate("groups", tbl, "team_name_key", key=True)
            migrate("groups", tbl, "team_name")
        for col in ("team_one", "team_two"):
            migrate("groups", "generated_fixtures", col)
        for tbl, col in (("team_points", "team_name_key"), ("team_match_history", "team_name_key"),
                         ("imported_match_results", "winner_team_key"), ("imported_match_results", "loser_team_key")):
            migrate("points", tbl, col, key=True)
        if table("stats", "match_teams") and table("stats", "stats_imports"):
            migrate("stats", "match_teams", "team_name",
                    scope="source_message_id IN (SELECT source_message_id FROM stats.stats_imports WHERE guild_id=?)")
        if table("stats", "recorded_scores"):
            rows = db.execute("SELECT id, competition, scope, match_key, team_a, team_b FROM stats.recorded_scores WHERE guild_id=?",
                              (guild_id,)).fetchall()
            for rid, competition, scope, key, a, b in rows:
                if new_key in (norm(a), norm(b)):
                    raise RenameError("The new name already has scorecards. Choose another name.")
                if old_key not in (norm(a), norm(b)):
                    continue
                a2, b2 = (new_name if norm(x) == old_key else x for x in (a, b))
                next_key = key
                if scope.startswith("stage:"):
                    # Legacy fixture keys encode the sorted team pair. Retain the group and occurrence.
                    occurrence = key.rsplit("|", 1)[-1]
                    old_suffix = "|" + "|".join(sorted((norm(a), norm(b)))) + "|" + occurrence
                    if not occurrence.isdigit() or not key.endswith(old_suffix):
                        raise RenameError("An older scorecard has an ambiguous match key. No data changed.")
                    next_key = key[:-len(old_suffix)] + "|" + "|".join(sorted((norm(a2), norm(b2)))) + "|" + occurrence
                db.execute("UPDATE stats.recorded_scores SET team_a=?, team_b=?, match_key=? WHERE id=?",
                           (a2, b2, next_key, rid))
                if next_key != key and table("stats", "recorded_score_log"):
                    # Preserve the original scorecard JSON and audit actor/timestamps.
                    db.execute("UPDATE stats.recorded_score_log SET match_key=? WHERE guild_id=? AND competition=? AND scope=? AND match_key=?",
                               (next_key, guild_id, competition, scope, key))
        if table("planner", "seasons"):
            for sid, body in db.execute("SELECT id, body FROM planner.seasons WHERE guild_id=?", (guild_id,)).fetchall():
                plan = json.loads(body)
                if rename_plan(plan, old_key, new_key, new_name):
                    db.execute("UPDATE planner.seasons SET body=?, revision=revision+1 WHERE guild_id=? AND id=?",
                               (json.dumps(plan, ensure_ascii=False), guild_id, sid))

        db.execute("""CREATE TABLE IF NOT EXISTS team_name_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, team_id INTEGER NOT NULL,
            old_name TEXT NOT NULL, new_name TEXT NOT NULL, changed_at REAL NOT NULL)""")
        db.execute("INSERT INTO team_name_changes (guild_id,team_id,old_name,new_name,changed_at) VALUES (?,?,?,?,?)",
                   (guild_id, team_id, old_name, new_name, time.time()))
        db.execute("UPDATE registered_teams SET name=?,name_key=? WHERE guild_id=? AND id=?",
                   (new_name, new_key, guild_id, team_id))
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        for schema in reversed(attached):
            db.execute(f"DETACH DATABASE {schema}")
        for fn in ("team_rename_norm", "team_rename_tail", "team_rename_key"):
            db.create_function(fn, 1, None)
