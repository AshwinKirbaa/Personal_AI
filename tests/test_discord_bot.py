from datetime import UTC, datetime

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

    combined = "\n".join(payload.chunks)
    assert "Interview invitation" in combined
    assert "Choose a slot" in combined
    assert "offer.pdf: Interview at 10 AM" in combined
    assert "sender domain is unusual" in combined
    assert "482913" not in combined
    assert payload.button_label == "Open original in Gmail"
    assert payload.button_url == "https://mail.google.com/mail/u/0/#all/t1"


def test_long_alert_chunks_preserve_action_deadline_and_warning() -> None:
    payload = render_alert(stored("x" * 5000), max_chunk_chars=500)

    assert len(payload.chunks) > 1
    assert all("Choose a slot" in chunk for chunk in payload.chunks)
    assert all("2026-11-30" in chunk for chunk in payload.chunks)
    assert all("sender domain is unusual" in chunk for chunk in payload.chunks)
    assert all(len(chunk) <= 500 for chunk in payload.chunks)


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

