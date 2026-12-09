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
