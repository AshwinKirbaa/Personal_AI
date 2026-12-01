import asyncio
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

import pytest

from mail_agent.analysis import EmailAnalyzer, _classify, _detect_action, _importance
from mail_agent.discord_bot import DiscordAgent, render_alert
from mail_agent.extraction import (
    AttachmentExtractor,
    clean_email_text,
    is_tracking_or_boilerplate_url,
    parse_message,
    sanitize_html,
)
from mail_agent.gmail import SyncBatch
from mail_agent.models import (
    AnalyzedEmail,
    AttachmentMeta,
    EmailEnvelope,
    Importance,
    MailCategory,
    PendingAlert,
    StoredEmail,
)
from mail_agent.storage import Storage
from mail_agent.supervisor import Supervisor


NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


class FakeTransport:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.alerts = []
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def send_alert(self, channel_id: int, payload) -> str:
        if self.fail:
            raise ConnectionError("Discord network timeout")
        self.alerts.append((channel_id, payload))
        return f"discord-msg-{len(self.alerts)}"

    async def send_reply(self, channel_id: int, text: str) -> None:
        pass


class FakeAnalyzer:
    def __init__(self) -> None:
        self.calls = []

    async def analyze(self, message, *, thread_id, gmail_url, attachments=()):
        self.calls.append(message.message_id)
        cat = _classify(message)
        imp = _importance(cat, message.text)
        act = _detect_action(message.text)
        return AnalyzedEmail(
            message_id=message.message_id,
            thread_id=thread_id,
            category=cat,
            importance=imp,
            summary=f"Summary of {message.subject}",
            relevant_content=message.text,
            deadline=None,
            required_action=act,
            safety_warnings=(),
            attachment_findings=tuple(a.meta.filename for a in attachments),
            should_notify=True,
            gmail_url=gmail_url,
        )


class FakeGmail:
    def __init__(self, envelopes: list[EmailEnvelope]) -> None:
        self.envelopes = {e.message_id: e for e in envelopes}

    def fetch_message(self, message_id: str) -> EmailEnvelope:
        return self.envelopes[message_id]

    def changes_after(self, cursor: str) -> SyncBatch:
        return SyncBatch(tuple(self.envelopes.keys()), "cursor-2")

    def current_cursor(self) -> str:
        return "cursor-current"


def make_envelope(
    message_id: str,
    subject: str,
    text: str = "",
    html: str | None = None,
    sender: str = "noreply@example.com",
    attachments: tuple[AttachmentMeta, ...] = (),
) -> EmailEnvelope:
    return EmailEnvelope(
        message_id=message_id,
        thread_id=f"thread-{message_id}",
        history_id=f"h-{message_id}",
        sender=sender,
        recipients=("user@example.com",),
        subject=subject,
        received_at=NOW,
        text_body=text,
        html_body=html,
        attachments=attachments,
    )


# --- Tests for Deduplication ---

@pytest.mark.asyncio
async def test_persistent_exactly_once_deduplication(tmp_path: Path) -> None:
    db_path = tmp_path / "mail.sqlite3"
    storage = Storage.open(db_path)
    storage.initialize()

    env = make_envelope("msg-indeed-1", "Job recommendations", text="Apply now for this job.")
    gmail = FakeGmail([env])
    analyzer = FakeAnalyzer()
    extractor = AttachmentExtractor(max_bytes=20 * 1024 * 1024)
    transport = FakeTransport()
    discord = DiscordAgent(
        guild_id=1, channel_id=2, user_id=3,
        storage=storage, analyzer=analyzer, transport=transport
    )
    supervisor = Supervisor(
        gmail=gmail, storage=storage, analyzer=analyzer, extractor=extractor, discord=discord
    )

    # First polling cycle
    storage.advance_cursor("cursor-1", NOW)
    await supervisor.poll_once(NOW)
    assert len(analyzer.calls) == 1
    assert storage.pending_alert_count() == 1

    # Drain alerts (Discord delivery)
    assert await supervisor.drain_alerts_once(NOW) is True
    assert len(transport.alerts) == 1
    assert storage.pending_alert_count() == 0
    assert storage.is_message_delivered("msg-indeed-1") is True

    # Polling again with the same message should NOT re-process or re-deliver
    await supervisor.poll_once(NOW)
    assert len(analyzer.calls) == 1
    assert storage.pending_alert_count() == 0
    assert await supervisor.drain_alerts_once(NOW) is False
    assert len(transport.alerts) == 1


