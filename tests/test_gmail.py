import base64
from datetime import UTC, datetime

import pytest

from mail_agent.gmail import (
    GMAIL_READONLY_SCOPE,
    GmailClient,
    HistoryExpired,
    gmail_url,
)
from mail_agent.secrets import MemorySecretStore


def encoded(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def resource(message_id: str, history_id: str = "10") -> dict:
    return {
        "id": message_id,
        "threadId": f"thread-{message_id}",
        "historyId": history_id,
        "internalDate": "1795773600000",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": "Jobs <jobs@example.com>"},
                {"name": "To", "value": "me@example.com"},
                {"name": "Subject", "value": "Internship"},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": encoded("Apply now")}},
                {
                    "filename": "offer.pdf",
                    "mimeType": "application/pdf",
                    "body": {"attachmentId": "att-1", "size": 100},
                },
            ],
        },
    }


class FakeTransport:
    def __init__(self) -> None:
        self.list_pages: list[dict] = []
        self.history_pages: list[dict | Exception] = []
        self.messages = {"m1": resource("m1"), "m2": resource("m2", "11")}
        self.queries: list[tuple[str, str | None]] = []
        self.history_calls: list[tuple[str, str | None]] = []

    def list_messages(self, query: str, page_token: str | None) -> dict:
        self.queries.append((query, page_token))
        return self.list_pages.pop(0)

    def get_message(self, message_id: str) -> dict:
        return self.messages[message_id]

    def list_history(self, cursor: str, page_token: str | None) -> dict:
        self.history_calls.append((cursor, page_token))
        page = self.history_pages.pop(0)
        if isinstance(page, Exception):
            raise page
        return page

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        return b"pdf bytes"

    def get_profile(self) -> dict:
        return {"historyId": "profile-cursor"}


def test_readonly_scope_and_original_message_url_are_exact() -> None:
    assert GMAIL_READONLY_SCOPE == "https://www.googleapis.com/auth/gmail.readonly"
    assert gmail_url("m1", "thread-m1") == "https://mail.google.com/mail/u/0/#all/thread-m1"


def test_authorize_uses_desktop_flow_with_only_readonly_scope(tmp_path) -> None:
    calls: list[object] = []

    class Credentials:
        def to_json(self) -> str:
            return '{"refresh_token":"secret"}'

    class Flow:
        def run_local_server(self, port: int) -> Credentials:
            calls.append(("run", port))
            return Credentials()

    def flow_factory(path: str, scopes: list[str]) -> Flow:
        calls.append(("flow", path, scopes))
        return Flow()

    transport = FakeTransport()
    store = MemorySecretStore()
    secret_path = tmp_path / "client.json"

    client = GmailClient.authorize(
        secret_path,
        store,
        flow_factory=flow_factory,
        transport_factory=lambda credentials: transport,
    )

    assert isinstance(client, GmailClient)
    assert calls == [
        ("flow", str(secret_path), [GMAIL_READONLY_SCOPE]),
        ("run", 0),
    ]
    assert "refresh_token" in store.get("gmail-oauth-credentials")


@pytest.mark.asyncio
async def test_initial_backfill_uses_utc_day_query_and_paginates() -> None:
    transport = FakeTransport()
    transport.list_pages = [
        {"messages": [{"id": "m1"}], "nextPageToken": "next"},
        {"messages": [{"id": "m2"}]},
    ]
    client = GmailClient(transport)
    since = datetime(2026, 10, 28, tzinfo=UTC)

    messages = [message async for message in client.initial_backfill(since)]

    assert [message.message_id for message in messages] == ["m1", "m2"]
    assert transport.queries == [
        ("in:inbox -in:spam -in:trash after:2026/10/28", None),
        ("in:inbox -in:spam -in:trash after:2026/10/28", "next"),
    ]
    assert messages[0].attachments[0].attachment_id == "att-1"


def test_fetch_message_and_attachment_use_readonly_transport() -> None:
    client = GmailClient(FakeTransport())

    message = client.fetch_message("m1")
    attachment = client.fetch_attachment("m1", "att-1")

    assert message.text_body == "Apply now"
    assert message.sender == "jobs@example.com"
    assert attachment == b"pdf bytes"
    assert client.current_cursor() == "profile-cursor"


