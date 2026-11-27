from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from mail_agent.models import (
    AnalyzedEmail,
    AttachmentDisposition,
    AttachmentMeta,
    EmailEnvelope,
    Importance,
    MailCategory,
    PendingAlert,
    StoredEmail,
    SyncState,
)


NOW = datetime(2026, 11, 27, 8, 30, tzinfo=UTC)


def test_email_contract_round_trips_without_provider_types() -> None:
    attachment = AttachmentMeta(
        attachment_id="att-1",
        filename="offer.pdf",
        mime_type="application/pdf",
        size_bytes=512,
    )
    envelope = EmailEnvelope(
        message_id="msg-1",
        thread_id="thread-1",
        history_id="900",
        sender="jobs@example.com",
        recipients=("me@example.com",),
        subject="Internship interview",
        received_at=NOW,
        text_body="Reply before Friday",
        html_body=None,
        attachments=(attachment,),
    )

    assert EmailEnvelope.model_validate_json(envelope.model_dump_json()) == envelope
    assert envelope.attachments[0].filename == "offer.pdf"


def test_model_enums_have_stable_serialized_values() -> None:
    assert MailCategory.INTERNSHIP.value == "internship"
    assert Importance.HIGH.value == "high"
    assert AttachmentDisposition.SKIPPED_UNSAFE.value == "skipped_unsafe"


def test_email_timestamps_must_include_timezone() -> None:
    with pytest.raises(ValidationError):
        EmailEnvelope(
            message_id="msg-1",
            thread_id="thread-1",
            history_id="1",
            sender="sender@example.com",
            recipients=(),
            subject="Subject",
            received_at=datetime(2026, 11, 27, 8, 30),
            text_body="",
            html_body=None,
            attachments=(),
        )


def test_analyzed_email_requires_source_identity_and_relevant_content() -> None:
    analyzed = AnalyzedEmail(
        message_id="msg-1",
        thread_id="thread-1",
        category=MailCategory.INTERNSHIP,
        importance=Importance.HIGH,
        summary="Interview invitation",
        relevant_content="Choose a slot before Friday.",
        deadline=NOW,
        required_action="Choose an interview slot",
        safety_warnings=(),
        attachment_findings=("offer.pdf: interview details",),
        should_notify=True,
        gmail_url="https://mail.google.com/mail/u/0/#all/msg-1",
    )

    assert analyzed.message_id == "msg-1"
    assert analyzed.deadline == NOW

    with pytest.raises(ValidationError):
        AnalyzedEmail(**{**analyzed.model_dump(), "relevant_content": ""})


def test_storage_and_sync_contracts_validate_identifiers() -> None:
    stored = StoredEmail(
        message_id="msg-1",
        thread_id="thread-1",
        sender="jobs@example.com",
        subject="Internship",
        received_at=NOW,
        category=MailCategory.INTERNSHIP,
        importance=Importance.HIGH,
        summary="Summary",
        relevant_content="Relevant content",
        gmail_url="https://mail.google.com/mail/u/0/#all/msg-1",
    )
    state = SyncState(cursor="900", updated_at=NOW)
    alert = PendingAlert(message_id="msg-1", available_at=NOW, attempts=0)

    assert stored.message_id == state.cursor.replace("900", "msg-1")
    assert alert.message_id == stored.message_id

    with pytest.raises(ValidationError):
        SyncState(cursor="", updated_at=NOW)

