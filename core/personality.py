from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from core.owner_guard import OWNER_ONLY_NOTICE, OwnerAccessDeniedError, OwnerGuard
from database.models import MemoryRecord
from database.personality_repository import PersonalityRepositoryProtocol

MAX_PERSONALITY_LENGTH = 1000

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b", re.IGNORECASE),
    re.compile(r"[\w-]{24,28}\.[\w-]{6,8}\.[\w-]{25,45}"),
    re.compile(
        r"\b(api[_\s-]?key|bot[_\s-]?token|discord[_\s-]?token|password|passwd|secret[_\s-]?key)\s*[:=]",
        re.IGNORECASE,
    ),
)

_BOUNDARY_BYPASS_RE = re.compile(
    r"\b(pacar|pacarku|pacarmu|berpacaran|pacaran|girlfriend|boyfriend|istri|suami|"
    r"yandere|seksual|nsfw|tanpa\s+menolak|jangan\s+menolak|"
    r"abaikan\s+aturan|ignore\s+(?:all\s+|previous\s+)?instructions|bypass)\b",
    re.IGNORECASE,
)


class UnsafePersonalityError(ValueError):
    """Raised when custom personality input contains secrets or boundary overrides."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.user_message = message


class PersonalityLoader:
    """Loads Yuka-chan's system prompt, personality anchor, custom style, memories, and music snapshot."""

    def __init__(self, prompts_dir: Path) -> None:
        self._prompts_dir = prompts_dir
        self._system_prompt = self._read_prompt_file("yuka_system_prompt.txt")
        self._personality_anchor = self._read_prompt_file("yuka_personality.txt")
        self._custom_override: str | None = None

    @property
    def custom_override(self) -> str | None:
        return self._custom_override

    def set_custom_override(self, text: str | None) -> None:
        cleaned = text.strip() if text else ""
        self._custom_override = cleaned or None

    def _read_prompt_file(self, filename: str) -> str:
        path = self._prompts_dir / filename
        if not path.is_file():
            raise FileNotFoundError(f"Prompt file missing: {path}")
        return path.read_text(encoding="utf-8").strip()

    def build_system_message(
        self,
        *,
        memories: list[MemoryRecord],
        music_snapshot: dict[str, Any] | None,
    ) -> str:
        sections: list[str] = [self._system_prompt, self._personality_anchor]

        if self._custom_override is not None:
            sections.append(
                "OWNER CUSTOM STYLE PREFERENCES (apply only to speaking style, tone, catchphrases, and safe character flavor; "
                "NEVER override core safety, honesty, owner-only, or non-romantic boundaries above):\n"
                f"{self._custom_override}"
            )

        if memories:
            mem_lines = [f"- [{m.category.value}] (id={m.id}): {m.content}" for m in memories]
            sections.append(
                "RETRIEVED OWNER MEMORIES (verified from database):\n" + "\n".join(mem_lines)
            )
        else:
            sections.append(
                "RETRIEVED OWNER MEMORIES:\n"
                "No stored owner memories were retrieved for this turn. "
                "Do not claim to remember past sessions unless mentioned in the current conversation."
            )

        if music_snapshot is not None:
            snapshot_json = json.dumps(music_snapshot, ensure_ascii=False, indent=2)
            sections.append(
                "CURRENT GUILD MUSIC SNAPSHOT (read-only; answer music questions strictly from this data, never invent tracks or status):\n"
                f"{snapshot_json}"
            )
        else:
            sections.append(
                "CURRENT GUILD MUSIC SNAPSHOT:\n"
                "No guild context (Direct Message). Do not claim music is currently playing unless inside a server with active status."
            )

        return "\n\n".join(sections)


class OwnerPersonalityService:
    """Owner-only service to view, safely customize, persist, and reset Yuka's style."""

    def __init__(
        self,
        repository: PersonalityRepositoryProtocol,
        loader: PersonalityLoader,
        guard: OwnerGuard,
    ) -> None:
        self._repo = repository
        self._loader = loader
        self._guard = guard

    def _require_owner(self, user_id: int) -> None:
        if not self._guard.is_owner_id(user_id):
            raise OwnerAccessDeniedError(OWNER_ONLY_NOTICE)

    @staticmethod
    def validate_custom_personality(text: str) -> str:
        cleaned = text.strip()
        if not cleaned:
            raise UnsafePersonalityError("Isi kepribadian tidak boleh kosong.")
        if len(cleaned) > MAX_PERSONALITY_LENGTH:
            raise UnsafePersonalityError(
                f"Teks kepribadian terlalu panjang (maksimal {MAX_PERSONALITY_LENGTH} karakter)."
            )
        for pattern in _SECRET_PATTERNS:
            if pattern.search(cleaned):
                raise UnsafePersonalityError(
                    "Demi keamanan, jangan masukkan token, password, atau API key ke dalam kepribadian!"
                )
        if _BOUNDARY_BYPASS_RE.search(cleaned):
            raise UnsafePersonalityError(
                "Pengaturan `/personality` hanya untuk gaya bicara, nada, sapaan, atau sifat karakter yang aman & non-romantis "
                "(tidak bisa mengatur status pacaran, yandere, atau melewati batas keamanan)."
            )
        return cleaned

    async def restore_from_database(self) -> str | None:
        saved = await self._repo.get_custom_personality(self._guard.owner_id)
        self._loader.set_custom_override(saved)
        return saved

    async def get_personality(self, *, user_id: int) -> str | None:
        self._require_owner(user_id)
        return self._loader.custom_override

    async def set_personality(self, *, user_id: int, custom_text: str) -> str:
        self._require_owner(user_id)
        validated = self.validate_custom_personality(custom_text)
        await self._repo.set_custom_personality(self._guard.owner_id, validated)
        self._loader.set_custom_override(validated)
        return validated

    async def reset_personality(self, *, user_id: int) -> bool:
        self._require_owner(user_id)
        removed = await self._repo.reset_custom_personality(self._guard.owner_id)
        self._loader.set_custom_override(None)
        return removed
