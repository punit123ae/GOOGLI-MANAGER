-- Additive; no original snapshots or sessions are deleted.
CREATE TABLE IF NOT EXISTS secure_sessions (
 token_hash TEXT PRIMARY KEY,
 user_json TEXT NOT NULL,
 token_cipher TEXT NOT NULL,
 expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS secure_sessions_expires ON secure_sessions(expires);
CREATE TABLE IF NOT EXISTS web_rate (
 bucket TEXT PRIMARY KEY,
 n INTEGER NOT NULL,
 expires INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS web_rate_expires ON web_rate(expires);
-- Run once before deploying the admin update; additive and safe to repeat.
CREATE TABLE IF NOT EXISTS web_activity (
 minute INTEGER NOT NULL,
 route TEXT NOT NULL,
 status INTEGER NOT NULL,
 n INTEGER NOT NULL DEFAULT 1,
 last_seen INTEGER NOT NULL,
 PRIMARY KEY(minute, route, status)
);
CREATE TABLE IF NOT EXISTS web_access_policy (
 guild_id TEXT PRIMARY KEY,
 enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
 extra_roles TEXT NOT NULL,
 mask INTEGER NOT NULL CHECK(mask IN (0,1)),
 updated INTEGER NOT NULL
);
-- Apply once before V13. Additive, idempotent, preserves snapshots and sessions.
CREATE TABLE IF NOT EXISTS web_guild_config (
 guild_id TEXT PRIMARY KEY, maintenance INTEGER NOT NULL DEFAULT 0 CHECK(maintenance IN (0,1)),
 features TEXT NOT NULL DEFAULT '{}', announcement TEXT NOT NULL DEFAULT '',
 brand TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '', updated INTEGER NOT NULL,
 actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS web_preferences (
 guild_id TEXT NOT NULL, user_key TEXT NOT NULL, value TEXT NOT NULL, updated INTEGER NOT NULL,
 PRIMARY KEY(guild_id,user_key)
);
CREATE TABLE IF NOT EXISTS web_feedback (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, body TEXT NOT NULL,
 kind TEXT NOT NULL, created INTEGER NOT NULL, resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1))
);
CREATE INDEX IF NOT EXISTS web_feedback_scope ON web_feedback(guild_id,created);
CREATE TABLE IF NOT EXISTS web_sync_history (
 guild_id TEXT NOT NULL, updated INTEGER NOT NULL, bytes INTEGER NOT NULL,
 PRIMARY KEY(guild_id,updated)
);
CREATE INDEX IF NOT EXISTS web_sync_history_time ON web_sync_history(updated);
CREATE TABLE IF NOT EXISTS web_admin_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, actor TEXT NOT NULL,
 action TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS web_admin_audit_time ON web_admin_audit(created);
CREATE TRIGGER IF NOT EXISTS web_config_insert_audit AFTER INSERT ON web_guild_config
BEGIN INSERT INTO web_admin_audit(guild_id,actor,action,created) VALUES(NEW.guild_id,NEW.actor,'workspace configuration',NEW.updated); END;
CREATE TRIGGER IF NOT EXISTS web_config_update_audit AFTER UPDATE ON web_guild_config
BEGIN INSERT INTO web_admin_audit(guild_id,actor,action,created) VALUES(NEW.guild_id,NEW.actor,'workspace configuration',NEW.updated); END;
