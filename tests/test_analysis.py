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
    assert len(runner.requests) == 1


@pytest.mark.asyncio
async def test_semantic_regression_fixtures_and_quality_assertions() -> None:
    from mail_agent.analysis import extract_deadline_candidates
    from mail_agent.extraction import clean_email_text

    # 1. LinkedIn accepted invitation -> personal, not internship, no action required
    li_runner = FakeRunner(
        InferenceResult(
            model="qwen3",
            data={
                "category": "personal",
                "importance": "low",
                "title": "LinkedIn connection accepted",
                "objective": "Inform you that Priya accepted your LinkedIn connection invitation.",
                "why_it_matters": "Your professional network on LinkedIn has grown.",
                "key_points": ["Priya accepted your invitation to connect"],
                "summary": "Priya accepted your invitation.",
                "relevant_content": "Priya accepted your invitation.",
                "deadline": None,
                "required_action": None,
                "safety_warnings": [],
                "should_notify": False,
            },
        )
    )
    li_res = await EmailAnalyzer(li_runner).analyze(
        parsed("Priya accepted your invitation", "Priya accepted your LinkedIn invitation."),
        thread_id="t-li",
        gmail_url="https://mail.google/li",
    )
    assert li_res.category is MailCategory.PERSONAL
    assert li_res.required_action is None

    # 2. Naukri top openings -> internship/promotion, never security
    naukri_res = await EmailAnalyzer(FakeRunner()).analyze(
        parsed("Top openings for you", "Naukri recommended jobs for Python Developer."),
        thread_id="t-nk",
        gmail_url="https://mail.google/nk",
    )
    assert naukri_res.category in {MailCategory.INTERNSHIP, MailCategory.PROMOTION}
    assert naukri_res.category is not MailCategory.SECURITY

    # 3. NPTEL deadline extraction -> 3rd December 2026, never received_at
    nptel_cands = extract_deadline_candidates(
        "Last date of registration is 3rd December 2026. Enroll now."
    )
    assert any("3rd December 2026" in c["phrase"] for c in nptel_cands)

    # 4. Hack2Skill deadline extraction -> 6 Dec | 11:59 PM IST
    h2s_cands = extract_deadline_candidates(
        "4 days left! Submit PPT and links on dashboard by 6 Dec | 11:59 PM IST."
    )
    assert any("6 Dec" in c["phrase"] and "11:59 PM IST" in c["phrase"] for c in h2s_cands)

    # 5. Supabase relative deadline -> within 90 days
    supa_cands = extract_deadline_candidates(
        "Your project is paused due to inactivity. Unpause within 90 days or it becomes unrecoverable."
    )
    assert any("within 90 days" in c["phrase"] for c in supa_cands)

    # 6. Naukri quiz promotion -> promotion, low priority, never Reply to sender
    quiz_res = await EmailAnalyzer(FakeRunner()).analyze(
        parsed("Take the Naukri quiz", "Win prizes! Do not reply to this email."),
        thread_id="t-qz",
        gmail_url="https://mail.google/qz",
    )
    assert quiz_res.category is MailCategory.PROMOTION
    assert quiz_res.required_action != "Reply to sender"
    assert quiz_res.should_notify is False

    # 7. Google data-access notice -> HTML conditional comments stripped
    cleaned_google = clean_email_text(
        "<!--[if !mso]> -->\nGoogle\n<!--[endif]-->\nApp X was granted access to your Google Account.\nView online"
    )
    assert "<!--[if" not in cleaned_google
    assert "View online" not in cleaned_google
    assert "App X was granted access" in cleaned_google

    # 8. Hybrid mode routes actionable mail to cloud_runner with masked text only
    cloud_runner = FakeRunner(
        InferenceResult(
            model="gpt-4o-mini",
            data={
                "category": "security",
                "importance": "critical",
                "title": "New sign-in detected",
                "objective": "Verify a recent sign-in on your account.",
                "why_it_matters": "Unrecognized sign-in could indicate unauthorized access.",
                "key_points": ["Sign-in from new device"],
                "summary": "New sign-in.",
                "relevant_content": "Sign-in.",
                "deadline": None,
                "required_action": "Review account activity",
                "safety_warnings": [],
                "should_notify": True,
            },
        )
    )
    local_runner = FakeRunner()
    hybrid = EmailAnalyzer(local_runner, analysis_mode="hybrid", cloud_runner=cloud_runner)
    sec_res = await hybrid.analyze(
        parsed("Security alert", "OTP 123456 for login"),
        thread_id="t-sec",
        gmail_url="https://mail.google/sec",
    )
    assert sec_res.category is MailCategory.SECURITY
    assert len(cloud_runner.requests) == 1
    assert "123456" not in cloud_runner.requests[0].content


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

