# Backup and recovery

+backupdata now snapshots all root SQLite databases (including the per-server reserve databases and mapping ledger), brand_names.json, noteam_state.json, and cogs/results_config.json when present. Every file is validated and listed in a SHA-256 manifest. Credentials and .env are excluded; keep those separately in secure hosting configuration. This is a per-file online snapshot, not a single cross-database point in time. For a complete consistent backup stop the bot cleanly, run `python -m cogs.storage_safety backup backups/full-backup.zip` from the project root, and copy the archive off-host.

If NOTEAM_STATE_FILE is configured to a non-default path, the online backup refuses rather than silently omit it. Preserve that separately and review the custom path before restore. Never upload private archives to GitHub or a public Discord channel.

+restoredata keeps its command name and arguments but only validates the ZIP while the bot is running. Restore deliberately requires a stopped bot to avoid stale connections and partial restores. With the bot stopped and all SQLite sidecars closed, use:

```sh
python -m cogs.storage_safety validate backups/full-backup.zip
python -m cogs.storage_safety restore backups/full-backup.zip --confirm-stopped
```

Restore refuses an archive missing any currently present persistent file. Old two-database archives can be validated but cannot silently overwrite a subset of the current bot. Existing targets are saved with checksums; staged replacements are validated; failure rolls back verified originals. The recovery folder is preserved after completion. Keep sufficient free disk space for staging and original copies.

If interrupted, do not start the bot while .restore-in-progress exists. With the process stopped, run `python -m cogs.storage_safety rollback --confirm-stopped`. If the journal is incomplete, no target replacement should have started; preserve all files and inspect the directory before manual recovery. Never remove the recovery marker to bypass a failed rollback. Restore the application revision matching the database schema, especially before or after migrations.
