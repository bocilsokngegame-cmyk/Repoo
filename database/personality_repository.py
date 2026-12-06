from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from database.database import DatabaseManager


class PersonalityRepositoryProtocol(Protocol):
    async def get_custom_personality(self, owner_id: int) -> str | None: ...
    async def set_custom_personality(self, owner_id: int, custom_text: str) -> str: ...
    async def reset_custom_personality(self, owner_id: int) -> bool: ...


class SQLitePersonalityRepository:
    """Owner-scoped SQLite repository for Yuka-chan's custom style preferences."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    async def get_custom_personality(self, owner_id: int) -> str | None:
        async with self._db.connection.execute(
            """
            SELECT custom_text
            FROM owner_personality
            WHERE owner_id = ?;
            """,
            (owner_id,),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return str(row["custom_text"])

    async def set_custom_personality(self, owner_id: int, custom_text: str) -> str:
        now = datetime.now(UTC).isoformat()
        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO owner_personality (owner_id, custom_text, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET
                    custom_text = excluded.custom_text,
                    updated_at = excluded.updated_at;
                """,
                (owner_id, custom_text, now),
            )
        return custom_text

    async def reset_custom_personality(self, owner_id: int) -> bool:
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM owner_personality WHERE owner_id = ?;",
                (owner_id,),
            )
            return bool(cursor.rowcount and cursor.rowcount > 0)
