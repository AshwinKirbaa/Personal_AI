
import asyncio
import inspect
import logging
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from io import BytesIO

logger = logging.getLogger("mail_agent.supervisor")

from mail_agent.analysis import EmailAnalyzer
from mail_agent.discord_bot import DiscordAgent
from mail_agent.extraction import (
    AttachmentExtractor,
    ParsedMessage,
    clean_email_text,
    sanitize_html,
)
from mail_agent.gmail import GmailClient, HistoryExpired, MessageNotFound, gmail_url, is_deliverable_inbox
from mail_agent.inference import InferenceError
from mail_agent.models import EmailEnvelope, Importance, MailCategory, StoredEmail
from mail_agent.safety import detect_signals, mask_sensitive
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
        max_inference_attempts: int = 3,
        inference_backoff_base: float = 1.0,
        delivery_mode: str = "important",
    ) -> None:
        self._gmail = gmail
        self._storage = storage
        self._analyzer = analyzer
        self._extractor = extractor
        self._discord = discord
        self._poll_interval = poll_interval_seconds
        self._backfill_days = backfill_days
        self._max_inference_attempts = max_inference_attempts
        self._inference_backoff_base = inference_backoff_base
        self._delivery_mode = delivery_mode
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

        counts = {
            "inbox_seen": 0,
            "delivered": 0,
            "excluded_non_inbox": 0,
            "duplicate": 0,
            "missing_deleted": 0,
            "analysis_fallback": 0,
            "retrying": 0,
            "failed": 0,
        }
        retried_ids: set[str] = set()

        for retry_id, retry_notify in self._storage.get_retryable_messages(
            now, max_attempts=self._max_inference_attempts
        ):
            retried_ids.add(retry_id)
            try:
                envelope = self._gmail.fetch_message(retry_id)
            except MessageNotFound:
                logger.info(
                    "Skipping missing/deleted Gmail message %s (disappeared before processing)",
                    retry_id,
                )
                counts["missing_deleted"] += 1
                continue
            outcome = await self._process(
                envelope,
                state.cursor,
                notify=retry_notify,
                processed_at=now,
            )
            if outcome != "excluded_non_inbox":
                counts["inbox_seen"] += 1
            counts[outcome] += 1

        for message_id in dict.fromkeys(batch.message_ids):
            if message_id in retried_ids:
                continue
            try:
                envelope = self._gmail.fetch_message(message_id)
            except MessageNotFound:
                logger.info(
                    "Skipping missing/deleted Gmail message %s (disappeared before processing)",
                    message_id,
                )
                counts["missing_deleted"] += 1
                continue
            outcome = await self._process(
                envelope,
                state.cursor,
                notify=True,
                processed_at=now,
            )
            if outcome != "excluded_non_inbox":
                counts["inbox_seen"] += 1
            counts[outcome] += 1

        self._storage.advance_cursor(batch.next_cursor, now)
        logger.info(
            "Poll cycle heartbeat: inbox_seen=%d delivered=%d excluded_non_inbox=%d duplicate=%d missing_deleted=%d analysis_fallback=%d retrying=%d failed=%d",
            counts["inbox_seen"],
            counts["delivered"],
            counts["excluded_non_inbox"],
            counts["duplicate"],
            counts["missing_deleted"],
            counts["analysis_fallback"],
            counts["retrying"],
            counts["failed"],
        )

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
    ) -> str:
        if self._delivery_mode == "all_inbox" and not is_deliverable_inbox(envelope.label_ids):
            return "excluded_non_inbox"

        while not self._stop.is_set():
            if not self._storage.claim_message_processing(
                envelope.message_id,
                processed_at,
                max_attempts=self._max_inference_attempts,
            ):
                return "duplicate"

            try:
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

                analyze_kwargs: dict[str, object] = {
                    "thread_id": envelope.thread_id,
                    "gmail_url": gmail_url(
                        envelope.message_id,
                        envelope.thread_id,
                    ),
                    "attachments": tuple(extracted),
                }
                if "received_at" in inspect.signature(self._analyzer.analyze).parameters:
                    analyze_kwargs["received_at"] = envelope.received_at
                analyzed = await self._analyzer.analyze(parsed, **analyze_kwargs)

                stored = StoredEmail(
                    message_id=envelope.message_id,
                    thread_id=envelope.thread_id,
                    sender=envelope.sender,
                    subject=envelope.subject,
                    received_at=envelope.received_at,
                    category=analyzed.category,
                    importance=analyzed.importance,
                    title=analyzed.title,
                    objective=analyzed.objective,
                    why_it_matters=analyzed.why_it_matters,
                    key_points=analyzed.key_points,
                    summary=analyzed.summary,
                    relevant_content=analyzed.relevant_content,
                    gmail_url=analyzed.gmail_url,
                    deadline=analyzed.deadline,
                    deadline_text=analyzed.deadline_text,
                    deadline_evidence=analyzed.deadline_evidence,
                    required_action=analyzed.required_action,
                    outcome=analyzed.outcome,
                    risks_or_uncertainties=analyzed.risks_or_uncertainties,
                    detail_points=analyzed.detail_points,
                    safety_warnings=analyzed.safety_warnings,
                    attachment_findings=analyzed.attachment_findings,
                )

                alert_needed = notify and (
                    self._delivery_mode == "all_inbox" or analyzed.should_notify
                )
                self._storage.save_processed_email(
                    stored,
                    cursor,
                    alert_required=alert_needed,
                    available_at=processed_at,
                )
                if not alert_needed:
                    self._storage.mark_message_completed(envelope.message_id, processed_at)
                return "delivered"
            except (InferenceError, TimeoutError) as exc:
                attempts = self._storage.get_message_attempts(envelope.message_id)
                if attempts < self._max_inference_attempts:
                    delay = self._inference_backoff_base * (2 ** (attempts - 1))
                    next_retry_at = processed_at + timedelta(seconds=delay)
                    self._storage.mark_message_retry(
                        envelope.message_id,
                        processed_at,
                        next_retry_at,
                        notify=notify,
                    )
                    logger.warning(
                        "Transient inference failure for message %s (attempt %d/%d, %s); retrying in %.1fs",
                        envelope.message_id,
                        attempts,
                        self._max_inference_attempts,
                        type(exc).__name__,
                        delay,
                    )
                    if delay > 0:
                        try:
                            await asyncio.wait_for(self._stop.wait(), timeout=delay)
                            return "retrying"
                        except TimeoutError:
                            pass
                    continue
                if self._delivery_mode == "all_inbox":
                    parsed_fallback = _parsed_from_envelope(envelope)
                    signals = detect_signals(parsed_fallback)
                    excerpt = mask_sensitive(parsed_fallback.text.strip()[:240])
                    key_points = [
                        f"From: {mask_sensitive(envelope.sender)}",
                        f"Received: {envelope.received_at.isoformat()}",
                    ]
                    if excerpt:
                        key_points.append(f"Excerpt: {excerpt}")
                    fallback_email = StoredEmail(
                        message_id=envelope.message_id,
                        thread_id=envelope.thread_id,
                        sender=envelope.sender,
                        subject=envelope.subject,
                        received_at=envelope.received_at,
                        category=MailCategory.UNKNOWN,
                        importance=Importance.HIGH if signals.has_urgent_language else Importance.MEDIUM,
                        title=(envelope.subject or "Email without a subject").splitlines()[0][:256],
                        objective="Automatic analysis was unavailable. Open the original email for complete details.",
                        why_it_matters="Delivered in all_inbox mode without full AI analysis.",
                        key_points=tuple(key_points),
                        summary="Automatic analysis was unavailable.",
                        relevant_content=excerpt or "Open the original email for complete details.",
                        gmail_url=gmail_url(envelope.message_id, envelope.thread_id),
                        deadline=None,
                        deadline_text="Not determined",
                        required_action="Review the original email.",
                        risks_or_uncertainties=("AI analysis failed; details may be incomplete.",),
                    )
                    self._storage.save_processed_email(
                        fallback_email,
                        cursor,
                        alert_required=notify,
                        available_at=processed_at,
                    )
                    if not notify:
                        self._storage.mark_message_completed(envelope.message_id, processed_at)
                    logger.warning(
                        "Delivered fallback card for message %s after %d failed analysis attempts (%s)",
                        envelope.message_id,
                        attempts,
                        type(exc).__name__,
                    )
                    return "analysis_fallback"

                self._storage.mark_message_failed(envelope.message_id, processed_at)
                logger.error(
                    "Dead-lettered message %s after %d attempts (%s)",
                    envelope.message_id,
                    attempts,
                    type(exc).__name__,
                )
                return "failed"
            except Exception:
                if self._delivery_mode == "all_inbox":
                    parsed_fallback = _parsed_from_envelope(envelope)
                    signals = detect_signals(parsed_fallback)
                    excerpt = mask_sensitive(parsed_fallback.text.strip()[:240])
                    key_points = [
                        f"From: {mask_sensitive(envelope.sender)}",
                        f"Received: {envelope.received_at.isoformat()}",
                    ]
                    if excerpt:
                        key_points.append(f"Excerpt: {excerpt}")
                    fallback_email = StoredEmail(
                        message_id=envelope.message_id,
                        thread_id=envelope.thread_id,
                        sender=envelope.sender,
                        subject=envelope.subject,
                        received_at=envelope.received_at,
                        category=MailCategory.UNKNOWN,
                        importance=Importance.HIGH if signals.has_urgent_language else Importance.MEDIUM,
                        title=(envelope.subject or "Email without a subject").splitlines()[0][:256],
                        objective="Automatic analysis was unavailable. Open the original email for complete details.",
                        why_it_matters="Delivered in all_inbox mode without full AI analysis.",
                        key_points=tuple(key_points),
                        summary="Automatic analysis was unavailable.",
                        relevant_content=excerpt or "Open the original email for complete details.",
                        gmail_url=gmail_url(envelope.message_id, envelope.thread_id),
                        deadline=None,
                        deadline_text="Not determined",
                        required_action="Review the original email.",
                        risks_or_uncertainties=("AI analysis failed; details may be incomplete.",),
                    )
                    self._storage.save_processed_email(
                        fallback_email,
                        cursor,
                        alert_required=notify,
                        available_at=processed_at,
                    )
                    if not notify:
                        self._storage.mark_message_completed(envelope.message_id, processed_at)
                    logger.warning(
                        "Delivered fallback card for message %s after %d failed analysis attempts (%s)",
                        envelope.message_id,
                        attempts,
                        type(exc).__name__,
                    )
                    return "analysis_fallback"

                self._storage.mark_message_failed(envelope.message_id, processed_at)
                raise
        return "retrying"

    async def drain_alerts_once(
        self,
        now: datetime | None = None,
    ) -> bool:
        now = now or datetime.now(UTC)

        alert = self._storage.claim_pending_alert(now)

        if alert is None:
            return False

        if alert.attempts > 3:
            self._storage.complete_alert(alert.message_id)
            self._storage.mark_message_failed(alert.message_id, now)
            return True

        try:
            await self._discord.send_alert(alert)
        except Exception:
            self._storage.release_alert(
                alert.message_id,
                now + timedelta(minutes=1),
            )
            raise

        self._storage.complete_alert(alert.message_id)
        self._storage.mark_message_delivered(alert.message_id, now)

        return True

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        logger.info("Supervisor starting run loop")
        await self._discord.start()

        backoff = 1.0
        max_backoff = 300.0

        try:
            while not self._stop.is_set():
                try:
                    await self.poll_once()

                    while await self.drain_alerts_once():
                        pass

                    # Reset backoff on successful loop
                    backoff = 1.0

                except ConnectionError as exc:
                    # Bounded exponential backoff on network failures
                    backoff = min(backoff * 2, max_backoff)
                    logger.warning("Network connection failure during poll cycle (backing off %.1fs): %s", backoff, exc)
                    try:
                        await asyncio.wait_for(
                            self._stop.wait(),
                            timeout=min(backoff, self._poll_interval),
                        )
                    except TimeoutError:
                        pass
                    continue
                except Exception as exc:
                    logger.exception("Unexpected error during poll cycle: %s", exc)
                    raise

                try:
                    await asyncio.wait_for(
                        self._stop.wait(),
                        timeout=self._poll_interval,
                    )
                except TimeoutError:
                    pass

        finally:
            logger.info("Supervisor stopping run loop")
            await self._discord.stop()


def _parsed_from_envelope(
    envelope: EmailEnvelope,
) -> ParsedMessage:
    raw = EmailMessage()
    raw["Message-ID"] = envelope.message_id
    raw["From"] = envelope.sender
    raw["Subject"] = envelope.subject

    text = clean_email_text(envelope.text_body.strip())

    if not text and envelope.html_body:
        text = sanitize_html(envelope.html_body)

    # Bound content before sending to AI analysis
    text = text[:10_000]

    return ParsedMessage(
        message_id=envelope.message_id,
        subject=envelope.subject,
        sender=envelope.sender,
        recipients=envelope.recipients,
        text=text,
        attachments=envelope.attachments,
        raw=raw,
    )