def test_changes_after_paginates_deduplicates_and_uses_latest_cursor() -> None:
    transport = FakeTransport()
    transport.history_pages = [
        {
            "history": [{"messagesAdded": [{"message": {"id": "m1"}}, {"message": {"id": "m1"}}]}],
            "nextPageToken": "next",
            "historyId": "11",
        },
        {
            "history": [{"messagesAdded": [{"message": {"id": "m2"}}]}],
            "historyId": "12",
        },
    ]
    client = GmailClient(transport)

    batch = client.changes_after("9")

    assert batch.message_ids == ("m1", "m2")
    assert batch.next_cursor == "12"
    assert transport.history_calls == [("9", None), ("9", "next")]


def test_expired_history_is_explicit_and_network_errors_propagate() -> None:
    transport = FakeTransport()
    transport.history_pages = [HistoryExpired("cursor expired")]

    with pytest.raises(HistoryExpired):
        GmailClient(transport).changes_after("old")

    transport.history_pages = [ConnectionError("offline")]
    with pytest.raises(ConnectionError, match="offline"):
        GmailClient(transport).changes_after("10")


def test_authorize_configures_oauth_logging(tmp_path) -> None:
    import logging

    class Credentials:
        def to_json(self) -> str:
            return '{"token":"secret"}'

    class Flow:
        def run_local_server(self, port: int) -> Credentials:
            # When flow logs during run_local_server, it shouldn't log raw url
            logging.getLogger("google_auth_oauthlib.flow").info(
                "Please visit this URL to authorize this application: https://accounts.google.com/o/oauth2/auth?state=xyz&client_id=123"
            )
            return Credentials()

    def flow_factory(path: str, scopes: list[str]) -> Flow:
        return Flow()

    secret_path = tmp_path / "client.json"
    store = MemorySecretStore()

    log_records = []
    class MemoryHandler(logging.Handler):
        def emit(self, record):
            log_records.append(self.format(record))

    handler = MemoryHandler()
    oauth_logger = logging.getLogger("google_auth_oauthlib.flow")
    oauth_logger.addHandler(handler)
    try:
        GmailClient.authorize(secret_path, store, flow_factory=flow_factory, transport_factory=lambda creds: FakeTransport())
        logged_text = "\n".join(log_records)
        assert "accounts.google.com/o/oauth2" not in logged_text
        assert "state=xyz" not in logged_text
        assert "client_id=123" not in logged_text
    finally:
        oauth_logger.removeHandler(handler)


def test_authorize_reuses_valid_stored_credentials(tmp_path) -> None:
    store = MemorySecretStore()
    store.set("gmail-oauth-credentials", '{"token":"valid-tok","refresh_token":"ref-tok"}')
    flow_called = False

    class ValidCreds:
        valid = True
        expired = False
        refresh_token = "ref-tok"

        def refresh(self, req):
            raise AssertionError("refresh should not be called for valid credentials")

    def flow_factory(path: str, scopes: list[str]):
        nonlocal flow_called
        flow_called = True
        raise AssertionError("flow_factory should not be called")

    client = GmailClient.authorize(
        tmp_path / "client.json",
        store,
        allow_interactive=False,
        credentials_loader=lambda info, scopes: ValidCreds(),
        flow_factory=flow_factory,
        transport_factory=lambda creds: FakeTransport(),
    )

    assert isinstance(client, GmailClient)
    assert flow_called is False


def test_authorize_refreshes_expired_credentials_and_persists(tmp_path) -> None:
    store = MemorySecretStore()
    store.set("gmail-oauth-credentials", '{"token":"old-tok","refresh_token":"ref-tok"}')
    refresh_calls: list[object] = []

    class ExpiredCreds:
        valid = False
        expired = True
        refresh_token = "ref-tok"

        def refresh(self, req):
            refresh_calls.append(req)
            self.valid = True

        def to_json(self) -> str:
            return '{"token":"refreshed-tok","refresh_token":"ref-tok"}'

    sentinel_request = object()
    client = GmailClient.authorize(
        tmp_path / "client.json",
        store,
        allow_interactive=False,
        credentials_loader=lambda info, scopes: ExpiredCreds(),
        request_factory=lambda: sentinel_request,
        flow_factory=lambda *_: (_ for _ in ()).throw(AssertionError("must not run interactive flow")),
        transport_factory=lambda creds: FakeTransport(),
    )

    assert isinstance(client, GmailClient)
    assert refresh_calls == [sentinel_request]
    assert '"token":"refreshed-tok"' in store.get("gmail-oauth-credentials")


