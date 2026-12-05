from __future__ import annotations

import re

from core.owner_guard import OWNER_ONLY_NOTICE, OwnerAccessDeniedError, OwnerGuard
from database.memory_repository import MemoryRepositoryProtocol
from database.models import MemoryCategory, MemoryRecord

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b", re.IGNORECASE),
    re.compile(r"[\w-]{24,28}\.[\w-]{6,8}\.[\w-]{25,45}"),  # Discord token shape
    re.compile(
        r"\b(api[_\s-]?key|bot[_\s-]?token|discord[_\s-]?token|password|passwd|secret[_\s-]?key)\s*[:=]",
        re.IGNORECASE,
    ),
)

MAX_MEMORY_LENGTH = 400


class UnsafeMemoryError(ValueError):
    """Raised when memory content violates Yuka's safety/secret storage policy."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.user_message = message


class OwnerMemoryService:
    """Owner-only memory manager enforcing category & anti-secret rules."""

    def __init__(
        self,
        repository: MemoryRepositoryProtocol,
        guard: OwnerGuard,
    ) -> None:
        self._repo = repository
        self._guard = guard

    def _require_owner(self, user_id: int) -> None:
        if not self._guard.is_owner_id(user_id):
            raise OwnerAccessDeniedError(OWNER_ONLY_NOTICE)

    @staticmethod
    def validate_content(content: str) -> str:
        cleaned = content.strip()
        if not cleaned:
            raise UnsafeMemoryError("Isi memori tidak boleh kosong.")
        if len(cleaned) > MAX_MEMORY_LENGTH:
            raise UnsafeMemoryError(
                f"Isi memori terlalu panjang (maksimal {MAX_MEMORY_LENGTH} karakter)."
            )
        for pattern in _SECRET_PATTERNS:
            if pattern.search(cleaned):
                raise UnsafeMemoryError(
                    "Demi keamanan, Yuka menolak menyimpan password, token bot, API key, atau kredensial rahasia ke memori!"
                )
        return cleaned

    async def list_memories(self, *, user_id: int) -> list[MemoryRecord]:
        self._require_owner(user_id)
        return await self._repo.list_memories(self._guard.owner_id)

    async def add_memory(
        self,
        *,
        user_id: int,
        category: MemoryCategory,
        content: str,
    ) -> MemoryRecord:
        self._require_owner(user_id)
        validated = self.validate_content(content)
        return await self._repo.add_memory(self._guard.owner_id, category, validated)

    async def edit_memory(
        self,
        *,
        user_id: int,
        memory_id: int,
        content: str,
    ) -> MemoryRecord | None:
        self._require_owner(user_id)
        validated = self.validate_content(content)
        return await self._repo.update_memory(self._guard.owner_id, memory_id, validated)

    async def delete_memory(self, *, user_id: int, memory_id: int) -> bool:
        self._require_owner(user_id)
        return await self._repo.delete_memory(self._guard.owner_id, memory_id)

    async def clear_memories(self, *, user_id: int) -> int:
        self._require_owner(user_id)
        return await self._repo.clear_memories(self._guard.owner_id)
