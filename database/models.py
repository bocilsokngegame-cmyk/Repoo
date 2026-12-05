from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class MemoryCategory(StrEnum):
    PREFERENCE = "preference"
    PROJECT = "project"
    STATUS = "status"
    INTEREST = "interest"


@dataclass(frozen=True)
class MemoryRecord:
    id: int
    owner_id: int
    category: MemoryCategory
    content: str
    created_at: str
    updated_at: str
