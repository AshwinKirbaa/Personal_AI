from datetime import UTC, datetime
from email.message import EmailMessage

import pytest

from mail_agent.analysis import Answer, EmailAnalyzer, decide_notification
from mail_agent.extraction import parse_message
from mail_agent.inference import InferenceRequest, InferenceResult
from mail_agent.models import Importance, MailCategory, StoredEmail


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


class FakeRunner:
    def __init__(self, data: dict | None = None) -> None:
        self.data = data or {}
        self.requests: list[InferenceRequest] = []

    async def run(self, request: InferenceRequest) -> InferenceResult:
        self.requests.append(request)
        return InferenceResult(model="fake", data=self.data)


def parsed(subject: str, body: str = "Details"):
    message = EmailMessage()
    message["Message-ID"] = "<msg-1@example.com>"
    message["From"] = "sender@example.com"
    message["To"] = "me@example.com"
    message["Subject"] = subject
    message.set_content(body)
    return parse_message(message.as_bytes())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject,body,category",
    [
        ("Internship opportunity", "Apply now", MailCategory.INTERNSHIP),
        ("Interview invitation", "Choose a slot", MailCategory.INTERVIEW),
        ("Application deadline", "Due tomorrow", MailCategory.DEADLINE),
        ("New login detected", "Was this you?", MailCategory.LOGIN),
        ("Account created", "Welcome", MailCategory.ACCOUNT),
        ("Security alert", "Password changed", MailCategory.SECURITY),
        ("Please reply", "Can you confirm?", MailCategory.PERSONAL),
        ("Weekend sale", "50% promotional offer", MailCategory.PROMOTION),
        ("You won a prize", "Claim reward", MailCategory.SPAM),
        ("URGENT verify", "Visit http://1.2.3.4/login", MailCategory.SUSPICIOUS),
    ],
)
async def test_deterministic_classification(
    subject: str, body: str, category: MailCategory
) -> None:
    runner = FakeRunner()
    analyzer = EmailAnalyzer(runner)

    result = await analyzer.analyze(
        parsed(subject, body), thread_id="thread-1", gmail_url="https://mail.google/m1"
    )

    assert result.category is category
    assert runner.requests == []


@pytest.mark.asyncio
async def test_unknown_mail_uses_validated_local_model_result() -> None:
    runner = FakeRunner(
        {
            "category": "unknown",
            "importance": "medium",
            "summary": "A general update",
            "relevant_content": "Project information",
            "deadline": None,
            "required_action": None,
            "safety_warnings": [],
        }
    )
    analyzer = EmailAnalyzer(runner)

    result = await analyzer.analyze(
        parsed("Project update", "Information inside"),
        thread_id="thread-1",
        gmail_url="https://mail.google/m1",
    )

    assert result.category is MailCategory.UNKNOWN
    assert result.summary == "A general update"
    assert len(runner.requests) == 1


def test_notification_policy_never_silently_discards_actionable_mail() -> None:
    assert decide_notification(MailCategory.PROMOTION, Importance.LOW, None, None, False) is False
    assert decide_notification(MailCategory.SPAM, Importance.LOW, None, None, False) is False
    assert decide_notification(MailCategory.SUSPICIOUS, Importance.HIGH, None, None, False) is True
    assert decide_notification(MailCategory.UNKNOWN, Importance.LOW, NOW, None, True) is True
    assert decide_notification(MailCategory.UNKNOWN, Importance.LOW, None, "Reply", True) is True


def stored(message_id: str, content: str = "Deadline Friday") -> StoredEmail:
    return StoredEmail(
        message_id=message_id,
        thread_id=f"thread-{message_id}",
        sender="jobs@example.com",
        subject="Internship",
        received_at=NOW,
        category=MailCategory.INTERNSHIP,
        importance=Importance.HIGH,
        summary="Interview invitation",
        relevant_content=content,
        gmail_url=f"https://mail.google/{message_id}",
    )


@pytest.mark.asyncio
async def test_answer_without_evidence_does_not_invent_or_call_model() -> None:
    runner = FakeRunner()
    analyzer = EmailAnalyzer(runner)

    answer = await analyzer.answer("What is the deadline?", [])

    assert answer == Answer(text="I could not find matching email evidence.", citations=())
    assert runner.requests == []


@pytest.mark.asyncio
async def test_answer_masks_model_output_and_cites_bounded_evidence() -> None:
    runner = FakeRunner({"answer": "Use OTP 482913 by Friday.", "source_ids": ["m1", "m2"]})
    analyzer = EmailAnalyzer(runner, max_answer_evidence=2, max_answer_chars=500)

    answer = await analyzer.answer(
        "What do I need to do?", [stored("m1"), stored("m2"), stored("m3")]
    )

    assert "482913" not in answer.text
    assert answer.citations == (
        "https://mail.google/m1",
        "https://mail.google/m2",
    )
    assert "m3" not in runner.requests[0].content


@pytest.mark.asyncio
async def test_answer_rejects_model_citations_outside_supplied_evidence() -> None:
    runner = FakeRunner({"answer": "Maybe Friday.", "source_ids": ["not-supplied"]})
    analyzer = EmailAnalyzer(runner)

    answer = await analyzer.answer("Deadline?", [stored("m1")])

    assert answer.text == "The available email evidence is ambiguous."
    assert answer.citations == ()