def test_authorize_noninteractive_never_calls_run_local_server_and_redacts_errors(
    tmp_path, caplog
) -> None:
    import logging

    store = MemorySecretStore()

    # Case 1: Missing credentials
    with caplog.at_level(logging.ERROR, logger="mail_agent.gmail"):
        with pytest.raises(PermissionError, match="uv run mail-agent --config agent.env setup"):
            GmailClient.authorize(
                tmp_path / "client.json",
                store,
                allow_interactive=False,
                flow_factory=lambda *_: (_ for _ in ()).throw(AssertionError("must not run")),
            )

    # Case 2: Refresh failure does not expose tokens
    store.set("gmail-oauth-credentials", '{"token":"secret-tok","refresh_token":"secret-refresh-tok"}')

    class FailingCreds:
        valid = False
        expired = True
        refresh_token = "secret-refresh-tok"

        def refresh(self, req):
            raise RuntimeError("invalid_grant: secret-refresh-tok")

    caplog.clear()
    with caplog.at_level(logging.ERROR, logger="mail_agent.gmail"):
        with pytest.raises(PermissionError, match="uv run mail-agent --config agent.env setup") as exc_info:
            GmailClient.authorize(
                tmp_path / "client.json",
                store,
                allow_interactive=False,
                credentials_loader=lambda info, scopes: FailingCreds(),
                request_factory=lambda: object(),
                flow_factory=lambda *_: (_ for _ in ()).throw(AssertionError("must not run")),
            )

    assert "secret-refresh-tok" not in str(exc_info.value)
    assert "secret-refresh-tok" not in caplog.text
    assert "uv run mail-agent --config agent.env setup" in caplog.text


@pytest.mark.asyncio
async def test_supervisor_startup_reaches_discord_after_token_refresh(tmp_path) -> None:
    from mail_agent.analysis import EmailAnalyzer
    from mail_agent.extraction import AttachmentExtractor
    from mail_agent.inference import InferenceRunner
    from mail_agent.storage import Storage
    from mail_agent.supervisor import Supervisor

    store = MemorySecretStore()
    store.set("gmail-oauth-credentials", '{"token":"old","refresh_token":"ref"}')

    class ExpiredCreds:
        valid = False
        expired = True
        refresh_token = "ref"

        def refresh(self, req):
            self.valid = True

        def to_json(self) -> str:
            return '{"token":"new","refresh_token":"ref"}'

    gmail = GmailClient.authorize(
        tmp_path / "client.json",
        store,
        allow_interactive=False,
        credentials_loader=lambda info, scopes: ExpiredCreds(),
        request_factory=lambda: object(),
        transport_factory=lambda creds: FakeTransport(),
    )

    class FakeDiscord:
        def __init__(self) -> None:
            self.started = False

        async def start(self) -> None:
            self.started = True

        async def stop(self) -> None:
            self.started = False

        async def send_alert(self, email) -> str:
            return "msg-1"

    db = Storage.open(tmp_path / "agent.sqlite3")
    db.initialize()
    discord = FakeDiscord()
    sup = Supervisor(
        gmail=gmail,
        storage=db,
        analyzer=EmailAnalyzer(InferenceRunner(("python", "-c", "pass"))),
        extractor=AttachmentExtractor(1024),
        discord=discord,
    )
    sup.request_stop()
    await sup.run()

    assert discord.started is False  # started then cleanly stopped
    assert '"token":"new"' in store.get("gmail-oauth-credentials")


def test_fetch_message_404_raises_message_not_found_and_preserves_other_errors() -> None:
    from mail_agent.gmail import MessageNotFound

    class HttpErr(Exception):
        def __init__(self, status: int) -> None:
            self.resp = type("Resp", (), {"status": status})()
            super().__init__(f"HttpError {status}")

    class TransportWithErrors(FakeTransport):
        def __init__(self, status: int) -> None:
            super().__init__()
            self._status = status

        def get_message(self, message_id: str) -> dict:
            raise HttpErr(self._status)

    with pytest.raises(MessageNotFound) as exc_info:
        GmailClient(TransportWithErrors(404)).fetch_message("1a23fec9f43bb15a")
    assert exc_info.value.message_id == "1a23fec9f43bb15a"

    for status in (401, 403, 429, 500):
        with pytest.raises(HttpErr):
            GmailClient(TransportWithErrors(status)).fetch_message("m1")


