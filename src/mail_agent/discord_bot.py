import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

from mail_agent.analysis import Answer, EmailAnalyzer
from mail_agent.models import PendingAlert, StoredEmail
from mail_agent.safety import mask_sensitive
from mail_agent.storage import Storage


@dataclass(frozen=True)
class DiscordPayload:
    chunks: tuple[str, ...]
    button_label: str
    button_url: str


class DiscordTransport(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def send_alert(self, channel_id: int, payload: DiscordPayload) -> str: ...
    async def send_reply(self, channel_id: int, text: str) -> None: ...


def render_alert(email: StoredEmail, max_chunk_chars: int = 1900) -> DiscordPayload:
    deadline = email.deadline.date().isoformat() if email.deadline else "None detected"
    action = email.required_action or "None detected"
    warning = "; ".join(email.safety_warnings) or "None detected"
    header = mask_sensitive(
        f"**{email.category.value.upper()} · {email.importance.value.upper()}**\n"
        f"From: {email.sender}\nSubject: {email.subject}\n"
        f"Deadline: {deadline}\nAction: {action}\nSafety warning: {warning}\n"
    )
    body = mask_sensitive(
        f"\nSummary: {email.summary}\n\nRelevant content:\n{email.relevant_content}\n"
        f"\nAttachments:\n{chr(10).join(email.attachment_findings) or 'None'}"
    )
    available = max(1, max_chunk_chars - len(header) - 1)
    raw_chunks = [
        body[index : index + available]
        for index in range(0, max(1, len(body)), available)
    ]
    if len(raw_chunks) > 1:
        total = len(raw_chunks)
        chunks = tuple(
            (f"{header}*(Part {i+1} of {total})*\n{part}")[:max_chunk_chars]
            for i, part in enumerate(raw_chunks)
        )
    else:
        chunks = ((header + "\n" + raw_chunks[0])[:max_chunk_chars],)
    return DiscordPayload(
        chunks=chunks,
        button_label="Open original in Gmail",
        button_url=email.gmail_url,
    )


class DiscordAgent:
    def __init__(
        self,
        *,
        guild_id: int,
        channel_id: int,
        user_id: int,
        storage: Storage,
        analyzer: EmailAnalyzer,
        transport: DiscordTransport,
    ) -> None:
        self._guild_id = guild_id
        self._channel_id = channel_id
        self._user_id = user_id
        self._storage = storage
        self._analyzer = analyzer
        self._transport = transport
        setter = getattr(transport, "set_handlers", None)
        if setter:
            setter(self.handle_ask, self.handle_status)

    def authorized(self, guild_id: int | None, channel_id: int, user_id: int) -> bool:
        return (
            guild_id == self._guild_id
            and channel_id == self._channel_id
            and user_id == self._user_id
        )

    async def start(self) -> None:
        await self._transport.start()

    async def stop(self) -> None:
        await self._transport.stop()

    async def send_alert(self, alert: PendingAlert) -> str:
        email = self._storage.get_email(alert.message_id)
        if email is None:
            raise KeyError(f"email not found for pending alert: {alert.message_id}")
        return await self._transport.send_alert(self._channel_id, render_alert(email))

    async def handle_ask(
        self,
        guild_id: int | None,
        channel_id: int,
        user_id: int,
        question: str,
    ) -> Answer | None:
        if not self.authorized(guild_id, channel_id, user_id):
            return None
        evidence = self._storage.search(question, limit=5)
        answer = await self._analyzer.answer(question, evidence)
        sources = "\n".join(answer.citations)
        text = answer.text + (f"\n\nSources:\n{sources}" if sources else "")
        await self._transport.send_reply(channel_id, text)
        return answer

    async def handle_status(
        self, guild_id: int | None, channel_id: int, user_id: int
    ) -> str | None:
        if not self.authorized(guild_id, channel_id, user_id):
            return None
        status = "Email agent is online."
        await self._transport.send_reply(channel_id, status)
        return status


class DiscordPyTransport:
    def __init__(self, token: str) -> None:
        import discord

        self._discord = discord
        self._token = token
        self._client = discord.Client(intents=discord.Intents.none())
        self._tree = discord.app_commands.CommandTree(self._client)
        self._task: asyncio.Task[None] | None = None
        self._ask_handler: Any = None
        self._status_handler: Any = None

        @self._tree.command(name="mail-ask", description="Ask about indexed email")
        async def mail_ask(interaction, question: str) -> None:
            if self._ask_handler is None:
                return
            await interaction.response.defer(ephemeral=True)
            result = await self._ask_handler(
                interaction.guild_id, interaction.channel_id, interaction.user.id, question
            )
            await interaction.followup.send(
                "Answered in the configured private channel." if result else "Not authorized.",
                ephemeral=True,
            )

        @self._tree.command(name="mail-status", description="Show email agent status")
        async def mail_status(interaction) -> None:
            if self._status_handler is None:
                return
            await interaction.response.defer(ephemeral=True)
            result = await self._status_handler(
                interaction.guild_id, interaction.channel_id, interaction.user.id
            )
            await interaction.followup.send(result or "Not authorized.", ephemeral=True)

        @self._client.event
        async def on_ready() -> None:
            await self._tree.sync()

    def set_handlers(self, ask_handler: Any, status_handler: Any) -> None:
        self._ask_handler = ask_handler
        self._status_handler = status_handler

    async def start(self) -> None:
        self._task = asyncio.create_task(self._client.start(self._token))

    async def stop(self) -> None:
        await self._client.close()
        if self._task:
            await self._task

    async def send_alert(self, channel_id: int, payload: DiscordPayload) -> str:
        channel = self._client.get_channel(channel_id) or await self._client.fetch_channel(channel_id)
        view = self._discord.ui.View()
        view.add_item(
            self._discord.ui.Button(
                label=payload.button_label,
                url=payload.button_url,
            )
        )
        first = await channel.send(payload.chunks[0], view=view)
        for chunk in payload.chunks[1:]:
            await channel.send(chunk)
        return str(first.id)

    async def send_reply(self, channel_id: int, text: str) -> None:
        channel = self._client.get_channel(channel_id) or await self._client.fetch_channel(channel_id)
        await channel.send(text[:2000])
