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
    summary: str = Field(min_length=1)
    relevant_content: str = Field(min_length=1)
    deadline: datetime | None = None
    required_action: str | None = None
    safety_warnings: tuple[str, ...] = ()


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
            importance = _importance(category)
            warnings = signals.reasons if category is MailCategory.SUSPICIOUS else ()
            decision = _Decision(
                category=category,
                importance=importance,
                summary=message.subject or "Email without a subject",
                relevant_content=message.text.strip() or message.subject or "No text content",
                required_action=_detect_action(message.text),
                safety_warnings=warnings,
            )
        notify = decide_notification(
            decision.category,
            decision.importance,
            decision.deadline,
            decision.required_action,
            uncertain,
        )
        return AnalyzedEmail(
            message_id=message.message_id,
            thread_id=thread_id,
            category=decision.category,
            importance=decision.importance,
            summary=decision.summary,
            relevant_content=decision.relevant_content,
            deadline=decision.deadline,
            required_action=decision.required_action,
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
    if "interview" in text:
        return MailCategory.INTERVIEW
    if "internship" in text:
        return MailCategory.INTERNSHIP
    if "deadline" in text or "due tomorrow" in text:
        return MailCategory.DEADLINE
    if "security alert" in text or "password changed" in text:
        return MailCategory.SECURITY
    if "login" in text or "sign-in" in text:
        return MailCategory.LOGIN
    if "account created" in text or "welcome to" in text:
        return MailCategory.ACCOUNT
    if "please reply" in text or "can you confirm" in text:
        return MailCategory.PERSONAL
    if "promotional" in text or "sale" in text or "unsubscribe" in text:
        return MailCategory.PROMOTION
    if "won a prize" in text or "claim reward" in text:
        return MailCategory.SPAM
    return MailCategory.UNKNOWN


def _importance(category: MailCategory) -> Importance:
    if category in {
        MailCategory.INTERNSHIP,
        MailCategory.INTERVIEW,
        MailCategory.DEADLINE,
        MailCategory.LOGIN,
        MailCategory.SECURITY,
        MailCategory.SUSPICIOUS,
    }:
        return Importance.HIGH
    if category in {MailCategory.PROMOTION, MailCategory.SPAM}:
        return Importance.LOW
    return Importance.MEDIUM


def _detect_action(text: str) -> str | None:
    lowered = text.lower()
    for phrase in ("apply", "choose", "reply", "confirm", "verify"):
        if phrase in lowered:
            return text.strip()[:500]
    return None
