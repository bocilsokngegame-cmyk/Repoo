from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from database.database import DatabaseManager
from database.models import MemoryCategory, MemoryRecord


class MemoryRepositoryProtocol(Protocol):
    async def list_memories(self, owner_id: int) -> list[MemoryRecord]: ...
    async def add_memory(
        self, owner_id: int, category: MemoryCategory, content: str
    ) -> MemoryRecord: ...
    async def update_memory(
        self, owner_id: int, memory_id: int, content: str
    ) -> MemoryRecord | None: ...
    async def delete_memory(self, owner_id: int, memory_id: int) -> bool: ...
    async def clear_memories(self, owner_id: int) -> int: ...


class SQLiteMemoryRepository:
    """Owner-scoped SQLite repository for approved non-sensitive Yuka memories."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    async def list_memories(self, owner_id: int) -> list[MemoryRecord]:
        async with self._db.connection.execute(
            """
            SELECT id, owner_id, category, content, created_at, updated_at
            FROM owner_memories
            WHERE owner_id = ?
            ORDER BY id ASC;
            """,
            (owner_id,),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            MemoryRecord(
                id=int(row["id"]),
                owner_id=int(row["owner_id"]),
                category=MemoryCategory(str(row["category"])),
                content=str(row["content"]),
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
            )
            for row in rows
        ]

    async def add_memory(
        self, owner_id: int, category: MemoryCategory, content: str
    ) -> MemoryRecord:
        now = datetime.now(UTC).isoformat()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                """
                INSERT INTO owner_memories (owner_id, category, content, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?);
                """,
                (owner_id, category.value, content, now, now),
            )
            row_id = int(cursor.lastrowid or 0)
        return MemoryRecord(
            id=row_id,
            owner_id=owner_id,
            category=category,
            content=content,
            created_at=now,
            updated_at=now,
        )

    async def update_memory(
        self, owner_id: int, memory_id: int, content: str
    ) -> MemoryRecord | None:
        now = datetime.now(UTC).isoformat()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                """
                UPDATE owner_memories
                SET content = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?;
                """,
                (content, now, memory_id, owner_id),
            )
            if cursor.rowcount == 0:
                return None

        async with self._db.connection.execute(
            """
            SELECT id, owner_id, category, content, created_at, updated_at
            FROM owner_memories
            WHERE id = ? AND owner_id = ?;
            """,
            (memory_id, owner_id),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return MemoryRecord(
            id=int(row["id"]),
            owner_id=int(row["owner_id"]),
            category=MemoryCategory(str(row["category"])),
            content=str(row["content"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    async def delete_memory(self, owner_id: int, memory_id: int) -> bool:
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM owner_memories WHERE id = ? AND owner_id = ?;",
                (memory_id, owner_id),
            )
            return bool(cursor.rowcount and cursor.rowcount > 0)

    async def clear_memories(self, owner_id: int) -> int:
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM owner_memories WHERE owner_id = ?;",
                (owner_id,),
            )
            return int(cursor.rowcount or 0)
