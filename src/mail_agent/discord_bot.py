import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from mail_agent.analysis import Answer, EmailAnalyzer
from mail_agent.models import Importance, MailCategory, PendingAlert, StoredEmail
from mail_agent.safety import mask_sensitive
from mail_agent.storage import Storage


@dataclass(frozen=True)
class DiscordEmbed:
    title: str
    description: str
    color: int
    fields: tuple[tuple[str, str, bool], ...]
    timestamp: datetime
    footer: str

    def total_chars(self) -> int:
        return (
            len(self.title)
            + len(self.description)
            + sum(len(name) + len(value) for name, value, _ in self.fields)
            + len(self.footer)
        )


@dataclass(frozen=True)
class DiscordPayload:
    chunks: tuple[str, ...]
    button_label: str
    button_url: str
    embed: DiscordEmbed | None = None
    details_button_label: str = "Show details"
    details_custom_id: str = ""


class DiscordTransport(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def send_alert(self, channel_id: int, payload: DiscordPayload) -> str: ...
    async def send_reply(self, channel_id: int, text: str) -> None: ...


def _embed_color(email: StoredEmail) -> int:
    if email.importance is Importance.CRITICAL or email.category in {
        MailCategory.SECURITY,
        MailCategory.SUSPICIOUS,
    }:
        return 0xE74C3C  # Red
    if (
        email.category is MailCategory.DEADLINE
        or email.deadline is not None
        or email.required_action
    ):
        return 0xE67E22  # Orange
    if email.category in {MailCategory.INTERNSHIP, MailCategory.INTERVIEW}:
        return 0x3498DB  # Blue
    if email.category in {
        MailCategory.PERSONAL,
        MailCategory.ACCOUNT,
        MailCategory.LOGIN,
    }:
        return 0x9B59B6  # Purple
    if email.category in {MailCategory.PROMOTION, MailCategory.SPAM} or (
        email.importance is Importance.LOW
    ):
        return 0x95A5A6  # Grey
    return 0x2ECC71  # Green


def _format_ist(dt: datetime) -> str:
    from datetime import timedelta, timezone
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ist_tz: Any = ZoneInfo("Asia/Kolkata")
    except ZoneInfoNotFoundError:
        ist_tz = timezone(timedelta(hours=5, minutes=30), "IST")
    ist_dt = dt.astimezone(ist_tz)
    return f"{ist_dt.strftime('%d %B %Y, %I:%M %p')} IST"


def _format_deadline(email: StoredEmail) -> str:
    if email.deadline_text:
        text = mask_sensitive(email.deadline_text.strip())
        if email.deadline is not None and "ist" not in text.lower() and "+05:30" not in text:
            return f"{text} • {_format_ist(email.deadline)}"[:1024]
        return text[:1024]
    if email.deadline is not None:
        return _format_ist(email.deadline)
    return "Not specified"


def render_alert(email: StoredEmail, max_chunk_chars: int = 1900) -> DiscordPayload:
    title = mask_sensitive((email.title or email.summary or "Email notification").splitlines()[0])[:256]
    header = mask_sensitive(
        f"**{email.category.value.upper()} · {email.importance.value.upper()}**\n"
        f"**From:** {email.sender}\n"
        f"**Subject:** {email.subject}"
    )[:4096]

    objective = mask_sensitive(email.objective or email.summary or "Review this email.")[:1024]
    why_it_matters = mask_sensitive(
        email.why_it_matters or f"{email.category.value.capitalize()} email from {email.sender}."
    )[:1024]

    points = list(email.key_points)[:6]
    if not points:
        fallback_lines = [
            line.strip(" -*\u2022\t")
            for line in email.relevant_content.splitlines()
            if line.strip(" -*\u2022\t")
        ]
        points = fallback_lines[:4] or [email.summary]
    key_points_text = mask_sensitive("\n".join(f"• {p}" for p in points))[:1024]

    action = mask_sensitive(email.required_action or "No action required.")[:1024]
    deadline = _format_deadline(email)[:1024]

    fields: list[tuple[str, str, bool]] = [
        ("🎯 OBJECTIVE", objective, False),
        ("💡 WHY IT MATTERS", why_it_matters, False),
        ("📌 KEY POINTS", key_points_text, False),
        ("✅ WHAT YOU NEED TO DO", action, False),
        ("⏰ DEADLINE", deadline, False),
    ]
    if email.outcome:
        fields.append(("🏆 OUTCOME", mask_sensitive(email.outcome)[:1024], False))

    risks = list(email.risks_or_uncertainties) + [
        w for w in email.safety_warnings if w not in email.risks_or_uncertainties
    ]
    if risks:
        risks_text = mask_sensitive("\n".join(f"• {r}" for r in risks))[:1024]
        fields.append(("⚠️ RISKS / UNCERTAINTIES", risks_text, False))

    footer = f"Gmail Assistant • Message ID {email.message_id}"[:2048]
    embed = DiscordEmbed(
        title=title,
        description=header,
        color=_embed_color(email),
        fields=tuple(fields[:25]),
        timestamp=email.received_at,
        footer=footer,
    )
    single_chunk = mask_sensitive(f"**{title}**\n{header}")[:max_chunk_chars]
    return DiscordPayload(
        chunks=(single_chunk,),
        button_label="Open in Gmail",
        button_url=email.gmail_url,
        embed=embed,
        details_button_label="Show details",
        details_custom_id=f"mail_details:{email.message_id}",
    )


def render_details(email: StoredEmail, max_chunk_chars: int = 1900) -> tuple[str, ...]:
    sections: list[str] = [f"**Details — {email.title or email.subject}**"]
    if email.detail_points:
        sections.append("\n".join(f"• {p}" for p in email.detail_points))
    elif email.relevant_content:
        sections.append(email.relevant_content)
    if email.attachment_findings:
        sections.append("**Attachments:**\n" + "\n".join(f"• {a}" for a in email.attachment_findings))
    full_text = mask_sensitive("\n\n".join(sections)).strip()
    if len(full_text) <= max_chunk_chars:
        return (full_text,)
    return tuple(
        full_text[i : i + max_chunk_chars]
        for i in range(0, len(full_text), max_chunk_chars)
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
            setter(self.handle_ask, self.handle_status, self.handle_details)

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

    async def handle_details(
        self, guild_id: int | None, channel_id: int, user_id: int, custom_id: str
    ) -> tuple[str, ...] | None:
        if not self.authorized(guild_id, channel_id, user_id):
            return None
        if not custom_id.startswith("mail_details:"):
            return None
        message_id = custom_id.split(":", 1)[1]
        email = self._storage.get_email(message_id)
        if email is None:
            return ("Email details are no longer available.",)
        return render_details(email)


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
        self._details_handler: Any = None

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

        @self._client.event
        async def on_interaction(interaction) -> None:
            if interaction.type != discord.InteractionType.component:
                return
            custom_id = (interaction.data or {}).get("custom_id", "")
            if not custom_id.startswith("mail_details:") or self._details_handler is None:
                return
            await interaction.response.defer(ephemeral=True)
            chunks = await self._details_handler(
                interaction.guild_id,
                interaction.channel_id,
                interaction.user.id,
                custom_id,
            )
            if chunks is None:
                await interaction.followup.send("Not authorized.", ephemeral=True)
                return
            for chunk in chunks:
                await interaction.followup.send(chunk, ephemeral=True)

    def set_handlers(self, ask_handler: Any, status_handler: Any, details_handler: Any = None) -> None:
        self._ask_handler = ask_handler
        self._status_handler = status_handler
        self._details_handler = details_handler

    async def start(self) -> None:
        self._task = asyncio.create_task(self._client.start(self._token))

    async def stop(self) -> None:
        await self._client.close()
        if self._task:
            await self._task

    async def send_alert(self, channel_id: int, payload: DiscordPayload) -> str:
        channel = self._client.get_channel(channel_id) or await self._client.fetch_channel(channel_id)
        view = self._discord.ui.View(timeout=None)
        view.add_item(
            self._discord.ui.Button(
                label=payload.button_label,
                url=payload.button_url,
            )
        )
        if payload.details_custom_id:
            view.add_item(
                self._discord.ui.Button(
                    label=payload.details_button_label,
                    style=self._discord.ButtonStyle.secondary,
                    custom_id=payload.details_custom_id,
                )
            )
        if payload.embed is not None:
            eb = payload.embed
            embed = self._discord.Embed(
                title=eb.title,
                description=eb.description,
                color=eb.color,
                timestamp=eb.timestamp,
            )
            for name, value, inline in eb.fields:
                embed.add_field(name=name, value=value, inline=inline)
            embed.set_footer(text=eb.footer)
            first = await channel.send(embed=embed, view=view)
        else:
            first = await channel.send(payload.chunks[0], view=view)
        return str(first.id)

    async def send_reply(self, channel_id: int, text: str) -> None:
        channel = self._client.get_channel(channel_id) or await self._client.fetch_channel(channel_id)
        await channel.send(text[:2000])
