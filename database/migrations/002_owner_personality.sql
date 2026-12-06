-- 002_owner_personality.sql
-- Stores owner-configured custom style/personality overrides safely in SQLite.

CREATE TABLE IF NOT EXISTS owner_personality (
    owner_id INTEGER PRIMARY KEY,
    custom_text TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
