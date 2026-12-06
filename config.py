from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

_BEARER_RE = re.compile(r"(Authorization\s*:\s*Bearer\s+)[^\s\"']+", re.IGNORECASE)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")


class SecretRedactingFilter(logging.Filter):
    """Scrubs configured secrets and Authorization headers from all log records."""

    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or []) if s and len(s) >= 6]

    def _scrub(self, text: str) -> str:
        result = _BEARER_RE.sub(r"\1[REDACTED]", text)
        result = _SK_TOKEN_RE.sub("[REDACTED_KEY]", result)
        for secret in self._secrets:
            if secret in result:
                result = result.replace(secret, "[REDACTED]")
        return result

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._scrub(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: self._scrub(v) if isinstance(v, str) else v for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    self._scrub(a) if isinstance(a, str) else a for a in record.args
                )
        return True


def configure_logging(level_name: str = "INFO", secrets: list[str] | None = None) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    # Clear duplicate handlers on re-init
    for handler in list(root.handlers):
        root.removeHandler(handler)

    handler = logging.StreamHandler()
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    handler.setFormatter(formatter)
    redactor = SecretRedactingFilter(secrets=secrets)
    handler.addFilter(redactor)
    root.addHandler(handler)


def _parse_int_set(raw: str) -> frozenset[int]:
    items: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            items.add(int(cleaned))
    return frozenset(items)


def _parse_str_set(raw: str) -> frozenset[str]:
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def _parse_bool(raw: str, default: bool = False) -> bool:
    val = raw.strip().lower()
    if not val:
        return default
    return val in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AppConfig:
    """Application configuration loaded strictly from environment variables."""

    discord_token: str = field(repr=False)
    owner_id: int
    ai_chat_channel_ids: frozenset[int] = field(default_factory=frozenset)

    openai_api_key: str = field(default="", repr=False)
    openai_base_url: str = "https://api.relayrouter.app/v1"
    openai_model: str = "gpt-4o-mini"
    ai_max_tokens: int = 600
    ai_temperature: float = 0.75
    ai_request_timeout_seconds: float = 30.0

    database_path: Path = Path("data/yuka.db")
    prompts_dir: Path = Path("prompts")

    audius_enabled: bool = True
    audius_app_name: str = "YukaDiscordCompanion"
    audius_discovery_url: str = "https://api.audius.co"
    local_audio_dir: Path | None = None
    allowed_stream_domains: frozenset[str] = field(default_factory=frozenset)
    ffmpeg_executable: str = "ffmpeg"

    default_volume: int = 70
    max_queue_size: int = 200
    max_history_size: int = 50
    autoplay_batch_size: int = 3

    log_level: str = "INFO"

    def validate_for_runtime(self) -> None:
        """Validates required credentials before connecting to Discord."""
        missing: list[str] = []
        if not self.discord_token or self.discord_token == "your_discord_bot_token_here":
            missing.append("DISCORD_TOKEN")
        if self.owner_id <= 0 or self.owner_id == 123456789012345678:
            missing.append("OWNER_ID (valid Discord user snowflake)")
        if missing:
            app_root = Path(__file__).resolve().parent
            try:
                found_env_files = [p.name for p in app_root.iterdir() if "env" in p.name.lower()]
            except OSError:
                found_env_files = []
            raise ValueError(
                f"Missing or placeholder configuration: {', '.join(missing)}. "
                f"Pastikan file '.env' sudah dibuat dan di-Save di root server ({app_root}); "
                f"file terdeteksi saat ini: {found_env_files}"
            )

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> AppConfig:
        base_dir = Path(__file__).resolve().parent
        if env_file is not None:
            if str(env_file) == ".env":
                for candidate in (
                    Path.cwd() / ".env",
                    base_dir / ".env",
                    base_dir / "env",
                    base_dir / ".env.txt",
                ):
                    if candidate.is_file():
                        load_dotenv(dotenv_path=candidate, override=False)
                        break
            elif Path(env_file).is_file():
                load_dotenv(dotenv_path=env_file, override=False)

        raw_owner = os.getenv("OWNER_ID", "0").strip()
        try:
            owner_id = int(raw_owner) if raw_owner else 0
        except ValueError as exc:
            raise ValueError("OWNER_ID must be a numeric Discord User ID.") from exc

        local_dir_raw = os.getenv("LOCAL_AUDIO_DIR", "").strip()
        local_dir = Path(local_dir_raw).resolve() if local_dir_raw else None

        default_vol = max(0, min(100, int(os.getenv("DEFAULT_VOLUME", "70"))))
        max_queue = max(1, int(os.getenv("MAX_QUEUE_SIZE", "200")))
        max_history = max(5, int(os.getenv("MAX_HISTORY_SIZE", "50")))
        autoplay_batch = max(1, min(10, int(os.getenv("AUTOPLAY_BATCH_SIZE", "3"))))

        db_raw = Path(os.getenv("DATABASE_PATH", "data/yuka.db"))
        db_path = db_raw if db_raw.is_absolute() else (base_dir / db_raw)
        prompts_dir = base_dir / "prompts"

        return cls(
            discord_token=os.getenv("DISCORD_TOKEN", "").strip(),
            owner_id=owner_id,
            ai_chat_channel_ids=_parse_int_set(os.getenv("AI_CHAT_CHANNEL_IDS", "")),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.relayrouter.app/v1").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
            ai_max_tokens=int(os.getenv("AI_MAX_TOKENS", "600")),
            ai_temperature=float(os.getenv("AI_TEMPERATURE", "0.75")),
            ai_request_timeout_seconds=float(os.getenv("AI_REQUEST_TIMEOUT_SECONDS", "30")),
            database_path=db_path,
            prompts_dir=prompts_dir,
            audius_enabled=_parse_bool(os.getenv("AUDIUS_ENABLED", "true"), default=True),
            audius_app_name=os.getenv("AUDIUS_APP_NAME", "YukaDiscordCompanion").strip()
            or "YukaDiscordCompanion",
            audius_discovery_url=os.getenv("AUDIUS_DISCOVERY_URL", "https://api.audius.co").strip(),
            local_audio_dir=local_dir,
            allowed_stream_domains=_parse_str_set(os.getenv("ALLOWED_STREAM_DOMAINS", "")),
            ffmpeg_executable=os.getenv("FFMPEG_EXECUTABLE", "ffmpeg").strip() or "ffmpeg",
            default_volume=default_vol,
            max_queue_size=max_queue,
            max_history_size=max_history,
            autoplay_batch_size=autoplay_batch,
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )
