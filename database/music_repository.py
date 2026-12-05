from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Protocol

from database.database import DatabaseManager
from music.models import GuildPlayerState, PlayerStatus, Track


class MusicRepositoryProtocol(Protocol):
    async def save_guild_state(
        self,
        state: GuildPlayerState,
        *,
        mark_interrupted: bool = False,
        max_history: int = 50,
    ) -> None: ...

    async def load_guild_state(
        self, guild_id: int, *, default_volume: int = 70
    ) -> GuildPlayerState | None: ...

    async def load_all_guild_states(
        self, *, default_volume: int = 70
    ) -> list[GuildPlayerState]: ...

    async def append_history(
        self, guild_id: int, track: Track, *, max_history: int = 50
    ) -> None: ...


class SQLiteMusicRepository:
    """Transactional per-guild persistence for music queue, settings, and bounded history.

    Never stores live voice clients, audio decoders, or temporary stream URLs.
     Interface is kept clean for straightforward PostgreSQL migration if needed.
    """

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    async def save_guild_state(
        self,
        state: GuildPlayerState,
        *,
        mark_interrupted: bool = False,
        max_history: int = 50,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        current_json = (
            json.dumps(state.current_track.to_record(), ensure_ascii=False)
            if state.current_track is not None
            else None
        )
        was_active = state.status in {
            PlayerStatus.LOADING,
            PlayerStatus.PLAYING,
            PlayerStatus.PAUSED,
            PlayerStatus.RECOVERING,
        }
        interrupted_flag = (
            1
            if (
                state.interrupted
                or (mark_interrupted and state.current_track is not None and was_active)
            )
            else 0
        )

        bounded_history = state.history[-max_history:] if max_history > 0 else []

        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO guild_music_state (
                    guild_id,
                    voice_channel_id,
                    text_channel_id,
                    current_track_json,
                    interrupted,
                    autoplay_enabled,
                    volume,
                    panel_message_id,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    voice_channel_id = excluded.voice_channel_id,
                    text_channel_id = excluded.text_channel_id,
                    current_track_json = excluded.current_track_json,
                    interrupted = excluded.interrupted,
                    autoplay_enabled = excluded.autoplay_enabled,
                    volume = excluded.volume,
                    panel_message_id = excluded.panel_message_id,
                    updated_at = excluded.updated_at;
                """,
                (
                    state.guild_id,
                    state.voice_channel_id,
                    state.text_channel_id,
                    current_json,
                    interrupted_flag,
                    1 if state.autoplay_enabled else 0,
                    max(0, min(100, state.volume)),
                    state.panel_message_id,
                    now,
                ),
            )

            await conn.execute(
                "DELETE FROM guild_music_queue WHERE guild_id = ?;",
                (state.guild_id,),
            )
            for idx, track in enumerate(state.queue):
                await conn.execute(
                    """
                    INSERT INTO guild_music_queue (guild_id, position, track_json)
                    VALUES (?, ?, ?);
                    """,
                    (
                        state.guild_id,
                        idx,
                        json.dumps(track.to_record(), ensure_ascii=False),
                    ),
                )

            await conn.execute(
                "DELETE FROM guild_music_history WHERE guild_id = ?;",
                (state.guild_id,),
            )
            for track in bounded_history:
                await conn.execute(
                    """
                    INSERT INTO guild_music_history (guild_id, track_json, played_at)
                    VALUES (?, ?, ?);
                    """,
                    (
                        state.guild_id,
                        json.dumps(track.to_record(), ensure_ascii=False),
                        now,
                    ),
                )

    async def append_history(self, guild_id: int, track: Track, *, max_history: int = 50) -> None:
        now = datetime.now(UTC).isoformat()
        track_json = json.dumps(track.to_record(), ensure_ascii=False)
        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO guild_music_state (guild_id, updated_at)
                VALUES (?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET updated_at = excluded.updated_at;
                """,
                (guild_id, now),
            )
            await conn.execute(
                """
                INSERT INTO guild_music_history (guild_id, track_json, played_at)
                VALUES (?, ?, ?);
                """,
                (guild_id, track_json, now),
            )
            await conn.execute(
                """
                DELETE FROM guild_music_history
                WHERE guild_id = ?
                  AND id NOT IN (
                      SELECT id FROM guild_music_history
                      WHERE guild_id = ?
                      ORDER BY id DESC
                      LIMIT ?
                  );
                """,
                (guild_id, guild_id, max_history),
            )

    async def load_guild_state(
        self, guild_id: int, *, default_volume: int = 70
    ) -> GuildPlayerState | None:
        conn = self._db.connection
        async with conn.execute(
            """
            SELECT guild_id, voice_channel_id, text_channel_id, current_track_json,
                   interrupted, autoplay_enabled, volume, panel_message_id, updated_at
            FROM guild_music_state
            WHERE guild_id = ?;
            """,
            (guild_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None

        async with conn.execute(
            """
            SELECT track_json FROM guild_music_queue
            WHERE guild_id = ?
            ORDER BY position ASC;
            """,
            (guild_id,),
        ) as q_cursor:
            q_rows = await q_cursor.fetchall()

        async with conn.execute(
            """
            SELECT track_json FROM guild_music_history
            WHERE guild_id = ?
            ORDER BY id ASC;
            """,
            (guild_id,),
        ) as h_cursor:
            h_rows = await h_cursor.fetchall()

        current_track: Track | None = None
        if row["current_track_json"]:
            current_track = Track.from_record(json.loads(str(row["current_track_json"])))

        queue = [Track.from_record(json.loads(str(r["track_json"]))) for r in q_rows]
        history = [Track.from_record(json.loads(str(r["track_json"]))) for r in h_rows]

        return GuildPlayerState(
            guild_id=int(row["guild_id"]),
            voice_channel_id=(
                int(row["voice_channel_id"]) if row["voice_channel_id"] is not None else None
            ),
            text_channel_id=(
                int(row["text_channel_id"]) if row["text_channel_id"] is not None else None
            ),
            current_track=current_track,
            queue=queue,
            history=history,
            status=PlayerStatus.IDLE,
            is_paused=False,
            interrupted=bool(row["interrupted"]),
            autoplay_enabled=bool(row["autoplay_enabled"]),
            volume=int(row["volume"]) if row["volume"] is not None else default_volume,
            panel_message_id=(
                int(row["panel_message_id"]) if row["panel_message_id"] is not None else None
            ),
            updated_at=str(row["updated_at"]),
        )

    async def load_all_guild_states(self, *, default_volume: int = 70) -> list[GuildPlayerState]:
        async with self._db.connection.execute(
            "SELECT guild_id FROM guild_music_state ORDER BY guild_id ASC;"
        ) as cursor:
            rows = await cursor.fetchall()

        states: list[GuildPlayerState] = []
        for row in rows:
            loaded = await self.load_guild_state(
                int(row["guild_id"]), default_volume=default_volume
            )
            if loaded is not None:
                states.append(loaded)
        return states
