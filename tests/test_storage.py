from datetime import UTC, datetime, timedelta
from pathlib import Path

from mail_agent.models import Importance, MailCategory, StoredEmail
from mail_agent.storage import Storage


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


def email(message_id: str = "msg-1", subject: str = "Internship interview") -> StoredEmail:
    return StoredEmail(
        message_id=message_id,
        thread_id=f"thread-{message_id}",
        sender="jobs@example.com",
        subject=subject,
        received_at=NOW,
        category=MailCategory.INTERNSHIP,
        importance=Importance.HIGH,
        summary="Interview invitation",
        relevant_content="Choose a slot before Friday.",
        gmail_url=f"https://mail.google.com/mail/u/0/#all/{message_id}",
        deadline=NOW + timedelta(days=1),
        required_action="Choose a slot",
        safety_warnings=(),
        attachment_findings=("offer.pdf: interview details",),
    )


def open_storage(path: Path) -> Storage:
    store = Storage.open(path)
    store.initialize()
    return store


def test_save_round_trip_updates_cursor_and_searches_evidence(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")

    inserted = store.save_processed_email(email(), "history-10", alert_required=True)

    assert inserted is True
    assert store.get_sync_state().cursor == "history-10"
    assert store.search("interview", limit=5) == [email()]
    alert = store.claim_pending_alert(NOW, lease_for=timedelta(minutes=1))
    assert alert is not None
    assert alert.message_id == "msg-1"
    assert alert.attempts == 1


def test_duplicate_message_is_idempotent_and_advances_cursor(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")
    store.save_processed_email(email(), "history-10", alert_required=True)

    inserted = store.save_processed_email(email(), "history-11", alert_required=True)

    assert inserted is False
    assert store.get_sync_state().cursor == "history-11"
    assert len(store.search("interview", limit=5)) == 1
    assert store.pending_alert_count() == 1


def test_uncompleted_alert_is_reclaimed_only_after_lease_expiry(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")
    store.save_processed_email(email(), "history-10", alert_required=True)
    first = store.claim_pending_alert(NOW, lease_for=timedelta(minutes=2))

    assert first is not None
    assert store.claim_pending_alert(NOW + timedelta(minutes=1)) is None
    reclaimed = store.claim_pending_alert(NOW + timedelta(minutes=3))
    assert reclaimed is not None
    assert reclaimed.attempts == 2

    store.complete_alert(reclaimed.message_id)
    assert store.pending_alert_count() == 0


def test_release_alert_makes_it_available_for_retry(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")
    store.save_processed_email(email(), "history-10", alert_required=True)
    claimed = store.claim_pending_alert(NOW)
    assert claimed is not None

    store.release_alert(claimed.message_id, NOW + timedelta(seconds=30))

    assert store.claim_pending_alert(NOW + timedelta(seconds=29)) is None
    assert store.claim_pending_alert(NOW + timedelta(seconds=30)) is not None


def test_search_is_bounded_and_newest_first(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")
    older = email("msg-old", "Internship older")
    newer = email("msg-new", "Internship newer").model_copy(
        update={"received_at": NOW + timedelta(hours=1)}
    )
    store.save_processed_email(older, "10", False)
    store.save_processed_email(newer, "11", False)

    assert store.search("internship", limit=1) == [newer]


def test_delete_all_local_data_clears_mail_cursor_and_work(tmp_path: Path) -> None:
    database = tmp_path / "mail.sqlite3"
    unrelated = tmp_path / "credentials-marker"
    unrelated.write_text("keep", encoding="utf-8")
    store = open_storage(database)
    store.save_processed_email(email(), "history-10", alert_required=True)

    store.delete_all_local_data()

    assert store.get_sync_state() is None
    assert store.search("interview", limit=5) == []
    assert store.pending_alert_count() == 0
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_get_email_returns_exact_message_or_none(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")
    store.save_processed_email(email(), "history-10", alert_required=True)

    assert store.get_email("msg-1") == email()
    assert store.get_email("missing") is None


def test_advance_cursor_without_email_is_durable(tmp_path: Path) -> None:
    store = open_storage(tmp_path / "mail.sqlite3")

    store.advance_cursor("empty-inbox-cursor", NOW)

    assert store.get_sync_state().cursor == "empty-inbox-cursor"

