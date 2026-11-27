from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_agent.extraction import AttachmentExtractor
from mail_agent.gmail import HistoryExpired, SyncBatch
from mail_agent.models import (
    AnalyzedEmail,
    AttachmentMeta,
    EmailEnvelope,
    Importance,
    MailCategory,
)
from mail_agent.storage import Storage
from mail_agent.supervisor import Supervisor


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


def envelope(message_id: str, *, attachment: AttachmentMeta | None = None) -> EmailEnvelope:
    return EmailEnvelope(
        message_id=message_id,
        thread_id=f"thread-{message_id}",
        history_id=f"h-{message_id}",
        sender="jobs@example.com",
        recipients=("me@example.com",),
        subject="Internship interview",
        received_at=NOW,
        text_body="Choose a slot",
        html_body=None,
        attachments=(attachment,) if attachment else (),
    )


class FakeGmail:
    def __init__(self, backfill=(), changes: SyncBatch | Exception | None = None) -> None:
        self.backfill = list(backfill)
        self.changes = changes or SyncBatch((), "live-cursor")
        self.messages = {item.message_id: item for item in self.backfill}
        self.attachment_calls: list[tuple[str, str]] = []
        self.backfill_since = []

    async def initial_backfill(self, since):
        self.backfill_since.append(since)
        for item in self.backfill:
            yield item

    def current_cursor(self) -> str:
        return "current-cursor"

    def changes_after(self, cursor: str) -> SyncBatch:
        if isinstance(self.changes, Exception):
            raise self.changes
        return self.changes

    def fetch_message(self, message_id: str) -> EmailEnvelope:
        return self.messages[message_id]

    def fetch_attachment(self, message_id: str, attachment_id: str) -> bytes:
        self.attachment_calls.append((message_id, attachment_id))
        return b"attachment text"


class FakeAnalyzer:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.active = 0
        self.max_active = 0
        self.calls = []

    async def analyze(self, message, *, thread_id, gmail_url, attachments=()):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.calls.append((message.message_id, attachments))
        try:
            if self.fail:
                raise RuntimeError("model unavailable")
            return AnalyzedEmail(
                message_id=message.message_id,
                thread_id=thread_id,
                category=MailCategory.INTERNSHIP,
                importance=Importance.HIGH,
                summary="Interview invitation",
                relevant_content=message.text,
                deadline=None,
                required_action="Choose a slot",
                safety_warnings=(),
                attachment_findings=tuple(
                    f"{item.meta.filename}: {item.text or item.disposition.value}"
                    for item in attachments
                ),
                should_notify=True,
                gmail_url=gmail_url,
            )
        finally:
            self.active -= 1


class FakeDiscord:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.alerts = []
        self.started = False

    async def start(self):
        self.started = True

    async def stop(self):
        self.started = False

    async def send_alert(self, alert):
        if self.fail:
            raise ConnectionError("discord offline")
        self.alerts.append(alert.message_id)
        return f"discord-{alert.message_id}"


def storage(tmp_path: Path) -> Storage:
    store = Storage.open(tmp_path / "mail.sqlite3")
    store.initialize()
    return store


def supervisor(tmp_path: Path, gmail, analyzer=None, discord=None):
    store = storage(tmp_path)
    return (
        Supervisor(
            gmail=gmail,
            storage=store,
            analyzer=analyzer or FakeAnalyzer(),
            extractor=AttachmentExtractor(max_bytes=20 * 1024 * 1024),
            discord=discord or FakeDiscord(),
            poll_interval_seconds=120,
            backfill_days=30,
        ),
        store,
    )


@pytest.mark.asyncio
async def test_first_run_backfills_30_days_silently_and_sets_live_cursor(tmp_path: Path) -> None:
    gmail = FakeGmail([envelope("old-1"), envelope("old-2")])
    app, store = supervisor(tmp_path, gmail)

    await app.poll_once(NOW)

    assert (NOW - gmail.backfill_since[0]).days == 30
    assert store.get_sync_state().cursor == "current-cursor"
    assert store.pending_alert_count() == 0
    assert len(store.search("interview", 10)) == 2


