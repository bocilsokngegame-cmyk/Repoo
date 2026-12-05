from __future__ import annotations

import logging
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from music.panel import (
    PanelController,
    PlayerPanelView,
    build_player_embed,
    build_queue_embed,
)
from music.permissions import MusicPermissionError
from music.player import PlayerOperationError
from music.queue import QueueFullError
from music.service import MusicService
from music.sources.base import SourceError

logger = logging.getLogger(__name__)


class MusicCommandsCog(commands.Cog, name="Music"):
    """Slash commands for Yuka Music Player — open to members in the same voice channel."""

    def __init__(
        self,
        bot: commands.Bot,
        service: MusicService,
        panel_controller: PanelController,
    ) -> None:
        self.bot = bot
        self._service = service
        self._panels = panel_controller

    @staticmethod
    def _member_from(interaction: discord.Interaction) -> discord.Member | None:
        if isinstance(interaction.user, discord.Member):
            return interaction.user
        if interaction.guild is not None:
            return interaction.guild.get_member(interaction.user.id)
        return None

    async def _reply_error(self, interaction: discord.Interaction, exc: Exception) -> None:
        if isinstance(
            exc,
            (MusicPermissionError, PlayerOperationError, SourceError, QueueFullError),
        ):
            text = exc.user_message
        else:
            logger.exception(
                "Unhandled error in music command | guild_id=%s",
                getattr(interaction.guild, "id", None),
            )
            text = "Terjadi kesalahan internal saat menjalankan perintah musik."

        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(name="join", description="Panggil Yuka masuk ke voice channel kamu")
    async def join_cmd(self, interaction: discord.Interaction) -> None:
        try:
            state = await self._service.join(
                guild=interaction.guild,
                member=self._member_from(interaction),
                text_channel_id=interaction.channel_id,
            )
            await interaction.response.send_message(
                f"🎧 Terhubung ke voice channel! Gunakan `/play` untuk memutar musik (Volume: `{state.volume}%`)."
            )
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(
        name="play",
        description="Putar atau tambahkan lagu dari Audius / sumber audio yang diizinkan",
    )
    @app_commands.describe(query="Judul lagu, nama artis, atau URL sumber resmi")
    async def play_cmd(self, interaction: discord.Interaction, query: str) -> None:
        await interaction.response.defer()
        try:
            result = await self._service.play(
                guild=interaction.guild,
                member=self._member_from(interaction),
                query=query,
                text_channel_id=interaction.channel_id,
            )
            if result.started_immediately or result.state.panel_message_id is None:
                embed = build_player_embed(result.state)
                view = PlayerPanelView(self._service, result.state)
                sent = await interaction.followup.send(embed=embed, view=view, wait=True)
                player = self._service.manager.get_existing(result.state.guild_id)
                if player is not None:
                    player.set_panel_message_id(sent.id, text_channel_id=interaction.channel_id)
            else:
                await interaction.followup.send(
                    f"➕ Ditambahkan ke antrean #{result.queue_position}: "
                    f"**{result.track.title}** — {result.track.artist}"
                )
                await self._panels.refresh_panel(result.state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="pause", description="Jeda lagu yang sedang diputar")
    async def pause_cmd(self, interaction: discord.Interaction) -> None:
        try:
            state = await self._service.pause(
                guild=interaction.guild, member=self._member_from(interaction)
            )
            await interaction.response.send_message("⏸️ Musik dijeda.", ephemeral=True)
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="resume", description="Lanjutkan lagu yang dijeda atau terputus")
    async def resume_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            state = await self._service.resume(
                guild=interaction.guild,
                member=self._member_from(interaction),
                text_channel_id=interaction.channel_id,
            )
            await interaction.followup.send("▶️ Pemutaran dilanjutkan.", ephemeral=True)
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="skip", description="Lewati lagu saat ini ke antrean berikutnya")
    async def skip_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        try:
            skipped, state = await self._service.skip(
                guild=interaction.guild, member=self._member_from(interaction)
            )
            title = skipped.title if skipped is not None else "lagu saat ini"
            await interaction.followup.send(f"⏭️ Melewati **{title}**.")
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="queue", description="Lihat daftar antrean musik server")
    @app_commands.describe(page="Nomor halaman antrean")
    async def queue_cmd(
        self,
        interaction: discord.Interaction,
        page: app_commands.Range[int, 1, 100] = 1,
    ) -> None:
        try:
            res = await self._service.get_queue_page(
                guild=interaction.guild,
                member=self._member_from(interaction),
                page=page,
            )
            await interaction.response.send_message(embed=build_queue_embed(res))
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(
        name="nowplaying",
        description="Tampilkan panel lagu yang sedang diputar beserta tombol kontrol",
    )
    async def nowplaying_cmd(self, interaction: discord.Interaction) -> None:
        try:
            state = await self._service.get_now_playing(
                guild=interaction.guild, member=self._member_from(interaction)
            )
            embed = build_player_embed(state)
            view = PlayerPanelView(self._service, state)
            await interaction.response.send_message(embed=embed, view=view)
            msg = await interaction.original_response()
            player = self._service.manager.get_existing(state.guild_id)
            if player is not None:
                player.set_panel_message_id(msg.id, text_channel_id=interaction.channel_id)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(
        name="autoplay",
        description="Aktifkan atau matikan rekomendasi lagu otomatis saat antrean habis",
    )
    @app_commands.describe(mode="Pilih on, off, atau kosongkan untuk toggle")
    async def autoplay_cmd(
        self,
        interaction: discord.Interaction,
        mode: Literal["on", "off"] | None = None,
    ) -> None:
        try:
            desired: bool | None = None if mode is None else (mode == "on")
            enabled, state = await self._service.toggle_autoplay(
                guild=interaction.guild,
                member=self._member_from(interaction),
                enabled=desired,
            )
            label = "AKTIF ✨" if enabled else "MATI"
            await interaction.response.send_message(f"♾️ Autoplay sekarang **{label}**.")
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="volume", description="Atur volume musik (0-100)")
    @app_commands.describe(level="Persentase volume dari 0 hingga 100")
    async def volume_cmd(
        self,
        interaction: discord.Interaction,
        level: app_commands.Range[int, 0, 100],
    ) -> None:
        try:
            state = await self._service.set_volume(
                guild=interaction.guild,
                member=self._member_from(interaction),
                volume=level,
            )
            await interaction.response.send_message(f"🔊 Volume diatur ke **{level}%**.")
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="stop", description="Hentikan musik dan bersihkan antrean saat ini")
    async def stop_cmd(self, interaction: discord.Interaction) -> None:
        try:
            state = await self._service.stop(
                guild=interaction.guild, member=self._member_from(interaction)
            )
            await interaction.response.send_message(
                "⏹️ Musik dihentikan dan antrean telah dibersihkan."
            )
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)

    @app_commands.command(name="leave", description="Putuskan koneksi Yuka dari voice channel")
    async def leave_cmd(self, interaction: discord.Interaction) -> None:
        try:
            state = await self._service.leave(
                guild=interaction.guild, member=self._member_from(interaction)
            )
            await interaction.response.send_message("👋 Yuka keluar dari voice channel.")
            await self._panels.refresh_panel(state)
        except Exception as exc:
            await self._reply_error(interaction, exc)