@pytest.mark.asyncio
async def test_concurrent_workers_atomic_claim(tmp_path: Path) -> None:
    db_path = tmp_path / "mail.sqlite3"
    storage = Storage.open(db_path)
    storage.initialize()

    msg_id = "concurrent-msg-1"
    # Worker 1 claims
    assert storage.claim_message_processing(msg_id, NOW) is True
    # Worker 2 simultaneously attempts to claim before lease expiry
    assert storage.claim_message_processing(msg_id, NOW + timedelta(minutes=1)) is False

    # After delivery
    storage.mark_message_delivered(msg_id, NOW)
    assert storage.claim_message_processing(msg_id, NOW + timedelta(minutes=10)) is False


@pytest.mark.asyncio
async def test_restart_after_delivered_does_not_repost(tmp_path: Path) -> None:
    db_path = tmp_path / "mail.sqlite3"
    storage = Storage.open(db_path)
    storage.initialize()

    env = make_envelope("msg-delivered-1", "Security alert", text="Security alert: password changed.")
    gmail = FakeGmail([env])
    analyzer = FakeAnalyzer()
    transport = FakeTransport()
    discord = DiscordAgent(
        guild_id=1, channel_id=2, user_id=3,
        storage=storage, analyzer=analyzer, transport=transport
    )
    supervisor = Supervisor(
        gmail=gmail, storage=storage, analyzer=analyzer, extractor=AttachmentExtractor(max_bytes=20 * 1024 * 1024), discord=discord
    )

    storage.advance_cursor("cursor-1", NOW)
    await supervisor.poll_once(NOW)
    await supervisor.drain_alerts_once(NOW)
    assert len(transport.alerts) == 1

    # Simulate restart by re-opening database with fresh supervisor instance
    storage_restart = Storage.open(db_path)
    transport_restart = FakeTransport()
    discord_restart = DiscordAgent(
        guild_id=1, channel_id=2, user_id=3,
        storage=storage_restart, analyzer=analyzer, transport=transport_restart
    )
    supervisor_restart = Supervisor(
        gmail=gmail, storage=storage_restart, analyzer=analyzer,
        extractor=AttachmentExtractor(max_bytes=20 * 1024 * 1024), discord=discord_restart
    )

    # Poll again after restart
    await supervisor_restart.poll_once(NOW)
    assert storage_restart.pending_alert_count() == 0
    assert await supervisor_restart.drain_alerts_once(NOW) is False
    assert len(transport_restart.alerts) == 0


@pytest.mark.asyncio
async def test_bounded_retry_on_discord_failure(tmp_path: Path) -> None:
    db_path = tmp_path / "mail.sqlite3"
    storage = Storage.open(db_path)
    storage.initialize()

    env = make_envelope("msg-fail-1", "Interview schedule", text="Choose a slot.")
    gmail = FakeGmail([env])
    analyzer = FakeAnalyzer()
    transport = FakeTransport(fail=True)  # Fails Discord delivery
    discord = DiscordAgent(
        guild_id=1, channel_id=2, user_id=3,
        storage=storage, analyzer=analyzer, transport=transport
    )
    supervisor = Supervisor(
        gmail=gmail, storage=storage, analyzer=analyzer, extractor=AttachmentExtractor(max_bytes=20 * 1024 * 1024), discord=discord
    )

    storage.advance_cursor("cursor-1", NOW)
    await supervisor.poll_once(NOW)

    # Attempt 1 fails and raises
    with pytest.raises(ConnectionError):
        await supervisor.drain_alerts_once(NOW)

    # Check alert was released for retry
    assert storage.pending_alert_count() == 1

    # Recover Discord transport
    transport.fail = False
    # Next drain succeeds after retry delay
    now_later = NOW + timedelta(minutes=2)
    assert await supervisor.drain_alerts_once(now_later) is True
    assert len(transport.alerts) == 1
    assert storage.is_message_delivered("msg-fail-1") is True


