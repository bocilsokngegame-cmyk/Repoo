from __future__ import annotations

from pathlib import Path

import pytest

from core.memory import OwnerMemoryService, UnsafeMemoryError
from core.owner_guard import OwnerAccessDeniedError, OwnerGuard
from core.personality import PersonalityLoader
from database.memory_repository import SQLiteMemoryRepository
from database.models import MemoryCategory

OWNER_ID = 999888777666555444
OUTSIDER_ID = 222333444555666777


async def test_owner_memory_crud_and_isolation(
    memory_repo: SQLiteMemoryRepository,
) -> None:
    guard = OwnerGuard(OWNER_ID)
    service = OwnerMemoryService(memory_repo, guard)

    created = await service.add_memory(
        user_id=OWNER_ID,
        category=MemoryCategory.INTEREST,
        content="Tertarik belajar mace PvP di Minecraft.",
    )
    assert created.id > 0
    assert created.category == MemoryCategory.INTEREST

    items = await service.list_memories(user_id=OWNER_ID)
    assert len(items) == 1
    assert items[0].content == "Tertarik belajar mace PvP di Minecraft."

    # Non-owner cannot list, edit, add, or delete owner memories
    with pytest.raises(OwnerAccessDeniedError):
        await service.list_memories(user_id=OUTSIDER_ID)
    with pytest.raises(OwnerAccessDeniedError):
        await service.edit_memory(user_id=OUTSIDER_ID, memory_id=created.id, content="Hacked")
    with pytest.raises(OwnerAccessDeniedError):
        await service.delete_memory(user_id=OUTSIDER_ID, memory_id=created.id)

    updated = await service.edit_memory(
        user_id=OWNER_ID,
        memory_id=created.id,
        content="Sedang latihan timing mace PvP di Minecraft.",
    )
    assert updated is not None
    assert "latihan timing" in updated.content

    deleted = await service.delete_memory(user_id=OWNER_ID, memory_id=created.id)
    assert deleted is True
    assert await service.list_memories(user_id=OWNER_ID) == []


@pytest.mark.parametrize(
    "bad_input",
    [
        "Simpan API_KEY=123456789abcdef",
        "Tokenku " + "sk-" + ("x" * 22),
        "password: rahasiabanget123",
        "Authorization Bearer " + ("z" * 28),
        ("A" * 24) + "." + ("B" * 6) + "." + ("C" * 28),
    ],
)
async def test_memory_blocks_secrets_and_credentials(
    memory_repo: SQLiteMemoryRepository, bad_input: str
) -> None:
    guard = OwnerGuard(OWNER_ID)
    service = OwnerMemoryService(memory_repo, guard)

    with pytest.raises(UnsafeMemoryError):
        await service.add_memory(
            user_id=OWNER_ID,
            category=MemoryCategory.PROJECT,
            content=bad_input,
        )

    assert await service.list_memories(user_id=OWNER_ID) == []


def test_personality_never_pretends_memory_exists_when_empty() -> None:
    prompts_dir = Path(__file__).resolve().parent.parent / "prompts"
    loader = PersonalityLoader(prompts_dir)

    msg = loader.build_system_message(memories=[], music_snapshot=None)
    assert "No stored owner memories were retrieved" in msg
