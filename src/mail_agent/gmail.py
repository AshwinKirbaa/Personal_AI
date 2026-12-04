import base64
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Any, Protocol

from mail_agent.models import AttachmentMeta, EmailEnvelope
from mail_agent.secrets import SecretStore


def configure_oauth_logging() -> None:
    """Configure google_auth_oauthlib.flow logger to prevent writing raw OAuth URLs."""
    import logging
    import re

    oauth_logger = logging.getLogger("google_auth_oauthlib.flow")

    class _Filter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            def redact(text: str) -> str:
                text = re.sub(
                    r"https?://accounts\.google\.com/o/oauth2[^\s'\"]*",
                    "[REDACTED_OAUTH_URL]",
                    text,
                )
                text = re.sub(r"(?i)(code)=[\w\-.~%/]+", r"\1=[REDACTED]", text)
                text = re.sub(r"(?i)(state)=[\w\-.~%]+", r"\1=[REDACTED]", text)
                text = re.sub(r"(?i)(code_challenge)=[\w\-.~%]+", r"\1=[REDACTED]", text)
                text = re.sub(r"(?i)(client_id)=[\w\-.~%@]+", r"\1=[REDACTED]", text)
                text = re.sub(r"(?i)(redirect_uri)=[\w\-.~%:/]+", r"\1=[REDACTED]", text)
                return text

            if record.msg and isinstance(record.msg, str):
                record.msg = redact(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {
                        k: redact(v) if isinstance(v, str) else v
                        for k, v in record.args.items()
                    }
                elif isinstance(record.args, tuple):
                    record.args = tuple(
                        redact(a) if isinstance(a, str) else a for a in record.args
                    )
            return True

    # Avoid duplicate filters
    for f in list(oauth_logger.filters):
        if f.__class__.__name__ == "_Filter":
            return
    oauth_logger.addFilter(_Filter())


GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
_CREDENTIAL_KEY = "gmail-oauth-credentials"
logger = logging.getLogger("mail_agent.gmail")


class HistoryExpired(RuntimeError):
    pass


class MessageNotFound(LookupError):
    def __init__(self, message_id: str) -> None:
        self.message_id = message_id
        super().__init__(f"Gmail message not found: {message_id}")


@dataclass(frozen=True)
class SyncBatch:
    message_ids: tuple[str, ...]
    next_cursor: str


class GmailTransport(Protocol):
    def list_messages(self, query: str, page_token: str | None) -> dict: ...
    def get_message(self, message_id: str) -> dict: ...
    def list_history(self, cursor: str, page_token: str | None) -> dict: ...
    def get_attachment(self, message_id: str, attachment_id: str) -> bytes: ...
    def get_profile(self) -> dict: ...


class GmailClient:
    def __init__(self, transport: GmailTransport) -> None:
        self._transport = transport

    @classmethod
    def authorize(
        cls,
        client_secret_path: Path,
        secret_store: SecretStore,
        *,
        allow_interactive: bool = True,
        credentials_loader: Callable[[dict[str, Any], list[str]], Any] | None = None,
        request_factory: Callable[[], Any] | None = None,
        flow_factory: Callable[[str, list[str]], Any] | None = None,
        transport_factory: Callable[[Any], GmailTransport] | None = None,
    ) -> "GmailClient":
        credentials = None
        stored = secret_store.get(_CREDENTIAL_KEY)
        if stored:
            if credentials_loader is None:
                from google.oauth2.credentials import Credentials

                credentials_loader = Credentials.from_authorized_user_info
            credentials = credentials_loader(
                json.loads(stored), [GMAIL_READONLY_SCOPE]
            )
        if credentials is not None and not credentials.valid:
            if getattr(credentials, "expired", False) and getattr(
                credentials, "refresh_token", None
            ):
                try:
                    if request_factory is None:
                        from google.auth.transport.requests import Request

                        request_factory = Request
                    credentials.refresh(request_factory())
                    secret_store.set(_CREDENTIAL_KEY, credentials.to_json())
                except Exception as exc:
                    if not allow_interactive:
                        logger.error(
                            "Gmail OAuth token refresh failed (%s). Run: uv run mail-agent --config agent.env setup",
                            type(exc).__name__,
                        )
                        raise PermissionError(
                            "Gmail authorization expired or could not be refreshed. "
                            "Run: uv run mail-agent --config agent.env setup"
                        ) from exc
                    credentials = None
        if credentials is None or not credentials.valid:
            if not allow_interactive:
                logger.error(
                    "Gmail authorization required in non-interactive mode. Run: uv run mail-agent --config agent.env setup"
                )
                raise PermissionError(
                    "Gmail authorization required. Run: uv run mail-agent --config agent.env setup"
                )
            configure_oauth_logging()
            if flow_factory is None:
                from google_auth_oauthlib.flow import InstalledAppFlow

                flow_factory = InstalledAppFlow.from_client_secrets_file
            flow = flow_factory(str(client_secret_path), [GMAIL_READONLY_SCOPE])
            credentials = flow.run_local_server(port=0)
            secret_store.set(_CREDENTIAL_KEY, credentials.to_json())
        if transport_factory is None:
            transport_factory = _build_google_transport
        return cls(transport_factory(credentials))

    async def initial_backfill(self, since: datetime) -> AsyncIterator[EmailEnvelope]:
        query = f"in:inbox -in:spam -in:trash after:{since.astimezone(UTC):%Y/%m/%d}"
        page_token: str | None = None
        while True:
            page = self._transport.list_messages(query, page_token)
            for item in page.get("messages", []):
                yield self.fetch_message(item["id"])
            page_token = page.get("nextPageToken")
            if not page_token:
                break

    def changes_after(self, cursor: str) -> SyncBatch:
        page_token: str | None = None
        seen: dict[str, None] = {}
        next_cursor = cursor
        while True:
            page = self._transport.list_history(cursor, page_token)
            next_cursor = page.get("historyId", next_cursor)
            for history in page.get("history", []):
                for added in history.get("messagesAdded", []):
                    message_id = added.get("message", {}).get("id")
                    if message_id:
                        seen.setdefault(message_id, None)
            page_token = page.get("nextPageToken")
            if not page_token:
                break
        return SyncBatch(message_ids=tuple(seen), next_cursor=next_cursor)

    def fetch_message(self, message_id: str) -> EmailEnvelope:
        try:
            resource = self._transport.get_message(message_id)
        except Exception as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status is None:
                status = getattr(exc, "status_code", None)
            if status == 404:
                raise MessageNotFound(message_id) from exc
            raise
        return _envelope_from_resource(resource)

    def fetch_attachment(self, message_id: str, attachment_id: str) -> bytes:
        return self._transport.get_attachment(message_id, attachment_id)

    def current_cursor(self) -> str:
        return str(self._transport.get_profile()["historyId"])


def gmail_url(message_id: str, thread_id: str) -> str:
    del message_id
    return f"https://mail.google.com/mail/u/0/#all/{thread_id}"


def _decode_data(value: str | None) -> bytes:
    if not value:
        return b""
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _walk_parts(part: dict) -> list[dict]:
    parts = [part]
    for child in part.get("parts", []):
        parts.extend(_walk_parts(child))
    return parts


def _envelope_from_resource(resource: dict) -> EmailEnvelope:
    payload = resource.get("payload", {})
    headers = {
        item.get("name", "").lower(): item.get("value", "")
        for item in payload.get("headers", [])
    }
    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[AttachmentMeta] = []
    for part in _walk_parts(payload):
        body = part.get("body", {})
        filename = part.get("filename") or ""
        attachment_id = body.get("attachmentId")
        if filename and attachment_id:
            attachments.append(
                AttachmentMeta(
                    attachment_id=attachment_id,
                    filename=filename,
                    mime_type=part.get("mimeType", "application/octet-stream"),
                    size_bytes=int(body.get("size", 0)),
                )
            )
            continue
        decoded = _decode_data(body.get("data")).decode("utf-8", errors="replace")
        if part.get("mimeType") == "text/plain" and decoded:
            text_parts.append(decoded)
        elif part.get("mimeType") == "text/html" and decoded:
            html_parts.append(decoded)
    received_at = datetime.fromtimestamp(int(resource["internalDate"]) / 1000, tz=UTC)
    return EmailEnvelope(
        message_id=resource["id"],
        thread_id=resource["threadId"],
        history_id=resource["historyId"],
        sender=parseaddr(headers.get("from", ""))[1] or headers.get("from", ""),
        recipients=tuple(address for _, address in getaddresses([headers.get("to", "")])),
        subject=headers.get("subject", ""),
        received_at=received_at,
        text_body="\n".join(text_parts),
        html_body="\n".join(html_parts) or None,
        attachments=tuple(attachments),
        label_ids=tuple(resource.get("labelIds", ())),
    )


def is_deliverable_inbox(label_ids: tuple[str, ...]) -> bool:
    labels = set(label_ids)
    if "INBOX" not in labels:
        return False
    if labels & {"SENT", "DRAFT", "SPAM", "TRASH"}:
        return False
    return True


def _build_google_transport(credentials: Any) -> "GoogleGmailTransport":
    from googleapiclient.discovery import build

    return GoogleGmailTransport(build("gmail", "v1", credentials=credentials, cache_discovery=False))


class GoogleGmailTransport:
    def __init__(self, service: Any) -> None:
        self._users = service.users()

    def list_messages(self, query: str, page_token: str | None) -> dict:
        return self._users.messages().list(
            userId="me", q=query, pageToken=page_token, fields="messages/id,nextPageToken"
        ).execute()

    def get_message(self, message_id: str) -> dict:
        return self._users.messages().get(
            userId="me", id=message_id, format="full"
        ).execute()

    def list_history(self, cursor: str, page_token: str | None) -> dict:
        try:
            return self._users.history().list(
                userId="me",
                startHistoryId=cursor,
                historyTypes=["messageAdded"],
                pageToken=page_token,
                fields="history/messagesAdded/message/id,historyId,nextPageToken",
            ).execute()
        except Exception as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status == 404:
                raise HistoryExpired("Gmail history cursor expired") from exc
            raise

    def get_attachment(self, message_id: str, attachment_id: str) -> bytes:
        response = self._users.messages().attachments().get(
            userId="me", messageId=message_id, id=attachment_id
        ).execute()
        return _decode_data(response.get("data"))

    def get_profile(self) -> dict:
        return self._users.getProfile(userId="me").execute()