# --- Tests for MIME extraction and HTML cleaning ---

def test_indeed_promotional_email_cleaning_and_action() -> None:
    html = """
    <html>
      <head><style>.btn { color: red; }</style></head>
      <body>
        <!--[if !mso]><!-->
        <div style="display:none">Hidden preheader</div>
        <!--<![endif]-->
        <p>Hi Ashwin,</p>
        <p>Interested in web development? SIIKAA is offering a remote program for freshers.</p>
        <p>Salary: From ₹2,000 a month</p>
        <a href="https://cts.indeed.com/v3/H4sIAAAAAAAA_42Ry46iQBRA">View job</a>
        <a href="https://cts.indeed.com/v3/H4sIAAAAAAAA_apply">Apply now</a>
        <div class="footer">
          <p>Unsubscribe: https://cts.indeed.com/v3/unsubscribe</p>
          <p>Privacy Policy: https://cts.indeed.com/v3/privacy</p>
          <p>Terms of service</p>
          <p>Help Centre</p>
        </div>
      </body>
    </html>
    """
    cleaned = sanitize_html(html)
    assert "Interested in web development" in cleaned
    assert "cts.indeed.com" not in cleaned
    assert "Unsubscribe" not in cleaned
    assert "Privacy Policy" not in cleaned
    assert "Hidden preheader" not in cleaned

    # Check action detection
    action = _detect_action(cleaned)
    assert action == "Review program details and apply if interested"
    assert len(action) < 60
    assert "cts.indeed.com" not in action


def test_certificate_email_action_and_priority() -> None:
    raw = EmailMessage()
    raw["Message-ID"] = "<cert-1@example.com>"
    raw["Subject"] = "Wow, look at your certificate | Hack in Hills ’26"
    raw["From"] = "no-reply@unstop.com"
    raw["To"] = "me@example.com"
    raw.set_content(
        "Congratulations! Look at your certificate for Hack in Hills '26.\n"
        "Download the certificate at: https://unstop.com/certificate/view/123\n"
        "Unsubscribe: https://unstop.com/unsub"
    )

    parsed = parse_message(raw.as_bytes())
    cat = _classify(parsed)
    imp = _importance(cat, parsed.text)
    act = _detect_action(parsed.text)

    assert cat is MailCategory.PROMOTION
    assert imp is Importance.LOW  # Promotional certificate notification is LOW
    assert act == "Download the certificate"


def test_multipart_alternative_prefers_plain_text() -> None:
    raw = EmailMessage()
    raw["Message-ID"] = "<multi-1@example.com>"
    raw["Subject"] = "Multipart test"
    raw["From"] = "sender@example.com"
    raw.set_content("Real plain text content here.")
    raw.add_alternative("<p>HTML text content with tracking</p>", subtype="html")

    parsed = parse_message(raw.as_bytes())
    assert parsed.text == "Real plain text content here."


def test_quoted_replies_and_forward_headers_stripped() -> None:
    text = (
        "Here is my updated submission.\n\n"
        "On Mon, Nov 30, 2026 at 9:00 AM, Prof wrote:\n"
        "> Please submit your assignment by midnight.\n"
        "> Thank you."
    )
    cleaned = clean_email_text(text)
    assert "Here is my updated submission." in cleaned
    assert "Prof wrote" not in cleaned
    assert "Please submit your assignment" not in cleaned


