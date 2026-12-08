# Points result scope migration

New imports use the active points stage and match number together. Historical rows that already carry the same explicit stage prefix on both team keys are migrated to that stage. Rows whose stage cannot be established are preserved with an empty stage scope; their points and history are not changed. An unresolved number is blocked from new imports and renumbering until verified by an owner.

Before changing anything, stop the bot and make a complete backup as described in the storage recovery guide. Inspect unresolved rows offline using SQLite: `SELECT guild_id,match_no,winner_team_key,loser_team_key,imported_at FROM imported_match_results WHERE stage_scope='';`. Establish the correct existing stage from original scorecards and fixtures, not from the match number alone. Use `cogs.result_scope.assign_legacy_scope(conn, guild_id, match_no, stage_scope)` with a connection to points_table.db, after verifying the target stage and team keys in groups.db. It changes only the row's scope; collisions abort. Do not guess or change W/L totals to bypass the guard.

There is no separate season ID in the existing schema. Use distinct stage names for different seasons; reusing exactly the same stage identity is not a season archive.
