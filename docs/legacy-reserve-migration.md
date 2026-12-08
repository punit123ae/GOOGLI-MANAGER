# Legacy reserve database — quarantine and ownership mapping

This candidate uses reserve_matches_<guild_id>.db for each Discord guild. The original reserve_matches.db is retained unchanged and is not consulted by reserve commands, numbering, group renames or automatic results.

Do not deploy this candidate before completing integration tests and backup coverage.

## Offline mapping (not automatic)
1. Stop the bot, take a verified backup of every database including reserve_matches.db, and work on copies only.
2. Export the original reservations (ID, stage, both team names, creator, date), generated_schedule, stage limits, and schedule state. Confirm each reservation's actual guild from archived tournament messages and staff records. Matching team/stage names alone are insufficient.
3. Record an explicit reservation ID to guild ID mapping reviewed by the server owners. Separately map each stage's limit and schedule metadata. Unconfirmed records remain in the original quarantined database; never assign them by default.
4. Initialize a separate empty database using that guild's reserve schema. In a transaction on an offline copy, import only reviewed records, preserving IDs and timestamps. Import schedule rows only if their reservation is mapped to that same guild; do not reuse old Discord channel/message references until verified against that guild. Preserve existing destination records; conflicting IDs require explicit reconciliation, not overwrite.
5. Validate row counts against the mapping, foreign keys, integrity_check, and fixture numbers. Verify in an isolated bot instance before replacing any live files. Keep the original database and mapping for recovery and audit.

This branch does not implement an automated legacy importer. Historical data remains quarantined until manual mapping is completed. No production storage was accessed or changed.