def test_attachments_metadata_without_exposing_data() -> None:
    meta = AttachmentMeta(
        attachment_id="att-1",
        filename="resume.pdf",
        mime_type="application/pdf",
        size_bytes=1024,
    )
    email = StoredEmail(
        message_id="msg-att",
        thread_id="t-att",
        sender="hr@example.com",
        subject="Resume received",
        received_at=NOW,
        category=MailCategory.INTERVIEW,
        importance=Importance.MEDIUM,
        summary="Application received",
        relevant_content="We received your application.",
        gmail_url="https://mail.google.com/mail/u/0/#all/t-att",
        attachment_findings=("resume.pdf: Application resume",),
    )
    payload = render_alert(email)
    from mail_agent.discord_bot import render_details
    details = "\n".join(render_details(email))
    assert "resume.pdf: Application resume" in details
    assert "attachment_id" not in details


def test_discord_length_limits_and_multipart_labeling() -> None:
    huge_content = "Important details: " + ("word " * 1500)
    email = StoredEmail(
        message_id="msg-huge",
        thread_id="t-huge",
        sender="hr@example.com",
        subject="Huge email",
        received_at=NOW,
        category=MailCategory.INTERVIEW,
        importance=Importance.HIGH,
        summary="Huge summary",
        relevant_content=huge_content,
        gmail_url="https://mail.google.com/mail/u/0/#all/t-huge",
    )
    payload = render_alert(email, max_chunk_chars=1000)
    assert len(payload.chunks) == 1
    assert "Part 1 of" not in payload.chunks[0]
    assert payload.embed is not None
    assert payload.embed.total_chars() <= 6000
    assert all(len(val) <= 1024 for _, val, _ in payload.embed.fields)


def test_old_database_migrates_without_data_loss_or_reposting(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE emails (
            message_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            sender TEXT NOT NULL,
            subject TEXT NOT NULL,
            received_at TEXT NOT NULL,
            category TEXT NOT NULL,
            importance TEXT NOT NULL,
            summary TEXT NOT NULL,
            relevant_content TEXT NOT NULL,
            gmail_url TEXT NOT NULL,
            deadline TEXT,
            required_action TEXT,
            safety_warnings TEXT NOT NULL,
            attachment_findings TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE email_fts USING fts5(message_id UNINDEXED, content);
        CREATE TABLE sync_state (singleton INTEGER PRIMARY KEY, cursor TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE processed_messages (
            message_id TEXT PRIMARY KEY, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            first_seen_at TEXT NOT NULL, updated_at TEXT NOT NULL, leased_until TEXT
        );
        CREATE TABLE pending_alerts (
            message_id TEXT PRIMARY KEY, available_at TEXT NOT NULL, leased_until TEXT, attempts INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO emails VALUES ('legacy-1', 't-1', 'a@b.com', 'Legacy', '2026-11-01T10:00:00+00:00', 'personal', 'medium', 'Legacy summary', 'Legacy body', 'https://mail.google.com/mail/u/0/#all/t-1', NULL, NULL, '[]', '[]');
        INSERT INTO processed_messages VALUES ('legacy-1', 'DELIVERED', 1, '2026-11-01T10:00:00+00:00', '2026-11-01T10:00:00+00:00', NULL);
        """
    )
    conn.commit()
    conn.close()

    migrated = Storage.open(db_path)
    migrated.initialize()
    loaded = migrated.get_email("legacy-1")
    assert loaded is not None
    assert loaded.summary == "Legacy summary"
    assert migrated.is_message_delivered("legacy-1") is True
    assert migrated.pending_alert_count() == 0


def test_ambiguous_deadline_never_invents_year_2023_or_2024() -> None:
    from mail_agent.analysis import _sanitize_deadline

    invented = datetime(2023, 12, 12, 18, 0, tzinfo=UTC)
    dt, text = _sanitize_deadline(
        invented,
        "12 December",
        "Submit by 12 December",
        "Please submit by 12 December.",
        NOW,
    )
    assert dt is None
    assert text == "12 December — year not stated."
