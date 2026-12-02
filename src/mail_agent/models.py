from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MailCategory(StrEnum):
    INTERNSHIP = "internship"
    INTERVIEW = "interview"
    DEADLINE = "deadline"
    LOGIN = "login"
    ACCOUNT = "account"
    SECURITY = "security"
    PERSONAL = "personal"
    PROMOTION = "promotion"
    SPAM = "spam"
    SUSPICIOUS = "suspicious"
    UNKNOWN = "unknown"


class Importance(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AttachmentDisposition(StrEnum):
    ANALYZED = "analyzed"
    SKIPPED_UNSAFE = "skipped_unsafe"
    SKIPPED_OVERSIZE = "skipped_oversize"
    FAILED = "failed"


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True)


def _require_timezone(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value


class AttachmentMeta(FrozenModel):
    attachment_id: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    mime_type: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)


class ExtractedAttachment(FrozenModel):
    meta: AttachmentMeta
    disposition: AttachmentDisposition
    text: str = ""
    error: str | None = None


class EmailEnvelope(FrozenModel):
    message_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    history_id: str = Field(min_length=1)
    sender: str = Field(min_length=1)
    recipients: tuple[str, ...]
    subject: str
    received_at: datetime
    text_body: str
    html_body: str | None
    attachments: tuple[AttachmentMeta, ...]
    label_ids: tuple[str, ...] = ()

    _timezone = field_validator("received_at")(_require_timezone)


class AnalyzedEmail(FrozenModel):
    message_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    category: MailCategory
    importance: Importance
    summary: str = Field(min_length=1)
    relevant_content: str = Field(min_length=1)
    deadline: datetime | None = None
    required_action: str | None = None
    safety_warnings: tuple[str, ...]
    attachment_findings: tuple[str, ...]
    should_notify: bool
    gmail_url: str = Field(min_length=1)
    title: str | None = None
    objective: str | None = None
    why_it_matters: str | None = None
    key_points: tuple[str, ...] = ()
    deadline_text: str | None = None
    deadline_evidence: str | None = None
    outcome: str | None = None
    risks_or_uncertainties: tuple[str, ...] = ()
    detail_points: tuple[str, ...] = ()

    _deadline_timezone = field_validator("deadline")(
        lambda value: None if value is None else _require_timezone(value)
    )


class StoredEmail(FrozenModel):
    message_id: str = Field(min_length=1)
    thread_id: str = Field(min_length=1)
    sender: str = Field(min_length=1)
    subject: str
    received_at: datetime
    category: MailCategory
    importance: Importance
    summary: str = Field(min_length=1)
    relevant_content: str = Field(min_length=1)
    gmail_url: str = Field(min_length=1)
    deadline: datetime | None = None
    required_action: str | None = None
    safety_warnings: tuple[str, ...] = ()
    attachment_findings: tuple[str, ...] = ()
    title: str | None = None
    objective: str | None = None
    why_it_matters: str | None = None
    key_points: tuple[str, ...] = ()
    deadline_text: str | None = None
    deadline_evidence: str | None = None
    outcome: str | None = None
    risks_or_uncertainties: tuple[str, ...] = ()
    detail_points: tuple[str, ...] = ()

    _timezone = field_validator("received_at")(_require_timezone)
    _deadline_timezone = field_validator("deadline")(
        lambda value: None if value is None else _require_timezone(value)
    )


class SyncState(FrozenModel):
    cursor: str = Field(min_length=1)
    updated_at: datetime

    _timezone = field_validator("updated_at")(_require_timezone)


class PendingAlert(FrozenModel):
    message_id: str = Field(min_length=1)
    available_at: datetime
    attempts: int = Field(ge=0)

    _timezone = field_validator("available_at")(_require_timezone)

