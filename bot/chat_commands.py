from __future__ import annotations

import logging
from typing import Any, Literal

import discord
from discord import app_commands
from discord.ext import commands

from core.ai_engine import YukaAIEngine
from core.context import ConversationContextManager
from core.memory import OwnerMemoryService, UnsafeMemoryError
from core.owner_guard import (
    OWNER_ONLY_NOTICE,
    OwnerAccessDeniedError,
    OwnerGuard,
    OwnerOnlyView,
)
from database.models import MemoryCategory

logger = logging.getLogger(__name__)


class ConfirmClearMemoryView(OwnerOnlyView):
    """Owner-gated confirmation view for clearing all stored Yuka memories."""

    def __init__(self, guard: OwnerGuard, memory_service: OwnerMemoryService) -> None:
        super().__init__(guard, timeout=60.0)
        self._memory = memory_service

    @discord.ui.button(label="Ya, hapus semua", style=discord.ButtonStyle.danger)
    async def confirm_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        deleted = await self._memory.clear_memories(user_id=interaction.user.id)
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(
            content=f"🗑️ Berhasil menghapus **{deleted}** catatan memori owner.",
            view=self,
        )

    @discord.ui.button(label="Batal", style=discord.ButtonStyle.secondary)
    async def cancel_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(
            content="Penghapusan memori dibatalkan.",
            view=self,
        )


class ChatCommandsCog(commands.Cog, name="YukaAI"):
    """Owner-only AI chat and memory management slash commands."""

    memory_group = app_commands.Group(
        name="memory",
        description="Kelola memori jangka panjang Yuka-chan (khusus Owner)",
    )

    def __init__(
        self,
        bot: commands.Bot,
        *,
        guard: OwnerGuard,
        ai_engine: YukaAIEngine,
        memory_service: OwnerMemoryService,
        context_manager: ConversationContextManager,
    ) -> None:
        self.bot = bot
        self._guard = guard
        self._ai = ai_engine
        self._memory = memory_service
        self._context = context_manager

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self._guard.ensure_interaction(interaction):
            return True
        raise OwnerAccessDeniedError(OWNER_ONLY_NOTICE)

    async def cog_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, (OwnerAccessDeniedError, app_commands.CheckFailure)):
            msg = OWNER_ONLY_NOTICE
        else:
            logger.exception("Unhandled error in ChatCommandsCog")
            msg = "Terjadi kendala pada perintah Yuka AI."

        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(
        name="chat",
        description="Ngobrol dengan Yuka-chan (khusus Owner; musik tetap jalan!)",
    )
    @app_commands.describe(message="Pesan untuk Yuka-chan")
    async def chat_cmd(self, interaction: discord.Interaction, message: str) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        await interaction.response.defer()
        guild_id = interaction.guild.id if interaction.guild is not None else None
        channel_id = interaction.channel_id or interaction.user.id
        reply = await self._ai.generate_reply(
            user_id=interaction.user.id,
            channel_id=channel_id,
            guild_id=guild_id,
            message_text=message,
        )
        sender_name = interaction.user.display_name
        header = f"> **{sender_name}:** {message}\n\n"
        combined = f"{header}{reply}"
        if len(combined) <= 2000:
            await interaction.followup.send(combined)
        else:
            await interaction.followup.send(header[:2000])
            remaining = reply
            while remaining:
                await interaction.followup.send(remaining[:2000])
                remaining = remaining[2000:]

    @app_commands.command(
        name="clear_context",
        description="Bersihkan konteks percakapan pendek di channel ini (khusus Owner)",
    )
    async def clear_context_cmd(self, interaction: discord.Interaction) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        channel_id = interaction.channel_id or interaction.user.id
        self._context.clear_channel(user_id=interaction.user.id, channel_id=channel_id)
        await interaction.response.send_message(
            "✨ Riwayat obrolan pendek di channel ini sudah dibersihkan!",
            ephemeral=True,
        )

    @memory_group.command(name="list", description="Lihat daftar memori owner yang tersimpan")
    async def memory_list_cmd(self, interaction: discord.Interaction) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        records = await self._memory.list_memories(user_id=interaction.user.id)
        if not records:
            await interaction.response.send_message(
                "Belum ada memori jangka panjang yang disimpan.", ephemeral=True
            )
            return

        lines = [f"`#{r.id}` **[{r.category.value}]** — {r.content}" for r in records]
        body = "\n".join(lines)
        await interaction.response.send_message(
            f"📒 **Memori Yuka-chan ({len(records)} item):**\n{body[:1900]}",
            ephemeral=True,
        )

    @memory_group.command(name="add", description="Simpan catatan memori baru untuk Yuka")
    @app_commands.describe(
        category="Kategori memori",
        content="Isi memori (tanpa password/token/API key)",
    )
    async def memory_add_cmd(
        self,
        interaction: discord.Interaction,
        category: Literal["preference", "project", "status", "interest"],
        content: str,
    ) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        try:
            record = await self._memory.add_memory(
                user_id=interaction.user.id,
                category=MemoryCategory(category),
                content=content,
            )
            await interaction.response.send_message(
                f"✅ Memori `#{record.id}` disimpan di kategori **{record.category.value}**: {record.content}",
                ephemeral=True,
            )
        except UnsafeMemoryError as exc:
            await interaction.response.send_message(f"⚠️ {exc.user_message}", ephemeral=True)

    @memory_group.command(name="edit", description="Ubah isi memori berdasarkan ID")
    @app_commands.describe(memory_id="ID memori", content="Isi memori yang diperbarui")
    async def memory_edit_cmd(
        self, interaction: discord.Interaction, memory_id: int, content: str
    ) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        try:
            updated = await self._memory.edit_memory(
                user_id=interaction.user.id,
                memory_id=memory_id,
                content=content,
            )
            if updated is None:
                await interaction.response.send_message(
                    f"Memori `#{memory_id}` tidak ditemukan.", ephemeral=True
                )
                return
            await interaction.response.send_message(
                f"✏️ Memori `#{updated.id}` diperbarui: {updated.content}",
                ephemeral=True,
            )
        except UnsafeMemoryError as exc:
            await interaction.response.send_message(f"⚠️ {exc.user_message}", ephemeral=True)

    @memory_group.command(name="delete", description="Hapus satu memori berdasarkan ID")
    @app_commands.describe(memory_id="ID memori yang ingin dihapus")
    async def memory_delete_cmd(self, interaction: discord.Interaction, memory_id: int) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        removed = await self._memory.delete_memory(user_id=interaction.user.id, memory_id=memory_id)
        if not removed:
            await interaction.response.send_message(
                f"Memori `#{memory_id}` tidak ditemukan.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"🗑️ Memori `#{memory_id}` berhasil dihapus.", ephemeral=True
        )

    @memory_group.command(name="clear", description="Hapus seluruh memori yang tersimpan")
    async def memory_clear_cmd(self, interaction: discord.Interaction) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return

        view = ConfirmClearMemoryView(self._guard, self._memory)
        await interaction.response.send_message(
            "Yakin mau menghapus **semua** memori Yuka-chan?",
            view=view,
            ephemeral=True,
        )
