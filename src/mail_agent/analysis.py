import json
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from mail_agent.extraction import ParsedMessage
from mail_agent.inference import InferenceRequest, InferenceRunner
from mail_agent.models import (
    AnalyzedEmail,
    ExtractedAttachment,
    Importance,
    MailCategory,
    StoredEmail,
)
from mail_agent.safety import detect_signals, mask_sensitive


class Answer(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str = Field(min_length=1)
    citations: tuple[str, ...]


class _Decision(BaseModel):
    category: MailCategory
    importance: Importance
    title: str | None = None
    objective: str | None = None
    why_it_matters: str | None = None
    key_points: tuple[str, ...] = ()
    summary: str = Field(min_length=1)
    relevant_content: str = Field(min_length=1)
    deadline: datetime | None = None
    deadline_text: str | None = None
    normalized_deadline: datetime | None = None
    deadline_evidence: str | None = None
    required_action: str | None = None
    outcome: str | None = None
    risks_or_uncertainties: tuple[str, ...] = ()
    detail_points: tuple[str, ...] = ()
    safety_warnings: tuple[str, ...] = ()
    should_notify: bool | None = None


class _AnswerResult(BaseModel):
    answer: str = Field(min_length=1)
    source_ids: tuple[str, ...]


def decide_notification(
    category: MailCategory,
    importance: Importance,
    deadline: datetime | None,
    required_action: str | None,
    uncertain: bool,
) -> bool:
    if deadline is not None or required_action:
        return True
    if category is MailCategory.SUSPICIOUS:
        return True
    if category in {MailCategory.PROMOTION, MailCategory.SPAM} and importance is Importance.LOW:
        return False
    return importance in {Importance.MEDIUM, Importance.HIGH, Importance.CRITICAL} or uncertain


class EmailAnalyzer:
    def __init__(
        self,
        runner: InferenceRunner,
        *,
        max_answer_evidence: int = 5,
        max_answer_chars: int = 20_000,
    ) -> None:
        self._runner = runner
        self._max_answer_evidence = max_answer_evidence
        self._max_answer_chars = max_answer_chars

    async def analyze(
        self,
        message: ParsedMessage,
        *,
        thread_id: str,
        gmail_url: str,
        attachments: tuple[ExtractedAttachment, ...] = (),
        received_at: datetime | None = None,
    ) -> AnalyzedEmail:
        category = _classify(message)
        signals = detect_signals(message)
        findings = tuple(
            f"{item.meta.filename}: {item.text or item.disposition.value}"
            for item in attachments
        )
        uncertain = category is MailCategory.UNKNOWN
        if uncertain:
            response = await self._runner.run(
                InferenceRequest(
                    task="classify_and_summarize_email",
                    content=json.dumps(
                        {
                            "received_at": received_at.isoformat() if received_at else None,
                            "subject": message.subject,
                            "sender": message.sender,
                            "body": message.text,
                            "attachment_findings": findings,
                            "safety_reasons": signals.reasons,
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            decision = _Decision.model_validate(response.data)
        else:
            importance = _importance(category, message.text)
            warnings = signals.reasons if category is MailCategory.SUSPICIOUS else ()
            cleaned_lines = [
                line.strip(" -*\u2022\t")
                for line in message.text.splitlines()
                if line.strip(" -*\u2022\t")
            ]
            decision = _Decision(
                category=category,
                importance=importance,
                title=(message.subject or "Email without a subject").splitlines()[0][:256],
                objective=message.subject or "Review this email.",
                why_it_matters=f"{category.value.capitalize()} message from {message.sender}.",
                key_points=tuple(cleaned_lines[:5]),
                summary=message.subject or "Email without a subject",
                relevant_content=message.text.strip() or message.subject or "No text content",
                required_action=_detect_action(message.text),
                detail_points=tuple(cleaned_lines[5:15]),
                safety_warnings=warnings,
            )

        effective_deadline, deadline_text = _sanitize_deadline(
            decision.normalized_deadline or decision.deadline,
            decision.deadline_text,
            decision.deadline_evidence,
            f"{message.subject}\n{message.text}",
            received_at,
        )
        notify = (
            decision.should_notify
            if decision.should_notify is not None
            else decide_notification(
                decision.category,
                decision.importance,
                effective_deadline,
                decision.required_action,
                uncertain,
            )
        )
        return AnalyzedEmail(
            message_id=message.message_id,
            thread_id=thread_id,
            category=decision.category,
            importance=decision.importance,
            title=decision.title,
            objective=decision.objective,
            why_it_matters=decision.why_it_matters,
            key_points=decision.key_points,
            summary=decision.summary,
            relevant_content=decision.relevant_content,
            deadline=effective_deadline,
            deadline_text=deadline_text,
            deadline_evidence=decision.deadline_evidence,
            required_action=decision.required_action,
            outcome=decision.outcome,
            risks_or_uncertainties=decision.risks_or_uncertainties,
            detail_points=decision.detail_points,
            safety_warnings=decision.safety_warnings,
            attachment_findings=findings,
            should_notify=notify,
            gmail_url=gmail_url,
        )

    async def answer(self, question: str, evidence: list[StoredEmail]) -> Answer:
        selected = evidence[: self._max_answer_evidence]
        if not selected:
            return Answer(text="I could not find matching email evidence.", citations=())
        records = [
            {
                "message_id": item.message_id,
                "subject": item.subject,
                "sender": item.sender,
                "received_at": item.received_at.isoformat(),
                "summary": item.summary,
                "relevant_content": item.relevant_content,
            }
            for item in selected
        ]
        content = json.dumps(
            {"question": question, "evidence": records}, ensure_ascii=False
        )[: self._max_answer_chars]
        response = await self._runner.run(
            InferenceRequest(task="answer_from_email_evidence", content=content)
        )
        result = _AnswerResult.model_validate(response.data)
        by_id = {item.message_id: item for item in selected}
        if not result.source_ids or any(source not in by_id for source in result.source_ids):
            return Answer(text="The available email evidence is ambiguous.", citations=())
        return Answer(
            text=mask_sensitive(result.answer),
            citations=tuple(by_id[source].gmail_url for source in result.source_ids),
        )


def _classify(message: ParsedMessage) -> MailCategory:
    text = f"{message.subject}\n{message.text}".lower()
    signals = detect_signals(message)
    if signals.has_ip_address_link and signals.has_urgent_language:
        return MailCategory.SUSPICIOUS

    # Check for promotional newsletters/campaigns first before simple keyword triggers
    is_promo_sender = any(term in message.sender.lower() for term in ("newsletter", "marketing", "promo", "noreply", "no-reply", "updates"))
    is_promo_text = any(phrase in text for phrase in ("unsubscribe", "promotional", "sale", "special offer", "view in browser", "actively hiring", "training and placement"))

    if "security alert" in text or "password changed" in text or "unauthorized" in text:
        return MailCategory.SECURITY
    if "interview" in text and not is_promo_text:
        return MailCategory.INTERVIEW
    if "internship" in text and not is_promo_text:
        return MailCategory.INTERNSHIP
    if ("deadline" in text or "due tomorrow" in text) and not is_promo_text:
        return MailCategory.DEADLINE
    if "login" in text or "sign-in" in text:
        return MailCategory.LOGIN
    if "account created" in text or "welcome to" in text:
        return MailCategory.ACCOUNT
    if "won a prize" in text or "claim reward" in text:
        return MailCategory.SPAM
    if is_promo_text or is_promo_sender or "certificate" in text:
        return MailCategory.PROMOTION
    if "please reply" in text or "can you confirm" in text:
        return MailCategory.PERSONAL
    return MailCategory.UNKNOWN


def _importance(category: MailCategory, text: str = "") -> Importance:
    lowered = text.lower()
    # Security alerts, password resets, account compromise are genuinely HIGH/CRITICAL
    if category in {MailCategory.SECURITY, MailCategory.SUSPICIOUS}:
        return Importance.HIGH
    if category in {MailCategory.INTERVIEW, MailCategory.DEADLINE}:
        return Importance.HIGH
    if category is MailCategory.INTERNSHIP:
        return Importance.MEDIUM
    if category in {MailCategory.PROMOTION, MailCategory.SPAM}:
        # Ordinary promotional emails or certificate notices are LOW unless urgent security or account issue
        if "security" in lowered or "account compromised" in lowered:
            return Importance.HIGH
        return Importance.LOW
    return Importance.MEDIUM


def _detect_action(text: str) -> str | None:
    lowered = text.lower()
    # Check for concise actions
    if "download the certificate" in lowered or "look at your certificate" in lowered or "download your certificate" in lowered:
        return "Download the certificate"
    if "password" in lowered and ("reset" in lowered or "changed" in lowered):
        return "Review security activity and reset password if unauthorized"
    if "check activity" in lowered or "secure your account" in lowered:
        return "Check Google account activity"
    if "verify" in lowered and "email" in lowered:
        return "Verify your email address"
    if "choose a slot" in lowered or "select a slot" in lowered:
        return "Choose an interview slot"
    if "confirm" in lowered and "attendance" in lowered:
        return "Confirm attendance"
    if "apply now" in lowered:
        return "Review program details and apply if interested"
    if "reply" in lowered:
        return "Reply to sender"
    return None


def _sanitize_deadline(
    deadline: datetime | None,
    deadline_text: str | None,
    deadline_evidence: str | None,
    source_text: str,
    received_at: datetime | None,
) -> tuple[datetime | None, str | None]:
    import re

    if deadline is not None:
        year_str = str(deadline.year)
        if year_str not in source_text and (
            received_at is None or deadline.year != received_at.year
        ):
            if deadline_text and not re.search(r"\b20\d{2}\b", deadline_text):
                return None, f"{deadline_text.rstrip('.')} — year not stated."
            return None, "Year not stated"
    if deadline_text:
        has_month_day = bool(
            re.search(
                r"\b(?:\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*|"
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2})\b",
                deadline_text,
                re.IGNORECASE,
            )
        )
        has_year = bool(re.search(r"\b20\d{2}\b", deadline_text))
        if has_month_day and not has_year and "year not stated" not in deadline_text.lower():
            return None, f"{deadline_text.rstrip('.')} — year not stated."
    return deadline, deadline_text
