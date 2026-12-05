from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import AppConfig, SecretRedactingFilter
from core.ai_engine import YukaAIEngine
from core.context import ConversationContextManager
from core.memory import OwnerMemoryService
from core.owner_guard import OwnerAccessDeniedError, OwnerGuard, OwnerOnlyView
from core.personality import PersonalityLoader
from database.memory_repository import SQLiteMemoryRepository

OWNER_ID = 999888777666555444
OUTSIDER_ID = 111222333444555666


class SpyLLMClient:
    def __init__(self, reply: str = "YOSHAAA! Halo General Shao~ 😆") -> None:
        self.reply = reply
        self.calls: list[list[dict[str, str]]] = []

    async def complete(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(messages)
        return self.reply


def test_owner_guard_checks_uid_strictly() -> None:
    guard = OwnerGuard(OWNER_ID)
    assert guard.is_owner_id(OWNER_ID) is True
    assert guard.is_owner_id(OUTSIDER_ID) is False
    assert guard.is_owner_id(None) is False

    owner_msg = SimpleNamespace(author=SimpleNamespace(id=OWNER_ID, bot=False))
    bot_msg = SimpleNamespace(author=SimpleNamespace(id=OWNER_ID, bot=True))
    outsider_msg = SimpleNamespace(author=SimpleNamespace(id=OUTSIDER_ID, bot=False))

    assert guard.is_owner_message(owner_msg) is True  # type: ignore[arg-type]
    assert guard.is_owner_message(bot_msg) is False  # type: ignore[arg-type]
    assert guard.is_owner_message(outsider_msg) is False  # type: ignore[arg-type]


async def test_non_owner_blocked_before_llm_call(
    memory_repo: SQLiteMemoryRepository,
) -> None:
    guard = OwnerGuard(OWNER_ID)
    prompts_dir = Path(__file__).resolve().parent.parent / "prompts"
    personality = PersonalityLoader(prompts_dir)
    mem_service = OwnerMemoryService(memory_repo, guard)
    ctx = ConversationContextManager(personality=personality, guard=guard)
    spy_llm = SpyLLMClient()

    engine = YukaAIEngine(
        guard=guard,
        memory_service=mem_service,
        context_manager=ctx,
        llm_client=spy_llm,
    )

    with pytest.raises(OwnerAccessDeniedError):
        await engine.generate_reply(
            user_id=OUTSIDER_ID,
            channel_id=10,
            guild_id=1,
            message_text="Halo Yuka, siapa ownermu?",
        )

    # Non-owner must NEVER trigger an AI API call
    assert len(spy_llm.calls) == 0

    reply = await engine.generate_reply(
        user_id=OWNER_ID,
        channel_id=10,
        guild_id=1,
        message_text="Halo Yuka!",
    )
    assert "General Shao" in reply
    assert len(spy_llm.calls) == 1


async def test_owner_only_view_rejects_non_owner() -> None:
    guard = OwnerGuard(OWNER_ID)
    view = OwnerOnlyView(guard)

    sent_messages: list[tuple[str, bool]] = []

    async def fake_send(msg: str, *, ephemeral: bool = False) -> None:
        sent_messages.append((msg, ephemeral))

    outsider_interaction = SimpleNamespace(
        user=SimpleNamespace(id=OUTSIDER_ID, bot=False),
        guild=SimpleNamespace(id=1),
        response=SimpleNamespace(is_done=lambda: False, send_message=fake_send),
    )
    allowed = await view.interaction_check(outsider_interaction)  # type: ignore[arg-type]
    assert allowed is False
    assert len(sent_messages) == 1
    assert sent_messages[0][1] is True

    owner_interaction = SimpleNamespace(
        user=SimpleNamespace(id=OWNER_ID, bot=False),
        guild=SimpleNamespace(id=1),
        response=SimpleNamespace(is_done=lambda: False, send_message=fake_send),
    )
    assert await view.interaction_check(owner_interaction) is True  # type: ignore[arg-type]


def test_secret_redaction_in_config_and_logs() -> None:
    fake_sk = "sk-" + ("k" * 24)
    cfg = AppConfig(
        discord_token="SUPER_SECRET_DISCORD_TOKEN_12345",
        owner_id=OWNER_ID,
        openai_api_key=fake_sk,
    )
    rendered = repr(cfg)
    assert "SUPER_SECRET_DISCORD_TOKEN_12345" not in rendered
    assert fake_sk not in rendered

    filt = SecretRedactingFilter(secrets=["SUPER_SECRET_DISCORD_TOKEN_12345"])
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=f"Header Authorization: Bearer my-jwt-token and {fake_sk} and SUPER_SECRET_DISCORD_TOKEN_12345",
        args=(),
        exc_info=None,
    )
    filt.filter(record)
    assert "my-jwt-token" not in record.msg
    assert fake_sk not in record.msg
    assert "SUPER_SECRET_DISCORD_TOKEN_12345" not in record.msg
    assert "[REDACTED]" in record.msg
