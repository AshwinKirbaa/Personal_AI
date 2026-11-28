
import asyncio
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from io import BytesIO

from mail_agent.analysis import EmailAnalyzer
from mail_agent.discord_bot import DiscordAgent
from mail_agent.extraction import (
    AttachmentExtractor,
    ParsedMessage,
    sanitize_html,
)
from mail_agent.gmail import GmailClient, HistoryExpired, gmail_url
from mail_agent.models import EmailEnvelope, StoredEmail
from mail_agent.storage import Storage


class Supervisor:
    def __init__(
        self,
        *,
        gmail: GmailClient,
        storage: Storage,
        analyzer: EmailAnalyzer,
        extractor: AttachmentExtractor,
        discord: DiscordAgent,
        poll_interval_seconds: int = 120,
        backfill_days: int = 30,
    ) -> None:
        self._gmail = gmail
        self._storage = storage
        self._analyzer = analyzer
        self._extractor = extractor
        self._discord = discord
        self._poll_interval = poll_interval_seconds
        self._backfill_days = backfill_days
        self._stop = asyncio.Event()

    async def poll_once(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)

        state = self._storage.get_sync_state()

        if state is None:
            await self._resync(now, notify_new=False)
            return

        try:
            batch = self._gmail.changes_after(state.cursor)
        except HistoryExpired:
            await self._resync(now, notify_new=True)
            return

        for message_id in dict.fromkeys(batch.message_ids):
            envelope = self._gmail.fetch_message(message_id)

            await self._process(
                envelope,
                state.cursor,
                notify=True,
                processed_at=now,
            )

        self._storage.advance_cursor(batch.next_cursor, now)

    async def _resync(
        self,
        now: datetime,
        *,
        notify_new: bool,
    ) -> None:
        since = now - timedelta(days=self._backfill_days)

        async for envelope in self._gmail.initial_backfill(since):
            await self._process(
                envelope,
                envelope.history_id,
                notify=notify_new,
                processed_at=now,
            )

        self._storage.advance_cursor(
            self._gmail.current_cursor(),
            now,
        )

    async def _process(
        self,
        envelope: EmailEnvelope,
        cursor: str,
        *,
        notify: bool,
        processed_at: datetime,
    ) -> None:
        parsed = _parsed_from_envelope(envelope)

        extracted = []

        for meta in envelope.attachments:
            if self._extractor.can_analyze(meta):
                content = self._gmail.fetch_attachment(
                    envelope.message_id,
                    meta.attachment_id,
                )
                extracted.append(
                    self._extractor.extract(meta, BytesIO(content))
                )
            else:
                extracted.append(
                    self._extractor.extract(meta, BytesIO())
                )

        analyzed = await self._analyzer.analyze(
            parsed,
            thread_id=envelope.thread_id,
            gmail_url=gmail_url(
                envelope.message_id,
                envelope.thread_id,
            ),
            attachments=tuple(extracted),
        )

        stored = StoredEmail(
            message_id=envelope.message_id,
            thread_id=envelope.thread_id,
            sender=envelope.sender,
            subject=envelope.subject,
            received_at=envelope.received_at,
            category=analyzed.category,
            importance=analyzed.importance,
            summary=analyzed.summary,
            relevant_content=analyzed.relevant_content,
            gmail_url=analyzed.gmail_url,
            deadline=analyzed.deadline,
            required_action=analyzed.required_action,
            safety_warnings=analyzed.safety_warnings,
            attachment_findings=analyzed.attachment_findings,
        )

        self._storage.save_processed_email(
            stored,
            cursor,
            alert_required=notify and analyzed.should_notify,
            available_at=processed_at,
        )

    async def drain_alerts_once(
        self,
        now: datetime | None = None,
    ) -> bool:
        now = now or datetime.now(UTC)

        alert = self._storage.claim_pending_alert(now)

        if alert is None:
            return False

        try:
            await self._discord.send_alert(alert)
        except Exception:
            self._storage.release_alert(
                alert.message_id,
                now + timedelta(minutes=1),
            )
            raise

        self._storage.complete_alert(alert.message_id)

        return True

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        await self._discord.start()

        try:
            while not self._stop.is_set():
                try:
                    await self.poll_once()

                    while await self.drain_alerts_once():
                        pass

                except ConnectionError:
                    pass

                try:
                    await asyncio.wait_for(
                        self._stop.wait(),
                        timeout=self._poll_interval,
                    )
                except TimeoutError:
                    pass

        finally:
            await self._discord.stop()


def _parsed_from_envelope(
    envelope: EmailEnvelope,
) -> ParsedMessage:
    raw = EmailMessage()
    raw["Message-ID"] = envelope.message_id
    raw["From"] = envelope.sender
    raw["Subject"] = envelope.subject

    text = envelope.text_body.strip()

    if not text and envelope.html_body:
        text = sanitize_html(envelope.html_body)

    return ParsedMessage(
        message_id=envelope.message_id,
        subject=envelope.subject,
        sender=envelope.sender,
        recipients=envelope.recipients,
        text=text,
        attachments=envelope.attachments,
        raw=raw,
    )
