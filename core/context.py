from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any

from core.owner_guard import OWNER_ONLY_NOTICE, OwnerAccessDeniedError, OwnerGuard
from core.personality import PersonalityLoader
from database.models import MemoryRecord


@dataclass(frozen=True)
class ChatTurn:
    role: str  # "user" | "assistant"
    content: str


class ConversationContextManager:
    """Maintains bounded owner-only short-term chat history and builds model messages."""

    def __init__(
        self,
        *,
        personality: PersonalityLoader,
        guard: OwnerGuard,
        max_turns_per_channel: int = 16,
    ) -> None:
        self._personality = personality
        self._guard = guard
        self._max_turns = max(2, max_turns_per_channel)
        self._buffers: dict[int, deque[ChatTurn]] = {}

    def _require_owner(self, user_id: int) -> None:
        if not self._guard.is_owner_id(user_id):
            raise OwnerAccessDeniedError(OWNER_ONLY_NOTICE)

    def build_messages(
        self,
        *,
        user_id: int,
        channel_id: int,
        user_message: str,
        memories: list[MemoryRecord],
        music_snapshot: dict[str, Any] | None,
    ) -> list[dict[str, str]]:
        self._require_owner(user_id)
        system_content = self._personality.build_system_message(
            memories=memories,
            music_snapshot=music_snapshot,
        )
        messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
        history = self._buffers.get(channel_id)
        if history:
            for turn in history:
                messages.append({"role": turn.role, "content": turn.content})
        messages.append({"role": "user", "content": user_message})
        return messages

    def record_exchange(
        self,
        *,
        user_id: int,
        channel_id: int,
        user_message: str,
        assistant_reply: str,
    ) -> None:
        self._require_owner(user_id)
        buf = self._buffers.get(channel_id)
        if buf is None:
            buf = deque(maxlen=self._max_turns)
            self._buffers[channel_id] = buf
        buf.append(ChatTurn(role="user", content=user_message))
        buf.append(ChatTurn(role="assistant", content=assistant_reply))

    def clear_channel(self, *, user_id: int, channel_id: int) -> None:
        self._require_owner(user_id)
        self._buffers.pop(channel_id, None)
