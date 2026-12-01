from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_agent.analysis import Answer
from mail_agent.discord_bot import DiscordAgent, render_alert
from mail_agent.models import Importance, MailCategory, PendingAlert, StoredEmail


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


def stored(content: str = "Choose a slot. OTP 482913") -> StoredEmail:
    return StoredEmail(
        message_id="m1",
        thread_id="t1",
        sender="jobs@example.com",
        subject="Interview",
        received_at=NOW,
        category=MailCategory.INTERVIEW,
        importance=Importance.HIGH,
        summary="Interview invitation",
        relevant_content=content,
        gmail_url="https://mail.google.com/mail/u/0/#all/t1",
        deadline=datetime(2026, 11, 30, tzinfo=UTC),
        required_action="Choose a slot",
        safety_warnings=("sender domain is unusual",),
        attachment_findings=("offer.pdf: Interview at 10 AM",),
    )


class FakeStore:
    def __init__(self, evidence: list[StoredEmail] | None = None) -> None:
        self.evidence = evidence or []
        self.search_calls: list[tuple[str, int]] = []
        self.get_calls: list[str] = []

    def search(self, query: str, limit: int) -> list[StoredEmail]:
        self.search_calls.append((query, limit))
        return self.evidence

    def get_email(self, message_id: str) -> StoredEmail | None:
        self.get_calls.append(message_id)
        return next((item for item in self.evidence if item.message_id == message_id), None)


class FakeAnalyzer:
    def __init__(self, answer: Answer) -> None:
        self.answer_value = answer
        self.calls: list[tuple[str, list[StoredEmail]]] = []

    async def answer(self, question: str, evidence: list[StoredEmail]) -> Answer:
        self.calls.append((question, evidence))
        return self.answer_value


class FakeTransport:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.alerts = []
        self.replies: list[tuple[int, str]] = []
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def send_alert(self, channel_id: int, payload) -> str:
        if self.fail:
            raise ConnectionError("Discord unavailable")
        self.alerts.append((channel_id, payload))
        return "discord-message-1"

    async def send_reply(self, channel_id: int, text: str) -> None:
        self.replies.append((channel_id, text))


def agent(store: FakeStore, analyzer: FakeAnalyzer, transport: FakeTransport) -> DiscordAgent:
    return DiscordAgent(
        guild_id=10,
        channel_id=20,
        user_id=30,
        storage=store,
        analyzer=analyzer,
        transport=transport,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "guild,channel,user",
    [(11, 20, 30), (10, 21, 30), (10, 20, 31), (None, 20, 30)],
)
async def test_unauthorized_context_discloses_nothing_and_does_no_work(
    guild, channel, user
) -> None:
    store = FakeStore([stored()])
    analyzer = FakeAnalyzer(Answer(text="secret", citations=()))
    transport = FakeTransport()
    bot = agent(store, analyzer, transport)

    result = await bot.handle_ask(guild, channel, user, "What is the deadline?")

    assert result is None
    assert store.search_calls == []
    assert analyzer.calls == []
    assert transport.replies == []


def test_render_alert_contains_relevant_content_and_safe_gmail_button() -> None:
    payload = render_alert(stored())

    assert payload.embed is not None
    assert "Interview invitation" in payload.embed.title
    field_map = {name: val for name, val, _ in payload.embed.fields}
    assert "Choose a slot" in field_map["✅ WHAT YOU NEED TO DO"]
    assert "sender domain is unusual" in field_map["⚠️ RISKS / UNCERTAINTIES"]
    assert "482913" not in payload.embed.description
    assert "482913" not in "\n".join(field_map.values())
    assert payload.button_label == "Open in Gmail"
    assert payload.button_url == "https://mail.google.com/mail/u/0/#all/t1"
    assert payload.details_button_label == "Show details"
    assert payload.details_custom_id == "mail_details:m1"


def test_long_alert_chunks_preserve_action_deadline_and_warning() -> None:
    payload = render_alert(stored("x" * 5000), max_chunk_chars=500)

    assert len(payload.chunks) == 1
    assert payload.embed is not None
    assert payload.embed.total_chars() <= 6000
    assert len(payload.embed.title) <= 256
    assert len(payload.embed.description) <= 4096
    assert len(payload.embed.fields) <= 25
    assert all(len(val) <= 1024 for _, val, _ in payload.embed.fields)
    field_map = {name: val for name, val, _ in payload.embed.fields}
    assert "Choose a slot" in field_map["✅ WHAT YOU NEED TO DO"]
    assert "30 November 2026" in field_map["⏰ DEADLINE"]
    assert "sender domain is unusual" in field_map["⚠️ RISKS / UNCERTAINTIES"]


@pytest.mark.asyncio
async def test_show_details_button_is_ephemeral_authorized_and_persistent_after_restart(
    tmp_path: Path,
) -> None:
    from mail_agent.storage import Storage

    db_path = tmp_path / "agent.sqlite3"
    store1 = Storage.open(db_path)
    store1.initialize()
    email = StoredEmail(
        message_id="m-persist",
        thread_id="t-persist",
        sender="hr@example.com",
        subject="Offer details",
        received_at=NOW,
        category=MailCategory.INTERVIEW,
        importance=Importance.HIGH,
        title="Offer details",
        objective="Review your offer.",
        summary="Offer details",
        relevant_content="Secret OTP 999888 should be masked.",
        detail_points=("Base salary details", "Secret OTP 999888"),
        gmail_url="https://mail.google.com/mail/u/0/#all/t-persist",
    )
    store1.save_processed_email(email, "c1", alert_required=False)

    # Simulate restart with a brand new Storage + DiscordAgent instance
    store2 = Storage.open(db_path)
    store2.initialize()
    agent = DiscordAgent(
        guild_id=10,
        channel_id=20,
        user_id=30,
        storage=store2,
        analyzer=FakeAnalyzer("unused"),
        transport=FakeTransport(),
    )

    # Unauthorized user gets None (transport sends "Not authorized.")
    assert await agent.handle_details(10, 20, 999, "mail_details:m-persist") is None

    # Authorized user gets masked details from SQLite
    details = await agent.handle_details(10, 20, 30, "mail_details:m-persist")
    assert details is not None
    joined = "\n".join(details)
    assert "Base salary details" in joined
    assert "999888" not in joined


