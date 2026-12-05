-- 001_initial.sql
-- Initial schema for per-guild music persistence and owner-only AI memories.

CREATE TABLE IF NOT EXISTS guild_music_state (
    guild_id INTEGER PRIMARY KEY,
    voice_channel_id INTEGER,
    text_channel_id INTEGER,
    current_track_json TEXT,
    interrupted INTEGER NOT NULL DEFAULT 0,
    autoplay_enabled INTEGER NOT NULL DEFAULT 0,
    volume INTEGER NOT NULL DEFAULT 70 CHECK (volume >= 0 AND volume <= 100),
    panel_message_id INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS guild_music_queue (
    guild_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    track_json TEXT NOT NULL,
    PRIMARY KEY (guild_id, position),
    FOREIGN KEY (guild_id) REFERENCES guild_music_state(guild_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guild_music_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    track_json TEXT NOT NULL,
    played_at TEXT NOT NULL,
    FOREIGN KEY (guild_id) REFERENCES guild_music_state(guild_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_guild_music_history_guild
    ON guild_music_history(guild_id, id DESC);

CREATE TABLE IF NOT EXISTS owner_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_owner_memories_owner
    ON owner_memories(owner_id, id ASC);
