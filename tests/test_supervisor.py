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


@pytest.mark.asyncio
async def test_startup_timeout_followed_by_success_is_retried_without_duplicate_notification(
    tmp_path: Path,
) -> None:
    from mail_agent.inference import InferenceError

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app, store = supervisor(tmp_path, gmail, discord=discord)
    app._inference_backoff_base = 0.0
    await app.poll_once(NOW)

    m1 = envelope("m1")
    gmail.messages["m1"] = m1
    gmail.changes = SyncBatch(("m1",), "cursor-2")

    attempts = 0
    original_analyze = app._analyzer.analyze

    async def flaky_analyze(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise InferenceError("llama-server startup timed out")
        return await original_analyze(*args, **kwargs)

    app._analyzer.analyze = flaky_analyze

    await app.poll_once(NOW)
    while await app.drain_alerts_once(NOW):
        pass

    assert attempts == 2
    assert store.get_email("m1") is not None
    assert len(discord.alerts) == 1

    # Subsequent poll must not duplicate notification
    gmail.changes = SyncBatch(("m1",), "cursor-3")
    await app.poll_once(NOW)
    while await app.drain_alerts_once(NOW):
        pass
    assert len(discord.alerts) == 1


@pytest.mark.asyncio
async def test_permanent_inference_failure_dead_letters_and_processes_later_messages(
    tmp_path: Path, caplog
) -> None:
    import logging
    from mail_agent.inference import InferenceError

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app, store = supervisor(tmp_path, gmail, discord=discord)
    app._inference_backoff_base = 0.0
    app._poll_interval = 0.001
    await app.poll_once(NOW)

    m1 = envelope("m1")
    m2 = envelope("m2")
    gmail.messages.update({"m1": m1, "m2": m2})
    gmail.changes = SyncBatch(("m1", "m2"), "cursor-2")

    original_analyze = app._analyzer.analyze

    async def failing_for_m1(parsed, *args, **kwargs):
        if parsed.message_id == "m1":
            raise InferenceError("llama-server startup timed out")
        return await original_analyze(parsed, *args, **kwargs)

    app._analyzer.analyze = failing_for_m1

    with caplog.at_level(logging.INFO, logger="mail_agent.supervisor"):
        await app.poll_once(NOW)
        while await app.drain_alerts_once(NOW):
            pass

    assert store.get_email("m1") is None
    assert store.get_email("m2") is not None
    assert len(discord.alerts) == 1
    assert store.get_message_attempts("m1") == 3
    row = store._db.execute(
        "SELECT status FROM processed_messages WHERE message_id = 'm1'"
    ).fetchone()
    assert row["status"] == "FAILED"
    assert "Poll cycle heartbeat: inbox_seen=2 delivered=1 excluded_non_inbox=0 duplicate=0 missing_deleted=0 analysis_fallback=0 retrying=0 failed=1" in caplog.text


@pytest.mark.asyncio
async def test_failed_work_survives_restart_and_cursor_advancement(tmp_path: Path) -> None:
    from mail_agent.inference import InferenceError

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app1, store1 = supervisor(tmp_path, gmail, discord=discord)
    await app1.poll_once(NOW)

    m1 = envelope("m1")
    gmail.messages["m1"] = m1
    # Simulate persisted RETRY state after cursor already advanced past m1
    store1.claim_message_processing("m1", NOW)
    store1.mark_message_retry("m1", NOW, NOW, notify=True)
    store1.advance_cursor("cursor-advanced", NOW)

    # New Supervisor instance after restart, Gmail returns no new changes
    gmail.changes = SyncBatch((), "cursor-advanced")
    app2, store2 = supervisor(tmp_path, gmail, discord=discord)
    app2._inference_backoff_base = 0.0

    await app2.poll_once(NOW)
    while await app2.drain_alerts_once(NOW):
        pass

    assert store2.get_email("m1") is not None
    assert len(discord.alerts) == 1


@pytest.mark.asyncio
async def test_supervisor_run_continues_after_permanent_inference_failure(tmp_path: Path) -> None:
    from mail_agent.inference import InferenceError

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app, store = supervisor(tmp_path, gmail, discord=discord)
    app._inference_backoff_base = 0.0
    app._poll_interval = 0.001
    await app.poll_once(NOW)

    m1 = envelope("m1")
    gmail.messages["m1"] = m1
    gmail.changes = SyncBatch(("m1",), "cursor-2")

    async def always_fail(*args, **kwargs):
        raise InferenceError("llama-server startup timed out")

    app._analyzer.analyze = always_fail

    polls = 0
    original_poll = app.poll_once

    async def counted_poll():
        nonlocal polls
        polls += 1
        await original_poll()
        if polls >= 2:
            app.request_stop()

    app.poll_once = counted_poll
    await app.run()

    assert polls == 2
    assert discord.started is False


@pytest.mark.asyncio
async def test_all_inbox_delivers_all_categories_and_excludes_sent_draft_spam_trash(
    tmp_path: Path, caplog
) -> None:
    import logging

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app, store = supervisor(tmp_path, gmail, discord=discord)
    app._delivery_mode = "all_inbox"
    await app.poll_once(NOW)

    # 4 deliverable Inbox categories (even with should_notify=False)
    e_primary = envelope("p1").model_copy(update={"label_ids": ("INBOX", "CATEGORY_PERSONAL")})
    e_promo = envelope("p2").model_copy(update={"label_ids": ("INBOX", "CATEGORY_PROMOTIONS")})
    e_social = envelope("p3").model_copy(update={"label_ids": ("INBOX", "CATEGORY_SOCIAL")})
    e_updates = envelope("p4").model_copy(update={"label_ids": ("INBOX", "CATEGORY_UPDATES")})
    # 4 excluded non-inbox/sent/draft/spam/trash
    e_sent = envelope("x1").model_copy(update={"label_ids": ("SENT",)})
    e_draft = envelope("x2").model_copy(update={"label_ids": ("DRAFT",)})
    e_spam = envelope("x3").model_copy(update={"label_ids": ("INBOX", "SPAM")})
    e_trash = envelope("x4").model_copy(update={"label_ids": ("INBOX", "TRASH")})
    e_no_inbox = envelope("x5").model_copy(update={"label_ids": ("CATEGORY_UPDATES",)})

    for item in (e_primary, e_promo, e_social, e_updates, e_sent, e_draft, e_spam, e_trash, e_no_inbox):
        gmail.messages[item.message_id] = item
    gmail.changes = SyncBatch(
        ("p1", "p2", "p3", "p4", "x1", "x2", "x3", "x4", "x5"),
        "cursor-all-inbox",
    )

    original_analyze = app._analyzer.analyze

    async def low_promo_analyze(parsed, **kwargs):
        res = await original_analyze(parsed, **kwargs)
        return res.model_copy(update={"should_notify": False})

    app._analyzer.analyze = low_promo_analyze

    with caplog.at_level(logging.INFO, logger="mail_agent.supervisor"):
        await app.poll_once(NOW)
        while await app.drain_alerts_once(NOW):
            pass

    assert len(discord.alerts) == 4
    assert set(discord.alerts) == {"p1", "p2", "p3", "p4"}
    assert store.get_sync_state().cursor == "cursor-all-inbox"
    assert "excluded_non_inbox=5" in caplog.text


@pytest.mark.asyncio
async def test_all_inbox_permanent_ai_failure_sends_safe_fallback_card(tmp_path: Path) -> None:
    from mail_agent.inference import InferenceError

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app, store = supervisor(tmp_path, gmail, discord=discord)
    app._delivery_mode = "all_inbox"
    app._inference_backoff_base = 0.0
    await app.poll_once(NOW)

    m1 = envelope("fb1").model_copy(
        update={
            "label_ids": ("INBOX",),
            "text_body": "Your OTP 654321 for login.",
        }
    )
    gmail.messages["fb1"] = m1
    gmail.changes = SyncBatch(("fb1",), "cursor-fb")

    async def always_fail(*args, **kwargs):
        raise InferenceError("model crashed")

    app._analyzer.analyze = always_fail

    await app.poll_once(NOW)
    while await app.drain_alerts_once(NOW):
        pass

    assert len(discord.alerts) == 1
    saved = store.get_email("fb1")
    assert saved is not None
    assert saved.deadline_text == "Not determined"
    assert saved.required_action == "Review the original email."
    assert "654321" not in "\n".join(saved.key_points)


@pytest.mark.asyncio
async def test_missing_deleted_message_is_skipped_and_batch_continues(
    tmp_path: Path, caplog
) -> None:
    import logging
    from mail_agent.gmail import MessageNotFound

    gmail = FakeGmail([])
    discord = FakeDiscord()
    app, store = supervisor(tmp_path, gmail, discord=discord)
    app._delivery_mode = "all_inbox"
    await app.poll_once(NOW)

    m_valid = envelope("m-valid").model_copy(update={"label_ids": ("INBOX",)})
    gmail.messages["m-valid"] = m_valid
    gmail.changes = SyncBatch(("1a23fec9f43bb15a", "m-valid"), "cursor-after-404")

    original_fetch = gmail.fetch_message

    def fetch_with_404(mid: str):
        if mid == "1a23fec9f43bb15a":
            raise MessageNotFound(mid)
        return original_fetch(mid)

    gmail.fetch_message = fetch_with_404

    with caplog.at_level(logging.INFO, logger="mail_agent.supervisor"):
        await app.poll_once(NOW)
        while await app.drain_alerts_once(NOW):
            pass

    assert discord.alerts == ["m-valid"]
    assert store.get_sync_state().cursor == "cursor-after-404"
    assert store.get_email("1a23fec9f43bb15a") is None
    assert "missing_deleted=1" in caplog.text

    # Restart does not retry the missing message
    gmail.changes = SyncBatch((), "cursor-after-404")
    app2, _ = supervisor(tmp_path, gmail, discord=discord)
    await app2.poll_once(NOW)
    assert discord.alerts == ["m-valid"]