def test_deadline_display_cases() -> None:
    from mail_agent.discord_bot import _format_deadline

    # 1. Explicit IST deadline preserves grounded deadline_text
    ist_email = StoredEmail(
        message_id="d1",
        thread_id="t1",
        sender="a@b.com",
        subject="Hackathon",
        received_at=NOW,
        category=MailCategory.DEADLINE,
        importance=Importance.HIGH,
        summary="Submit",
        relevant_content="Submit",
        gmail_url="https://mail.google.com/mail/u/0/#all/t1",
        deadline=datetime(2026, 12, 6, 18, 29, tzinfo=UTC),
        deadline_text="6 December 2026, 11:59 PM IST",
    )
    assert _format_deadline(ist_email) == "6 December 2026, 11:59 PM IST"

    # 2. UTC deadline only is converted to Asia/Kolkata IST (never UTC)
    utc_email = StoredEmail(
        message_id="d2",
        thread_id="t2",
        sender="a@b.com",
        subject="Hackathon",
        received_at=NOW,
        category=MailCategory.DEADLINE,
        importance=Importance.HIGH,
        summary="Submit",
        relevant_content="Submit",
        gmail_url="https://mail.google.com/mail/u/0/#all/t2",
        deadline=datetime(2026, 12, 6, 18, 29, tzinfo=UTC),
    )
    formatted_utc = _format_deadline(utc_email)
    assert "IST" in formatted_utc
    assert "UTC" not in formatted_utc
    assert "06 December 2026, 11:59 PM IST" == formatted_utc

    # 3. Another timezone shows original deadline • corresponding IST time
    pst_email = StoredEmail(
        message_id="d3",
        thread_id="t3",
        sender="a@b.com",
        subject="Hackathon",
        received_at=NOW,
        category=MailCategory.DEADLINE,
        importance=Importance.HIGH,
        summary="Submit",
        relevant_content="Submit",
        gmail_url="https://mail.google.com/mail/u/0/#all/t3",
        deadline=datetime(2026, 12, 6, 18, 29, tzinfo=UTC),
        deadline_text="6 December 2026, 10:29 AM PST",
    )
    assert _format_deadline(pst_email) == "6 December 2026, 10:29 AM PST • 06 December 2026, 11:59 PM IST"

    # 4. Date without a year
    no_year_email = StoredEmail(
        message_id="d4",
        thread_id="t4",
        sender="a@b.com",
        subject="Event",
        received_at=NOW,
        category=MailCategory.DEADLINE,
        importance=Importance.MEDIUM,
        summary="Event",
        relevant_content="Event",
        gmail_url="https://mail.google.com/mail/u/0/#all/t4",
        deadline=None,
        deadline_text="12 December — year not stated.",
    )
    assert _format_deadline(no_year_email) == "12 December — year not stated."

    # 5. No deadline
    none_email = StoredEmail(
        message_id="d5",
        thread_id="t5",
        sender="a@b.com",
        subject="Info",
        received_at=NOW,
        category=MailCategory.PERSONAL,
        importance=Importance.LOW,
        summary="Info",
        relevant_content="Info",
        gmail_url="https://mail.google.com/mail/u/0/#all/t5",
    )
    assert _format_deadline(none_email) == "Not specified"


@pytest.mark.asyncio
async def test_authorized_question_retrieves_answers_and_sends_citations() -> None:
    store = FakeStore([stored()])
    analyzer = FakeAnalyzer(
        Answer(text="Choose a slot.", citations=("https://mail.google.com/mail/u/0/#all/t1",))
    )
    transport = FakeTransport()
    bot = agent(store, analyzer, transport)

    answer = await bot.handle_ask(10, 20, 30, "What should I do?")

    assert answer is not None
    assert store.search_calls == [("What should I do?", 5)]
    assert transport.replies == [
        (20, "Choose a slot.\n\nSources:\nhttps://mail.google.com/mail/u/0/#all/t1")
    ]


@pytest.mark.asyncio
async def test_send_alert_returns_message_id_and_propagates_transient_failure() -> None:
    alert = PendingAlert(message_id="m1", available_at=NOW, attempts=1)
    store = FakeStore([stored()])
    analyzer = FakeAnalyzer(Answer(text="unused", citations=()))

    assert await agent(store, analyzer, FakeTransport()).send_alert(alert) == "discord-message-1"

    with pytest.raises(ConnectionError, match="unavailable"):
        await agent(store, analyzer, FakeTransport(fail=True)).send_alert(alert)


@pytest.mark.asyncio
async def test_start_and_stop_delegate_lifecycle() -> None:
    transport = FakeTransport()
    bot = agent(FakeStore(), FakeAnalyzer(Answer(text="none", citations=())), transport)

    await bot.start()
    assert transport.started is True
    await bot.stop()
    assert transport.started is False

