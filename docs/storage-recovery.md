# Backup and restore (candidate)

The owner command +backupdata makes validated per-file snapshots, including the new per-guild reserve databases, known JSON configuration and all root SQLite databases. Credentials and .env are excluded. A custom NOTEAM_STATE_FILE is rejected until an explicit mapping is reviewed. A live backup is not a simultaneous cross-database point-in-time snapshot; stop the bot for that guarantee.

+restoredata now validates the archive without touching active storage. For restoration, stop the bot and verify it is stopped before running the offline helper in the project root:

    python -m cogs.storage_safety validate backups/<archive>.zip
    python -m cogs.storage_safety restore backups/<archive>.zip --confirm-stopped

Original files are retained in recovery directories. Startup refuses to run while .restore-in-progress exists. If a restore was interrupted, leave the bot stopped, inspect the journal, and use the helper's rollback operation with --confirm-stopped. Never remove the recovery marker manually. Do not delete SQLite sidecar files to bypass the guard. Keep off-host copies of verified backups. This is a candidate; no production restoration was attempted.
