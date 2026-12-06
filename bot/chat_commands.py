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
    OwnerOnlyModal,
    OwnerOnlyView,
)
from core.personality import (
    MAX_PERSONALITY_LENGTH,
    OwnerPersonalityService,
    UnsafePersonalityError,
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


class EditPersonalityModal(OwnerOnlyModal):
    """Owner-only modal editor for customizing Yuka-chan's speaking style."""

    def __init__(
        self,
        guard: OwnerGuard,
        personality_service: OwnerPersonalityService,
        current_text: str | None = None,
    ) -> None:
        super().__init__(guard, title="Edit Kepribadian Yuka-chan")
        self._personality = personality_service
        self.custom_input: discord.ui.TextInput[Any] = discord.ui.TextInput(
            label="Gaya Bicara & Kepribadian Tambahan",
            style=discord.TextStyle.paragraph,
            placeholder=(
                "Contoh: Gaya chat santai ala WA, agak usil kalau bahas game, "
                "sering ingatkan istirahat..."
            ),
            default=current_text or "",
            required=True,
            max_length=MAX_PERSONALITY_LENGTH,
        )
        self.add_item(self.custom_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            saved = await self._personality.set_personality(
                user_id=interaction.user.id,
                custom_text=self.custom_input.value,
            )
            await interaction.response.send_message(
                f"✨ Kepribadian tambahan Yuka berhasil disimpan!\n```\n{saved[:1500]}\n```",
                ephemeral=True,
            )
        except UnsafePersonalityError as exc:
            await interaction.response.send_message(f"⚠️ {exc.user_message}", ephemeral=True)


class PersonalityControlView(OwnerOnlyView):
    """Owner-only buttons to edit via modal or reset custom personality."""

    def __init__(
        self,
        guard: OwnerGuard,
        personality_service: OwnerPersonalityService,
    ) -> None:
        super().__init__(guard, timeout=180.0)
        self._personality = personality_service

    @discord.ui.button(label="Edit via Popup", emoji="✏️", style=discord.ButtonStyle.primary)
    async def edit_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        current = await self._personality.get_personality(user_id=interaction.user.id)
        modal = EditPersonalityModal(self._guard, self._personality, current_text=current)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Reset ke Default", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def reset_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button[Any]
    ) -> None:
        await self._personality.reset_personality(user_id=interaction.user.id)
        await interaction.response.edit_message(
            content="🔄 Kepribadian Yuka sudah dikembalikan ke setelan bawaan **Default v2.2**.",
            view=self,
        )


class ChatCommandsCog(commands.Cog, name="YukaAI"):
    """Owner-only AI chat, personality, and memory management slash commands."""

    memory_group = app_commands.Group(
        name="memory",
        description="Kelola memori jangka panjang Yuka-chan (khusus Owner)",
    )
    personality_group = app_commands.Group(
        name="personality",
        description="Lihat, ubah, atau reset gaya kepribadian Yuka-chan (khusus Owner)",
    )

    def __init__(
        self,
        bot: commands.Bot,
        *,
        guard: OwnerGuard,
        ai_engine: YukaAIEngine,
        memory_service: OwnerMemoryService,
        context_manager: ConversationContextManager,
        personality_service: OwnerPersonalityService | None = None,
    ) -> None:
        self.bot = bot
        self._guard = guard
        self._ai = ai_engine
        self._memory = memory_service
        self._context = context_manager
        self._personality = personality_service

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

    @personality_group.command(
        name="edit",
        description="Ubah gaya bicara/kepribadian tambahan Yuka (kosongkan untuk buka popup editor)",
    )
    @app_commands.describe(
        instruksi="Instruksi gaya bicara tambahan (opsional; kosongkan untuk buka popup multi-baris)"
    )
    async def personality_edit_cmd(
        self, interaction: discord.Interaction, instruksi: str | None = None
    ) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return
        if self._personality is None:
            await interaction.response.send_message(
                "Layanan kepribadian belum aktif.", ephemeral=True
            )
            return

        if instruksi is None:
            current = await self._personality.get_personality(user_id=interaction.user.id)
            modal = EditPersonalityModal(self._guard, self._personality, current_text=current)
            await interaction.response.send_modal(modal)
            return

        try:
            saved = await self._personality.set_personality(
                user_id=interaction.user.id,
                custom_text=instruksi,
            )
            await interaction.response.send_message(
                f"✨ Kepribadian tambahan Yuka berhasil disimpan!\n```\n{saved[:1500]}\n```",
                ephemeral=True,
            )
        except UnsafePersonalityError as exc:
            await interaction.response.send_message(f"⚠️ {exc.user_message}", ephemeral=True)

    @personality_group.command(
        name="view",
        description="Lihat pengaturan kepribadian tambahan Yuka yang sedang aktif",
    )
    async def personality_view_cmd(self, interaction: discord.Interaction) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return
        if self._personality is None:
            await interaction.response.send_message(
                "Layanan kepribadian belum aktif.", ephemeral=True
            )
            return

        current = await self._personality.get_personality(user_id=interaction.user.id)
        view = PersonalityControlView(self._guard, self._personality)
        if current:
            body = f"🎭 **Kepribadian Tambahan Yuka yang Aktif:**\n```\n{current[:1500]}\n```"
        else:
            body = (
                "🎭 Saat ini memakai kepribadian bawaan **Default v2.2** "
                "(belum ada tambahan kustom)."
            )
        await interaction.response.send_message(body, view=view, ephemeral=True)

    @personality_group.command(
        name="reset",
        description="Kembalikan kepribadian Yuka ke setelan bawaan Default v2.2",
    )
    async def personality_reset_cmd(self, interaction: discord.Interaction) -> None:
        if not self._guard.ensure_interaction(interaction):
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
            return
        if self._personality is None:
            await interaction.response.send_message(
                "Layanan kepribadian belum aktif.", ephemeral=True
            )
            return

        removed = await self._personality.reset_personality(user_id=interaction.user.id)
        if removed:
            await interaction.response.send_message(
                "🔄 Kepribadian tambahan dihapus; Yuka kembali ke setelan bawaan **Default v2.2**.",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                "ℹ️ Kepribadian Yuka memang sudah dalam setelan bawaan **Default v2.2**.",
                ephemeral=True,
            )
