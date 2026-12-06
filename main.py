from __future__ import annotations

# ruff: noqa: E402
from bootstrap import ensure_runtime_dependencies

ensure_runtime_dependencies()

import asyncio
import logging

import discord
from discord.ext import commands

from bot.chat_commands import ChatCommandsCog
from bot.events import YukaEventsCog
from bot.music_commands import MusicCommandsCog
from config import AppConfig, configure_logging
from core.ai_engine import OpenAIChatClient, YukaAIEngine
from core.context import ConversationContextManager
from core.memory import OwnerMemoryService
from core.owner_guard import OwnerGuard
from core.personality import OwnerPersonalityService, PersonalityLoader
from database.database import DatabaseManager
from database.memory_repository import SQLiteMemoryRepository
from database.music_repository import SQLiteMusicRepository
from database.personality_repository import SQLitePersonalityRepository
from music.manager import GuildPlayerManager
from music.panel import PanelController
from music.permissions import MusicPermissionPolicy
from music.service import MusicService
from music.sources import (
    AudioSourceAdapter,
    AudiusProvider,
    CompositeAudioProvider,
    DirectAudioProvider,
)

logger = logging.getLogger(__name__)


def build_audio_provider(config: AppConfig) -> CompositeAudioProvider:
    adapters: list[AudioSourceAdapter] = []
    if config.local_audio_dir is not None or config.allowed_stream_domains:
        adapters.append(
            DirectAudioProvider(
                local_audio_dir=config.local_audio_dir,
                allowed_domains=config.allowed_stream_domains,
            )
        )
    if config.audius_enabled:
        adapters.append(
            AudiusProvider(
                app_name=config.audius_app_name,
                discovery_url=config.audius_discovery_url,
            )
        )
    return CompositeAudioProvider(adapters)


class YukaBot(commands.Bot):
    """Main Discord client coordinating Yuka AI Companion and Yuka Music Player."""

    def __init__(
        self,
        config: AppConfig,
        *,
        enable_message_content: bool = True,
        sync_commands: bool = True,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = enable_message_content
        intents.voice_states = True
        intents.guilds = True
        self._sync_commands = sync_commands

        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
        )
        self.config = config
        self.db = DatabaseManager(config.database_path)
        self.music_repo = SQLiteMusicRepository(self.db)
        self.memory_repo = SQLiteMemoryRepository(self.db)
        self.personality_repo = SQLitePersonalityRepository(self.db)

        self.owner_guard = OwnerGuard(config.owner_id)
        self.music_permissions = MusicPermissionPolicy()
        self.audio_provider = build_audio_provider(config)

        self.player_manager = GuildPlayerManager(
            provider=self.audio_provider,
            repository=self.music_repo,
            ffmpeg_executable=config.ffmpeg_executable,
            default_volume=config.default_volume,
            max_queue_size=config.max_queue_size,
            max_history_size=config.max_history_size,
            autoplay_batch_size=config.autoplay_batch_size,
        )
        self.music_service = MusicService(
            manager=self.player_manager,
            provider=self.audio_provider,
            permissions=self.music_permissions,
        )
        self.panel_controller = PanelController(self, self.music_service)
        self.player_manager.set_callbacks(
            on_state_change=self.panel_controller.refresh_panel,
            on_notice=self.panel_controller.send_notice,
        )

        self.personality = PersonalityLoader(config.prompts_dir)
        self.personality_service = OwnerPersonalityService(
            self.personality_repo, self.personality, self.owner_guard
        )
        self.memory_service = OwnerMemoryService(self.memory_repo, self.owner_guard)
        self.context_manager = ConversationContextManager(
            personality=self.personality,
            guard=self.owner_guard,
        )
        self.llm_client = OpenAIChatClient(
            api_key=config.openai_api_key,
            base_url=config.openai_base_url,
            model=config.openai_model,
            max_tokens=config.ai_max_tokens,
            temperature=config.ai_temperature,
            timeout_seconds=config.ai_request_timeout_seconds,
        )
        self.ai_engine = YukaAIEngine(
            guard=self.owner_guard,
            memory_service=self.memory_service,
            context_manager=self.context_manager,
            llm_client=self.llm_client,
            music_snapshot_provider=self.music_service.get_ai_music_snapshot,
            secrets_to_scrub=[config.discord_token, config.openai_api_key],
        )

    async def setup_hook(self) -> None:
        await self.db.initialize()
        await self.personality_service.restore_from_database()
        await self.player_manager.restore_from_database()

        await self.add_cog(MusicCommandsCog(self, self.music_service, self.panel_controller))
        await self.add_cog(
            ChatCommandsCog(
                self,
                guard=self.owner_guard,
                ai_engine=self.ai_engine,
                memory_service=self.memory_service,
                context_manager=self.context_manager,
                personality_service=self.personality_service,
            )
        )
        await self.add_cog(
            YukaEventsCog(
                self,
                guard=self.owner_guard,
                ai_engine=self.ai_engine,
                player_manager=self.player_manager,
                ai_chat_channel_ids=self.config.ai_chat_channel_ids,
            )
        )

        if self._sync_commands:
            synced = await self.tree.sync()
            logger.info("Synced %d global application command(s).", len(synced))

    async def on_ready(self) -> None:
        logger.info(
            "Yuka-chan is online | bot_user=%s guilds=%d",
            self.user,
            len(self.guilds),
        )

    async def close(self) -> None:
        logger.info("Shutting down Yuka-chan gracefully...")
        await self.player_manager.shutdown_all()
        await self.llm_client.close()
        await self.db.close()
        await super().close()


async def async_main() -> None:
    config = AppConfig.from_env()
    configure_logging(
        level_name=config.log_level,
        secrets=[config.discord_token, config.openai_api_key],
    )
    config.validate_for_runtime()

    try:
        bot = YukaBot(config, enable_message_content=True)
        async with bot:
            await bot.start(config.discord_token)
    except discord.PrivilegedIntentsRequired:
        logger.warning(
            "Message Content Intent belum diaktifkan di Discord Developer Portal! "
            "Menyambung ulang dalam mode tanpa Message Content Intent "
            "(Slash commands, DM, dan @mention ke Yuka tetap berfungsi normal)."
        )
        fallback_bot = YukaBot(config, enable_message_content=False, sync_commands=False)
        async with fallback_bot:
            await fallback_bot.start(config.discord_token)


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
