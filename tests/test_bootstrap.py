from __future__ import annotations

import importlib.util
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import bootstrap
from database.database import DatabaseManager


def test_ensure_runtime_dependencies_skips_pip_when_already_available(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "requirements.txt").write_text("discord.py\n", encoding="utf-8")
    called = False

    def fake_check_call(*args: object, **kwargs: object) -> int:
        nonlocal called
        called = True
        return 0

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: SimpleNamespace(name=name),
    )
    monkeypatch.setenv("SKIP_FFMPEG_BOOTSTRAP", "1")

    bootstrap.ensure_runtime_dependencies(app_dir=tmp_path)
    assert called is False


def test_ensure_runtime_dependencies_uses_requirements_runtime_txt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime_req = tmp_path / "requirements-runtime.txt"
    runtime_req.write_text("discord.py\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("# empty\n", encoding="utf-8")

    captured_cmds: list[list[str]] = []

    def fake_check_call(cmd: list[str], **kwargs: object) -> int:
        captured_cmds.append(list(cmd))
        return 0

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: None if name == "discord" else SimpleNamespace(name=name),
    )
    monkeypatch.setenv("SKIP_FFMPEG_BOOTSTRAP", "1")

    bootstrap.ensure_runtime_dependencies(app_dir=tmp_path)
    assert len(captured_cmds) == 1
    assert str(runtime_req) in captured_cmds[0]
    assert "--quiet" in captured_cmds[0]


def test_pick_writable_package_dir_falls_back_to_temp_on_permission_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ro_dir = tmp_path / "readonly_container"
    ro_pkg_dir = ro_dir / ".pypackages"
    real_mkdir = Path.mkdir

    def fake_mkdir(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if self == ro_pkg_dir:
            raise PermissionError("Permission denied: '.pypackages'")
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)
    chosen = bootstrap.pick_writable_package_dir(ro_dir)
    expected = Path(tempfile.gettempdir()) / "yuka_pypackages"
    assert chosen == expected
    assert chosen.is_dir()


async def test_database_manager_falls_back_to_temp_when_primary_unwritable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocked_db = tmp_path / "blocked_data" / "yuka.db"
    expected_fallback = Path(tempfile.gettempdir()) / "yuka-discord" / "yuka.db"
    if expected_fallback.exists():
        expected_fallback.unlink()

    real_mkdir = Path.mkdir

    def fake_mkdir(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        if self == blocked_db.parent:
            raise PermissionError("Permission denied: 'data'")
        real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)

    db = DatabaseManager(blocked_db)
    await db.initialize()
    try:
        async with db.connection.execute("SELECT version FROM schema_migrations;") as cur:
            rows = list(await cur.fetchall())
        assert len(rows) >= 1
        assert expected_fallback.exists()
    finally:
        await db.close()
        if expected_fallback.exists():
            expected_fallback.unlink()
