from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol

from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, AsyncOpenAI

from core.context import ConversationContextManager
from core.memory import OwnerMemoryService
from core.owner_guard import OWNER_ONLY_NOTICE, OwnerAccessDeniedError, OwnerGuard

logger = logging.getLogger(__name__)

MusicSnapshotProvider = Callable[[int | None], dict[str, Any] | None]


class ChatCompletionClientProtocol(Protocol):
    async def complete(self, messages: list[dict[str, str]]) -> str: ...


class OpenAIChatClient:
    """Async OpenAI / OpenAI-compatible chat completion adapter."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.relayrouter.app/v1",
        model: str = "gpt-4o-mini",
        max_tokens: int = 600,
        temperature: float = 0.75,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._configured = bool(api_key and api_key != "your_openai_or_compatible_api_key_here")
        self._model = model
        self._resolved_fallback_model: str | None = None
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._client: AsyncOpenAI | None = (
            AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout_seconds,
            )
            if self._configured
            else None
        )

    @property
    def is_configured(self) -> bool:
        return self._configured

    async def _discover_available_model(self) -> str | None:
        if self._client is None:
            return None
        if self._resolved_fallback_model:
            return self._resolved_fallback_model
        try:
            page = await self._client.models.list()
            excluded = ("embedding", "whisper", "tts", "dall-e", "moderation", "rerank")
            ids = [m.id for m in page.data if m.id and not any(k in m.id.lower() for k in excluded)]
            for preferred in (
                "gpt-4o-mini",
                "gpt-4.1-mini",
                "gemini-2.5-flash",
                "gpt-4o",
                "deepseek-chat",
            ):
                for mid in ids:
                    if preferred in mid.lower():
                        self._resolved_fallback_model = mid
                        logger.info("Auto-selected RelayRouter model: %s", mid)
                        return mid
            if ids:
                self._resolved_fallback_model = ids[0]
                logger.info("Auto-selected first available model: %s", ids[0])
                return ids[0]
        except Exception:
            logger.debug("Could not auto-discover models from endpoint", exc_info=True)
        return None

    async def complete(self, messages: list[dict[str, str]]) -> str:
        if self._client is None:
            return (
                "E-EHHH?! `OPENAI_API_KEY` belum diisi di file `.env` nih, General Shao! 😖 "
                "Isi dulu API key-nya supaya Yuka bisa ngobrol penuh ya~ (musik tetap jalan normal kok! 🎧)"
            )

        active_model = self._resolved_fallback_model or self._model
        if active_model.lower() == "auto":
            discovered = await self._discover_available_model()
            active_model = discovered or "gpt-4o-mini"

        try:
            response = await self._client.chat.completions.create(
                model=active_model,
                messages=messages,  # type: ignore[arg-type]
                max_tokens=self._max_tokens,
                temperature=self._temperature,
            )
        except APIStatusError as exc:
            if exc.status_code in {400, 403, 404, 503} and self._resolved_fallback_model is None:
                fallback = await self._discover_available_model()
                if fallback and fallback != active_model:
                    response = await self._client.chat.completions.create(
                        model=fallback,
                        messages=messages,  # type: ignore[arg-type]
                        max_tokens=self._max_tokens,
                        temperature=self._temperature,
                    )
                else:
                    raise
            else:
                raise

        choice = response.choices[0] if response.choices else None
        content = (choice.message.content if choice and choice.message else None) or ""
        return (
            content.strip() or "E-Eh, maaf, pikiranku sempat kosong barusan 😓 Coba tanya lagi ya!"
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()


class YukaAIEngine:
    """Owner-gated async conversation engine completely decoupled from audio playback."""

    def __init__(
        self,
        *,
        guard: OwnerGuard,
        memory_service: OwnerMemoryService,
        context_manager: ConversationContextManager,
        llm_client: ChatCompletionClientProtocol,
        music_snapshot_provider: MusicSnapshotProvider | None = None,
        secrets_to_scrub: list[str] | None = None,
    ) -> None:
        self._guard = guard
        self._memory = memory_service
        self._context = context_manager
        self._llm = llm_client
        self._snapshot_provider = music_snapshot_provider
        self._secrets = [s for s in (secrets_to_scrub or []) if s and len(s) >= 6]

    def _scrub_output(self, text: str) -> str:
        result = text
        for secret in self._secrets:
            if secret in result:
                result = result.replace(secret, "[REDACTED]")
        return result

    async def generate_reply(
        self,
        *,
        user_id: int,
        channel_id: int,
        guild_id: int | None,
        message_text: str,
    ) -> str:
        # Non-negotiable code-level owner check BEFORE retrieving memory or calling LLM
        if not self._guard.is_owner_id(user_id):
            raise OwnerAccessDeniedError(OWNER_ONLY_NOTICE)

        cleaned = message_text.strip()
        if not cleaned:
            return "Ada yang mau kita obrolin, General Shao? 😆"

        memories = await self._memory.list_memories(user_id=user_id)
        music_snapshot = (
            self._snapshot_provider(guild_id) if self._snapshot_provider is not None else None
        )

        messages = self._context.build_messages(
            user_id=user_id,
            channel_id=channel_id,
            user_message=cleaned,
            memories=memories,
            music_snapshot=music_snapshot,
        )

        try:
            raw_reply = await self._llm.complete(messages)
        except (APITimeoutError, TimeoutError):
            logger.warning("AI provider request timed out | guild_id=%s", guild_id)
            return (
                "A-Aduh, koneksi ke server AI lagi agak lambat nih 😓 Coba kirim lagi sebentar ya!"
            )
        except (APIConnectionError, APIError) as exc:
            logger.error("AI provider error | guild_id=%s type=%s", guild_id, type(exc).__name__)
            return "Maaf ya General Shao, layanan AI lagi gangguan sebentar 😔 Coba lagi beberapa saat lagi!"
        except Exception:
            logger.exception("Unexpected error in YukaAIEngine.generate_reply")
            return "A-Ada error waktu Yuka mikirin jawaban barusan 😓 Coba cek log aplikasi ya!"

        safe_reply = self._scrub_output(raw_reply)
        self._context.record_exchange(
            user_id=user_id,
            channel_id=channel_id,
            user_message=cleaned,
            assistant_reply=safe_reply,
        )
        return safe_reply