@pytest.mark.asyncio
async def test_live_catchup_saves_then_delivers_exactly_once(tmp_path: Path) -> None:
    gmail = FakeGmail([])
    app, store = supervisor(tmp_path, gmail)
    await app.poll_once(NOW)
    live = envelope("new-1")
    gmail.messages[live.message_id] = live
    gmail.changes = SyncBatch((live.message_id, live.message_id), "next-cursor")

    await app.poll_once(NOW)
    assert store.pending_alert_count() == 1
    assert await app.drain_alerts_once(NOW) is True
    assert await app.drain_alerts_once(NOW) is False
    assert store.get_sync_state().cursor == "next-cursor"


@pytest.mark.asyncio
async def test_analysis_failure_does_not_advance_cursor(tmp_path: Path) -> None:
    gmail = FakeGmail([])
    app, store = supervisor(tmp_path, gmail)
    await app.poll_once(NOW)
    live = envelope("new-1")
    gmail.messages[live.message_id] = live
    gmail.changes = SyncBatch((live.message_id,), "must-not-commit")
    app._analyzer = FakeAnalyzer(fail=True)

    with pytest.raises(RuntimeError, match="model unavailable"):
        await app.poll_once(NOW)

    assert store.get_sync_state().cursor == "current-cursor"


@pytest.mark.asyncio
async def test_discord_failure_releases_alert_for_retry(tmp_path: Path) -> None:
    gmail = FakeGmail([])
    discord = FakeDiscord(fail=True)
    app, store = supervisor(tmp_path, gmail, discord=discord)
    await app.poll_once(NOW)
    live = envelope("new-1")
    gmail.messages[live.message_id] = live
    gmail.changes = SyncBatch((live.message_id,), "cursor")
    await app.poll_once(NOW)

    with pytest.raises(ConnectionError):
        await app.drain_alerts_once(NOW)

    assert store.pending_alert_count() == 1


@pytest.mark.asyncio
async def test_unsafe_attachment_is_not_downloaded(tmp_path: Path) -> None:
    unsafe = AttachmentMeta(
        attachment_id="bad", filename="run.exe", mime_type="application/octet-stream", size_bytes=10
    )
    gmail = FakeGmail([envelope("m1", attachment=unsafe)])
    app, _ = supervisor(tmp_path, gmail)

    await app.poll_once(NOW)

    assert gmail.attachment_calls == []


@pytest.mark.asyncio
async def test_expired_history_resyncs_and_notifies_only_new_messages(tmp_path: Path) -> None:
    gmail = FakeGmail([envelope("old")])
    app, store = supervisor(tmp_path, gmail)
    await app.poll_once(NOW)
    new = envelope("new")
    gmail.backfill = [envelope("old"), new]
    gmail.messages[new.message_id] = new
    gmail.changes = HistoryExpired("expired")

    await app.poll_once(NOW)

    assert store.pending_alert_count() == 1
    assert store.get_email("new") is not None


@pytest.mark.asyncio
async def test_burst_is_processed_sequentially(tmp_path: Path) -> None:
    gmail = FakeGmail([])
    analyzer = FakeAnalyzer()
    app, _ = supervisor(tmp_path, gmail, analyzer=analyzer)
    await app.poll_once(NOW)
    messages = [envelope(f"m{i}") for i in range(20)]
    gmail.messages.update({item.message_id: item for item in messages})
    gmail.changes = SyncBatch(tuple(item.message_id for item in messages), "burst-end")

    await app.poll_once(NOW)

    assert analyzer.max_active == 1
    assert len(analyzer.calls) == 20


@pytest.mark.asyncio
async def test_run_polls_immediately_and_recovers_after_network_failure(tmp_path: Path) -> None:
    discord = FakeDiscord()
    app, _ = supervisor(tmp_path, FakeGmail([]), discord=discord)
    app._poll_interval = 0.001
    calls = 0

    async def poll():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("offline")
        app.request_stop()

    app.poll_once = poll

    await app.run()

    assert calls == 2
    assert discord.started is False


@pytest.mark.asyncio
async def test_run_stops_and_propagates_authorization_failure(tmp_path: Path) -> None:
    discord = FakeDiscord()
    app, _ = supervisor(tmp_path, FakeGmail([]), discord=discord)

    async def poll():
        raise PermissionError("Gmail authorization revoked")

    app.poll_once = poll

    with pytest.raises(PermissionError, match="revoked"):
        await app.run()

    assert discord.started is False

