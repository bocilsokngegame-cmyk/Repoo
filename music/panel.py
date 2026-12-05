from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

import discord

from music.models import GuildPlayerState, PlayerStatus
from music.permissions import MusicPermissionError
from music.player import PlayerOperationError
from music.queue import QueueFullError
from music.sources.base import SourceError

if TYPE_CHECKING:
    from music.service import MusicService, QueuePageResult

logger = logging.getLogger(__name__)

DARK_EMBED_COLOR = 0x2B2D31

STATUS_LABELS: dict[PlayerStatus, str] = {
    PlayerStatus.IDLE: "⏹️ Idle",
    PlayerStatus.LOADING: "⏳ Loading...",
    PlayerStatus.PLAYING: "▶️ Playing",
    PlayerStatus.PAUSED: "⏸️ Paused",
    PlayerStatus.RECOVERING: "🔄 Recovering...",
}


def format_duration(seconds: int | None) -> str:
    if seconds is None or seconds < 0:
        return "Live / Unknown"
    mins, secs = divmod(int(seconds), 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def build_progress_bar(elapsed: int, duration: int, *, length: int = 12) -> str:
    if duration <= 0:
        return ""
    ratio = max(0.0, min(1.0, elapsed / duration))
    knob = min(length - 1, int(round(ratio * (length - 1))))
    bar = "".join("●" if i == knob else "━" if i < knob else "─" for i in range(length))
    return f"`{format_duration(elapsed)}` {bar} `{format_duration(duration)}`"


def build_player_embed(state: GuildPlayerState) -> discord.Embed:
    """Builds the modern dark Discord player embed from GuildPlayerState."""
    embed = discord.Embed(
        title="🎧 Yuka Music Player",
        colour=discord.Colour(DARK_EMBED_COLOR),
    )

    status_text = STATUS_LABELS.get(state.status, state.status.value.title())
    if state.status == PlayerStatus.IDLE and state.interrupted and state.current_track:
        status_text = "⏸️ Interrupted (Siap dilanjutkan)"

    track = state.current_track
    if track is not None:
        title_line = (
            f"**[{track.title}]({track.provider_page_url})**"
            if track.provider_page_url
            else f"**{track.title}**"
        )
        embed.description = f"{title_line}\noleh **{track.artist}**"
        if track.artwork_url and track.artwork_url.startswith("https://"):
            embed.set_thumbnail(url=track.artwork_url)

        embed.add_field(name="Status", value=status_text, inline=True)
        embed.add_field(
            name="Source",
            value=track.provider_name.capitalize(),
            inline=True,
        )
        embed.add_field(
            name="Requested By",
            value=track.requester_name,
            inline=True,
        )

        if track.duration_seconds is not None and track.duration_seconds > 0:
            elapsed = state.current_elapsed_seconds()
            if elapsed is not None and state.status in {
                PlayerStatus.PLAYING,
                PlayerStatus.PAUSED,
            }:
                progress_val = build_progress_bar(elapsed, track.duration_seconds)
            else:
                progress_val = f"`00:00` ─────────── `{format_duration(track.duration_seconds)}`"
            embed.add_field(name="Progress", value=progress_val, inline=False)
    else:
        embed.description = "Belum ada lagu yang diputar.\nGunakan `/play <judul atau URL resmi>` untuk mulai mendengarkan!"
        embed.add_field(name="Status", value=status_text, inline=True)

    embed.add_field(
        name="Queue",
        value=f"{len(state.queue)} lagu",
        inline=True,
    )
    embed.add_field(
        name="Volume",
        value=f"{state.volume}%",
        inline=True,
    )
    embed.add_field(
        name="Autoplay",
        value="ON ✨" if state.autoplay_enabled else "OFF",
        inline=True,
    )

    if state.queue:
        nxt = state.queue[0]
        dur_suffix = f" (`{format_duration(nxt.duration_seconds)}`)" if nxt.duration_seconds else ""
        embed.add_field(
            name="Up Next",
            value=f"**{nxt.title}** — {nxt.artist}{dur_suffix}",
            inline=False,
        )

    embed.set_footer(text="Kontrol musik terbuka untuk member di voice channel yang sama")
    return embed


def build_queue_embed(result: QueuePageResult) -> discord.Embed:
    state = result.state
    embed = discord.Embed(
        title="📜 Antrean Musik Server",
        colour=discord.Colour(DARK_EMBED_COLOR),
    )

    if state.current_track is not None:
        ct = state.current_track
        embed.add_field(
            name="Sedang Aktif",
            value=f"**{ct.title}** — {ct.artist} (`{format_duration(ct.duration_seconds)}`)",
            inline=False,
        )

    if not result.items:
        embed.description = "Antrean berikutnya masih kosong."
    else:
        lines: list[str] = []
        for idx, track in result.items:
            dur = format_duration(track.duration_seconds)
            lines.append(
                f"`{idx}.` **{track.title}** — {track.artist} (`{dur}`) • *{track.requester_name}*"
            )
        embed.description = "\n".join(lines)

    embed.set_footer(
        text=(
            f"Halaman {result.page}/{result.total_pages} • Total {len(state.queue)} lagu • "
            f"Autoplay: {'ON' if state.autoplay_enabled else 'OFF'}"
        )
    )
    return embed


class PlayerPanelView(discord.ui.View):
    """Interactive player controls wired through the shared MusicService."""

    def __init__(self, service: MusicService, state: GuildPlayerState) -> None:
        super().__init__(timeout=None)
        self._service = service
        self._sync_button_states(state)

    def _sync_button_states(self, state: GuildPlayerState) -> None:
        has_active_or_resumable = state.current_track is not None or len(state.queue) > 0
        is_playing = state.status == PlayerStatus.PLAYING

        if is_playing:
            self.pause_resume_btn.label = "Pause"
            self.pause_resume_btn.emoji = "⏸️"
            self.pause_resume_btn.style = discord.ButtonStyle.primary
            self.pause_resume_btn.disabled = False
        else:
            self.pause_resume_btn.label = "Resume"
            self.pause_resume_btn.emoji = "▶️"
            self.pause_resume_btn.style = discord.ButtonStyle.success
            self.pause_resume_btn.disabled = not has_active_or_resumable

        self.skip_btn.disabled = not has_active_or_resumable
        self.stop_btn.disabled = (
            state.status == PlayerStatus.IDLE
            and state.current_track is None
            and len(state.queue) == 0
        )

        self.autoplay_btn.label = "Autoplay: ON" if state.autoplay_enabled else "Autoplay: OFF"
        self.autoplay_btn.style = (
            discord.ButtonStyle.success if state.autoplay_enabled else discord.ButtonStyle.secondary
        )

    async def _check_not_stale(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Kontrol musik hanya tersedia di dalam server.", ephemeral=True
            )
            return False

        player = self._service.manager.get_existing(interaction.guild.id)
        if (
            player is not None
            and player.state.panel_message_id is not None
            and interaction.message is not None
            and interaction.message.id != player.state.panel_message_id
        ):
            await interaction.response.send_message(
                "Panel pemutar ini sudah kedaluwarsa. Gunakan panel terbaru atau `/nowplaying` ya!",
                ephemeral=True,
            )
            return False
        return True

    def _resolve_member(self, interaction: discord.Interaction) -> Any | None:
        if isinstance(interaction.user, discord.Member):
            return interaction.user
        if interaction.guild is not None:
            return interaction.guild.get_member(interaction.user.id)
        return None

    async def _handle_error(self, interaction: discord.Interaction, exc: Exception) -> None:
        if isinstance(
            exc,
            (MusicPermissionError, PlayerOperationError, SourceError, QueueFullError),
        ):
            msg = exc.user_message
        else:
            logger.exception("Unexpected error in player panel button")
            msg = "Terjadi kendala saat memproses tombol pemutar musik."

        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    @discord.ui.button(
        label="Pause",
        emoji="⏸️",
        style=discord.ButtonStyle.primary,
        custom_id="yuka:music:pause_resume",
    )
    async def pause_resume_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        if not await self._check_not_stale(interaction):
            return
        member = self._resolve_member(interaction)
        assert interaction.guild is not None
        try:
            player = await self._service.manager.get_or_create(interaction.guild.id)
            if player.state.status == PlayerStatus.PLAYING:
                new_state = await self._service.pause(guild=interaction.guild, member=member)
            else:
                new_state = await self._service.resume(
                    guild=interaction.guild,
                    member=member,
                    text_channel_id=interaction.channel_id,
                )
            self._sync_button_states(new_state)
            await interaction.response.edit_message(embed=build_player_embed(new_state), view=self)
        except Exception as exc:
            await self._handle_error(interaction, exc)

    @discord.ui.button(
        label="Skip",
        emoji="⏭️",
        style=discord.ButtonStyle.secondary,
        custom_id="yuka:music:skip",
    )
    async def skip_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        if not await self._check_not_stale(interaction):
            return
        member = self._resolve_member(interaction)
        try:
            await interaction.response.defer()
            _, new_state = await self._service.skip(guild=interaction.guild, member=member)
            self._sync_button_states(new_state)
            if interaction.message is not None:
                await interaction.message.edit(embed=build_player_embed(new_state), view=self)
        except Exception as exc:
            await self._handle_error(interaction, exc)

    @discord.ui.button(
        label="Stop",
        emoji="⏹️",
        style=discord.ButtonStyle.danger,
        custom_id="yuka:music:stop",
    )
    async def stop_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        if not await self._check_not_stale(interaction):
            return
        member = self._resolve_member(interaction)
        try:
            new_state = await self._service.stop(guild=interaction.guild, member=member)
            self._sync_button_states(new_state)
            await interaction.response.edit_message(embed=build_player_embed(new_state), view=self)
        except Exception as exc:
            await self._handle_error(interaction, exc)

    @discord.ui.button(
        label="Queue",
        emoji="📜",
        style=discord.ButtonStyle.secondary,
        custom_id="yuka:music:queue",
    )
    async def queue_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        member = self._resolve_member(interaction)
        try:
            page_res = await self._service.get_queue_page(
                guild=interaction.guild, member=member, page=1
            )
            await interaction.response.send_message(
                embed=build_queue_embed(page_res), ephemeral=True
            )
        except Exception as exc:
            await self._handle_error(interaction, exc)

    @discord.ui.button(
        label="Autoplay: OFF",
        emoji="♾️",
        style=discord.ButtonStyle.secondary,
        custom_id="yuka:music:autoplay",
    )
    async def autoplay_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        if not await self._check_not_stale(interaction):
            return
        member = self._resolve_member(interaction)
        try:
            _, new_state = await self._service.toggle_autoplay(
                guild=interaction.guild, member=member, enabled=None
            )
            self._sync_button_states(new_state)
            await interaction.response.edit_message(embed=build_player_embed(new_state), view=self)
        except Exception as exc:
            await self._handle_error(interaction, exc)


class PanelController:
    """Manages editing one active player panel per guild with rate-limit debouncing."""

    def __init__(
        self,
        bot: discord.Client,
        service: MusicService,
        *,
        min_edit_interval: float = 1.0,
    ) -> None:
        self._bot = bot
        self._service = service
        self._min_interval = min_edit_interval
        self._locks: dict[int, asyncio.Lock] = {}
        self._last_edit_at: dict[int, float] = {}

    def _lock_for(self, guild_id: int) -> asyncio.Lock:
        lock = self._locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[guild_id] = lock
        return lock

    async def send_or_replace_panel(
        self, channel: discord.abc.Messageable, state: GuildPlayerState
    ) -> discord.Message | None:
        async with self._lock_for(state.guild_id):
            embed = build_player_embed(state)
            view = PlayerPanelView(self._service, state)
            try:
                msg = await channel.send(embed=embed, view=view)
            except discord.HTTPException:
                logger.warning("Failed sending player panel | guild_id=%s", state.guild_id)
                return None

            player = self._service.manager.get_existing(state.guild_id)
            channel_id = getattr(channel, "id", None)
            if player is not None:
                player.set_panel_message_id(msg.id, text_channel_id=channel_id)
            self._last_edit_at[state.guild_id] = time.monotonic()
            return msg

    async def refresh_panel(self, state: GuildPlayerState) -> None:
        if state.panel_message_id is None or state.text_channel_id is None:
            return

        async with self._lock_for(state.guild_id):
            now = time.monotonic()
            elapsed = now - self._last_edit_at.get(state.guild_id, 0.0)
            if elapsed < self._min_interval:
                await asyncio.sleep(self._min_interval - elapsed)

            channel = self._bot.get_channel(state.text_channel_id)
            if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
                return

            partial_msg = channel.get_partial_message(state.panel_message_id)
            embed = build_player_embed(state)
            view = PlayerPanelView(self._service, state)
            try:
                await partial_msg.edit(embed=embed, view=view)
                self._last_edit_at[state.guild_id] = time.monotonic()
            except discord.NotFound:
                player = self._service.manager.get_existing(state.guild_id)
                if player is not None:
                    player.set_panel_message_id(None)
            except discord.HTTPException as exc:
                logger.warning(
                    "Rate limited or failed editing panel | guild_id=%s status=%s",
                    state.guild_id,
                    exc.status,
                )

    async def send_notice(self, guild_id: int, text_channel_id: int | None, message: str) -> None:
        if text_channel_id is None:
            return
        channel = self._bot.get_channel(text_channel_id)
        if isinstance(channel, discord.abc.Messageable):
            try:
                await channel.send(message)
            except discord.HTTPException:
                logger.debug(
                    "Could not send music notice to channel_id=%s in guild_id=%s",
                    text_channel_id,
                    guild_id,
                )
