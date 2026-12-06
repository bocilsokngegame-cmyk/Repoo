from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import site
import subprocess
import sys
import tempfile
from pathlib import Path

REQUIRED_MODULES: tuple[str, ...] = (
    "discord",
    "nacl",
    "davey",
    "aiosqlite",
    "aiohttp",
    "dotenv",
)


def pick_writable_package_dir(app_dir: Path) -> Path:
    """Picks a writable directory for pip --target, avoiding broken .local prefixes."""
    primary = app_dir / ".pypackages"
    try:
        primary.mkdir(parents=True, exist_ok=True)
        probe = primary / ".write_probe"
        probe.write_bytes(b"ok")
        probe.unlink(missing_ok=True)
        return primary
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "yuka_pypackages"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _activate_dir(pkg_dir: Path) -> None:
    if not pkg_dir.is_dir():
        return
    site.addsitedir(str(pkg_dir))
    pkg_str = str(pkg_dir)
    if pkg_str in sys.path:
        sys.path.remove(pkg_str)
    sys.path.insert(0, pkg_str)


def _clean_pip_env(work_tmp: Path) -> dict[str, str]:
    env = os.environ.copy()
    for var in ("PIP_USER", "PIP_PREFIX", "PYTHONUSERBASE"):
        env.pop(var, None)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PIP_NO_CACHE_DIR"] = "1"
    env["TMPDIR"] = str(work_tmp)
    return env


def ensure_runtime_dependencies(app_dir: Path | None = None) -> None:
    """Ensures runtime dependencies exist even when container .local pip install fails."""
    root = app_dir or Path(__file__).resolve().parent

    _activate_dir(root / ".pypackages")
    _activate_dir(Path(tempfile.gettempdir()) / "yuka_pypackages")
    importlib.invalidate_caches()

    missing = [name for name in REQUIRED_MODULES if importlib.util.find_spec(name) is None]
    req_file = root / "requirements-runtime.txt"
    if not req_file.is_file():
        req_file = root / "requirements.txt"

    if missing and req_file.is_file():
        target_dir = pick_writable_package_dir(root)
        work_tmp = Path(tempfile.gettempdir()) / "yuka_pip_tmp"
        work_tmp.mkdir(parents=True, exist_ok=True)
        print(
            f"[bootstrap] Missing {missing}; installing dependencies into {target_dir} ...",
            file=sys.stderr,
            flush=True,
        )
        subprocess.check_call(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--quiet",
                "--no-cache-dir",
                "--disable-pip-version-check",
                "--target",
                str(target_dir),
                "-r",
                str(req_file),
            ],
            env=_clean_pip_env(work_tmp),
        )
        _activate_dir(target_dir)
        importlib.invalidate_caches()
        print("[bootstrap] Dependencies installed successfully.", file=sys.stderr, flush=True)

    ffmpeg_bin = os.getenv("FFMPEG_EXECUTABLE", "ffmpeg")
    skip_ffmpeg = os.getenv("SKIP_FFMPEG_BOOTSTRAP", "").strip().lower() in {"1", "true"}
    should_bootstrap_ffmpeg = sys.platform.startswith("linux") or (
        os.getenv("AUTO_BOOTSTRAP_FFMPEG", "").strip() == "1"
    )
    if (
        should_bootstrap_ffmpeg
        and not skip_ffmpeg
        and shutil.which(ffmpeg_bin) is None
        and importlib.util.find_spec("imageio_ffmpeg") is None
    ):
        target_dir = pick_writable_package_dir(root)
        work_tmp = Path(tempfile.gettempdir()) / "yuka_pip_tmp"
        work_tmp.mkdir(parents=True, exist_ok=True)
        try:
            print(
                f"[bootstrap] System ffmpeg not found; installing imageio-ffmpeg into {target_dir} ...",
                file=sys.stderr,
                flush=True,
            )
            subprocess.check_call(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--no-cache-dir",
                    "--disable-pip-version-check",
                    "--target",
                    str(target_dir),
                    "imageio-ffmpeg>=0.5.1,<1.0.0",
                ],
                env=_clean_pip_env(work_tmp),
            )
            _activate_dir(target_dir)
            importlib.invalidate_caches()
        except Exception as exc:
            print(
                f"[bootstrap] Warning: could not install imageio-ffmpeg ({exc}); voice playback may need ffmpeg.",
                file=sys.stderr,
                flush=True,
            )
