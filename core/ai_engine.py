from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol

import aiohttp

from core.context import ConversationContextManager
from core.memory import OwnerMemoryService
from core.owner_guard import OWNER_ONLY_NOTICE, OwnerAccessDeniedError, OwnerGuard

logger = logging.getLogger(__name__)

MusicSnapshotProvider = Callable[[int | None], dict[str, Any] | None]


class AIProviderError(Exception):
    """Base error raised when calling the OpenAI-compatible AI endpoint fails."""


class AIProviderConnectionError(AIProviderError):
    """Raised when the HTTP request to the AI endpoint cannot connect."""


class AIProviderStatusError(AIProviderError):
    """Raised when the AI endpoint returns an HTTP 4xx/5xx error status."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class ChatCompletionClientProtocol(Protocol):
    async def complete(self, messages: list[dict[str, str]]) -> str: ...


class OpenAIChatClient:
    """Lightweight async OpenAI-compatible HTTP client powered by aiohttp."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.relayrouter.app/v1",
        model: str = "gpt-4o-mini",
        max_tokens: int = 600,
        temperature: float = 0.75,
        timeout_seconds: float = 30.0,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._configured = bool(api_key and api_key != "your_openai_or_compatible_api_key_here")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._resolved_fallback_model: str | None = None
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._external_session = session is not None
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    @property
    def is_configured(self) -> bool:
        return self._configured

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
            self._external_session = False
        return self._session

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    async def _discover_available_model(self) -> str | None:
        if not self._configured:
            return None
        if self._resolved_fallback_model:
            return self._resolved_fallback_model
        try:
            session = await self._get_session()
            async with session.get(f"{self._base_url}/models", headers=self._headers()) as resp:
                if resp.status >= 400:
                    return None
                payload = await resp.json()

            raw_data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(raw_data, list):
                return None

            excluded = (
                "embedding",
                "whisper",
                "tts",
                "dall-e",
                "moderation",
                "rerank",
            )
            ids = [
                str(item.get("id") or "")
                for item in raw_data
                if isinstance(item, dict)
                and item.get("id")
                and not any(k in str(item.get("id")).lower() for k in excluded)
            ]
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

    async def _request_completion(self, model: str, messages: list[dict[str, str]]) -> str:
        session = await self._get_session()
        url = f"{self._base_url}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": self._max_tokens,
            "temperature": self._temperature,
        }
        try:
            async with session.post(url, headers=self._headers(), json=payload) as resp:
                if resp.status >= 400:
                    raise AIProviderStatusError(resp.status, f"HTTP {resp.status}")
                data = await resp.json()
        except aiohttp.ClientError as exc:
            raise AIProviderConnectionError("Connection failed") from exc

        choices = data.get("choices") if isinstance(data, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else None
        msg = first.get("message") if isinstance(first, dict) else None
        raw_content = msg.get("content") if isinstance(msg, dict) else None

        content = ""
        if isinstance(raw_content, str):
            content = raw_content
        elif isinstance(raw_content, list):
            parts = [str(part.get("text") or "") for part in raw_content if isinstance(part, dict)]
            content = "".join(parts)

        return (
            content.strip() or "E-Eh, maaf, pikiranku sempat kosong barusan 😓 Coba tanya lagi ya!"
        )

    async def complete(self, messages: list[dict[str, str]]) -> str:
        if not self._configured:
            return (
                "E-EHHH?! `OPENAI_API_KEY` belum diisi di file `.env` nih, General Shao! 😖 "
                "Isi dulu API key-nya supaya Yuka bisa ngobrol penuh ya~ (musik tetap jalan normal kok! 🎧)"
            )

        active_model = self._resolved_fallback_model or self._model
        if active_model.lower() == "auto":
            discovered = await self._discover_available_model()
            active_model = discovered or "gpt-4o-mini"

        try:
            return await self._request_completion(active_model, messages)
        except AIProviderStatusError as exc:
            if exc.status_code in {400, 403, 404, 503} and self._resolved_fallback_model is None:
                fallback = await self._discover_available_model()
                if fallback and fallback != active_model:
                    return await self._request_completion(fallback, messages)
            raise

    async def close(self) -> None:
        if not self._external_session and self._session is not None and not self._session.closed:
            await self._session.close()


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
        except TimeoutError:
            logger.warning("AI provider request timed out | guild_id=%s", guild_id)
            return (
                "A-Aduh, koneksi ke server AI lagi agak lambat nih 😓 Coba kirim lagi sebentar ya!"
            )
        except AIProviderError as exc:
            status = getattr(exc, "status_code", None)
            logger.error(
                "AI provider error | guild_id=%s type=%s status=%s",
                guild_id,
                type(exc).__name__,
                status,
            )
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
