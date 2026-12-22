# Points result scope migration

New imports use the active points stage and match number together. Historical rows that already carry the same explicit stage prefix on both team keys are migrated to that stage. Rows whose stage cannot be established are preserved with an empty stage scope; their points and history are not changed. An unresolved number is blocked from new imports and renumbering until verified by an owner.

Before changing anything, stop the bot and make a complete backup as described in the storage recovery guide. Inspect unresolved rows offline using SQLite: `SELECT guild_id,match_no,winner_team_key,loser_team_key,imported_at FROM imported_match_results WHERE stage_scope='';`. Establish the correct existing stage from original scorecards and fixtures, not from the match number alone. Use `cogs.standings.result_scope.assign_legacy_scope(conn, guild_id, match_no, stage_scope)` with a connection to points_table.db, after verifying the target stage and team keys in groups.db. It changes only the row's scope; collisions abort. Do not guess or change W/L totals to bypass the guard.

There is no separate season ID in the existing schema. Use distinct stage names for different seasons; reusing exactly the same stage identity is not a season archive.


## New seasons

Use `+createnewstage Season 2 | Group Stage` to register a uniquely scoped stage named `Season 2 / Group Stage`. Select that exact stage with `+pointsstage Season 2 / Group Stage` before importing results. Other stage commands use the displayed qualified name (quote it for commands with multiple positional arguments). A later season may have the same stage label and match numbers because its full qualified stage key is distinct. Existing names and historical results are not renamed automatically. This is a stage-key namespace, not a separate automatic season selector; never reuse an old full stage key as a new season. Corrections refuse to remove an unrelated match history row when the original numbered row is missing.
