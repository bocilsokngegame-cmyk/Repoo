from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from database.models import MemoryRecord


class PersonalityLoader:
    """Loads Yuka-chan's system prompt, personality anchor, memories, and music snapshot."""

    def __init__(self, prompts_dir: Path) -> None:
        self._prompts_dir = prompts_dir
        self._system_prompt = self._read_prompt_file("yuka_system_prompt.txt")
        self._personality_anchor = self._read_prompt_file("yuka_personality.txt")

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
