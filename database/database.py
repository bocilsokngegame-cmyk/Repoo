from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Async SQLite connection and migration manager with serialized write transactions."""

    def __init__(self, db_path: str | Path, migrations_dir: Path | None = None) -> None:
        self._db_path = Path(db_path)
        self._migrations_dir = migrations_dir or (Path(__file__).resolve().parent / "migrations")
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("DatabaseManager is not connected. Call initialize() first.")
        return self._conn

    async def initialize(self) -> None:
        if str(self._db_path) != ":memory:":
            try:
                self._db_path.parent.mkdir(parents=True, exist_ok=True)
                self._conn = await aiosqlite.connect(str(self._db_path), isolation_level=None)
            except (OSError, aiosqlite.OperationalError) as exc:
                fallback_path = Path(tempfile.gettempdir()) / "yuka-discord" / self._db_path.name
                fallback_path.parent.mkdir(parents=True, exist_ok=True)
                logger.warning(
                    "Primary database path %s is not writable (%s); falling back to %s",
                    self._db_path,
                    exc,
                    fallback_path,
                )
                self._db_path = fallback_path
                self._conn = await aiosqlite.connect(str(self._db_path), isolation_level=None)
        else:
            self._conn = await aiosqlite.connect(":memory:", isolation_level=None)

        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.execute("PRAGMA journal_mode = WAL;")
        await self._conn.execute("PRAGMA busy_timeout = 5000;")
        await self._run_migrations()

    async def _run_migrations(self) -> None:
        conn = self.connection
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )
        async with conn.execute("SELECT version FROM schema_migrations;") as cursor:
            rows = await cursor.fetchall()
            applied = {str(row["version"]) for row in rows}

        migration_files = sorted(self._migrations_dir.glob("*.sql"))
        for migration_file in migration_files:
            version = migration_file.name
            if version in applied:
                continue
            sql_script = migration_file.read_text(encoding="utf-8")
            now = datetime.now(UTC).isoformat()
            logger.info("Applying database migration: %s", version)
            async with self.transaction():
                for statement in _split_sql_statements(sql_script):
                    await conn.execute(statement)
                await conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                    (version, now),
                )

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Executes an atomic SQLite IMMEDIATE transaction serialized across coroutines."""
        conn = self.connection
        async with self._write_lock:
            await conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                await conn.execute("COMMIT;")
            except Exception:
                await conn.execute("ROLLBACK;")
                raise

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None


def _split_sql_statements(script: str) -> list[str]:
    statements: list[str] = []
    for raw in script.split(";"):
        lines = [
            line for line in raw.splitlines() if line.strip() and not line.strip().startswith("--")
        ]
        cleaned = "\n".join(lines).strip()
        if cleaned:
            statements.append(cleaned + ";")
    return statements
