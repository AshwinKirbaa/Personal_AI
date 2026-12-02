import html
from html.parser import HTMLParser
import re
import subprocess
import tempfile
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Callable
from urllib.parse import parse_qs, urlparse

from mail_agent.models import (
    AttachmentDisposition,
    AttachmentMeta,
    ExtractedAttachment,
)


@dataclass(frozen=True)
class ParsedMessage:
    message_id: str
    subject: str
    sender: str
    recipients: tuple[str, ...]
    text: str
    attachments: tuple[AttachmentMeta, ...]
    raw: EmailMessage


_DROP_BLOCKS = re.compile(r"(?is)<(script|style|object|iframe|head|svg|button)[^>]*>.*?</\1\s*>")
_MIME_COMMENTS = re.compile(r"(?s)<!--.*?-->")
_QUOTED_REPLY_HEADER = re.compile(
    r"(?m)^(On\s+.+?\s+wrote:|From:\s+.+?\nSent:\s+.+?\nTo:\s+.+?\nSubject:\s+.+?|---------- Forwarded message ---------).*",
    re.IGNORECASE,
)
_TRACKING_DOMAINS = {
    "cts.indeed.com",
    "click.google.com",
    "mandrillapp.com",
    "sendgrid.net",
    "cmail19.com",
    "cmail20.com",
    "list-manage.com",
    "trk.email",
    "trk.klaviyo.com",
}
_BOILERPLATE_LINE_PATTERNS = [
    re.compile(r"^(view\s+in\s+browser|view\s+online|having\s+trouble\s+viewing)", re.IGNORECASE),
    re.compile(r"^(unsubscribe|opt\s*out|manage\s+(your\s+)?(email\s+)?(preferences|subscriptions|settings))", re.IGNORECASE),
    re.compile(r"^(privacy\s+policy|terms\s+of\s+service|terms\s+and\s+conditions|all\s+rights\s+reserved)", re.IGNORECASE),
    re.compile(r"^(do\s+not\s+reply\s+to\s+this\s+email|this\s+is\s+an\s+automated\s+message)", re.IGNORECASE),
    re.compile(r"^(follow\s+us|connect\s+with\s+us|download\s+the\s+app)", re.IGNORECASE),
]


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._pieces: list[str] = []
        self._hide_tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        style = attrs_dict.get("style", "").lower().replace(" ", "")

        if tag_lower in ("script", "style", "object", "iframe", "head", "svg"):
            self._hide_tags.append(tag_lower)
            return
        if "display:none" in style or "visibility:hidden" in style:
            self._hide_tags.append(tag_lower)
            return

        if not self._hide_tags and tag_lower in ("p", "div", "br", "hr", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
            if self._pieces and not self._pieces[-1].endswith((" ", "\n")):
                self._pieces.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if self._hide_tags and self._hide_tags[-1] == tag_lower:
            self._hide_tags.pop()
            return

        if not self._hide_tags and tag_lower in ("p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6"):
            if self._pieces and not self._pieces[-1].endswith((" ", "\n")):
                self._pieces.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._hide_tags:
            self._pieces.append(data)

    def get_text(self) -> str:
        return "".join(self._pieces)


def is_tracking_or_boilerplate_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False
        if parsed.netloc.lower() in _TRACKING_DOMAINS:
            return True
        if "/v3/" in parsed.path and "indeed.com" in parsed.netloc.lower():
            return True
        if any(token in parsed.path.lower() for token in ("track", "click", "unsubscribe", "optout")):
            return True
        qs = parse_qs(parsed.query)
        if any(k.lower().startswith("utm_") for k in qs):
            # Check if it has tracking params
            if len(url) > 150:
                return True
    except Exception:
        pass
    return False


def clean_email_text(text: str) -> str:
    # 1. Strip HTML conditional-comment fragments and image labels
    text = re.sub(r"<!--\[if[^\]]*\]>.*?<!\[endif\]-->", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<!--\[if[^\]]*\]?", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<!\[endif\]-->", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\[image:[^\]]*\]", " ", text, flags=re.IGNORECASE)

    # 2. Truncate quoted replies and forwarded headers
    match = _QUOTED_REPLY_HEADER.search(text)
    if match:
        text = text[:match.start()]

    # 2. Split lines and filter boilerplate
    lines = text.splitlines()
    cleaned_lines: list[str] = []
    seen_lines: set[str] = set()

    for line in lines:
        stripped = re.sub(r"[ \t]+", " ", line).strip()
        if not stripped:
            if cleaned_lines and cleaned_lines[-1] != "":
                cleaned_lines.append("")
            continue

        # Filter out standalone non-IP URLs and strip inline non-IP URLs
        _ip_url = re.match(r"https?://\d+\.\d+\.\d+\.\d+", stripped)
        if (stripped.startswith("http://") or stripped.startswith("https://")) and not _ip_url:
            continue
        if not re.search(r"https?://\d+\.\d+\.\d+\.\d+", stripped):
            stripped = re.sub(r"https?://\S+", "", stripped).strip()
        if not stripped:
            continue

        # Filter out UI/navigation controls ("View online", "Get App", "Yes/No")
        if re.fullmatch(
            r"(?:view online|get app|yes|no|yes\s*/\s*no|unsubscribe|manage preferences)",
            stripped,
            flags=re.IGNORECASE,
        ):
            continue

        # Filter out boilerplate / unsubscribe / legal lines
        if any(pat.search(stripped) for pat in _BOILERPLATE_LINE_PATTERNS):
            continue

        # Deduplicate consecutive or exact repeated boilerplate lines (responsive templates often repeat text)
        line_lower = stripped.lower()
        if line_lower in seen_lines and len(stripped) < 40 and not any(c.isdigit() for c in stripped):
            continue
        if len(stripped) < 40:
            seen_lines.add(line_lower)

        cleaned_lines.append(stripped)

    result = "\n".join(cleaned_lines).strip()
    return result


def sanitize_html(value: str) -> str:
    # First drop active/dangerous tags and HTML comments
    without_comments = _MIME_COMMENTS.sub(" ", value)
    without_active = _DROP_BLOCKS.sub(" ", without_comments)

    parser = _HTMLTextExtractor()
    try:
        parser.feed(without_active)
        raw_text = parser.get_text()
    except Exception:
        # Fallback to regex tag stripper if parser encounters critical error
        raw_text = re.sub(r"(?s)<[^>]+>", " ", without_active)

    raw_text = html.unescape(raw_text)
    return clean_email_text(raw_text)


def parse_message(raw: bytes, max_text_chars: int = 100_000) -> ParsedMessage:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    plain: list[str] = []
    html_parts: list[str] = []
    attachments: list[AttachmentMeta] = []
    for part in message.walk():
        if part.is_multipart():
            continue
        disposition = part.get_content_disposition()
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if disposition == "attachment" or filename:
            attachments.append(
                AttachmentMeta(
                    attachment_id=part.get("Content-ID") or filename or f"part-{len(attachments)}",
                    filename=filename or f"attachment-{len(attachments)}",
                    mime_type=part.get_content_type(),
                    size_bytes=len(payload),
                )
            )
            continue
        try:
            content = part.get_content()
        except (LookupError, UnicodeError):
            content = payload.decode("utf-8", errors="replace")
        if not isinstance(content, str):
            continue
        if part.get_content_type() == "text/plain":
            plain.append(clean_email_text(content))
        elif part.get_content_type() == "text/html":
            html_parts.append(sanitize_html(content))
    text = "\n".join(part for part in plain if part.strip()).strip() or "\n".join(part for part in html_parts if part.strip()).strip()
    return ParsedMessage(
        message_id=(message.get("Message-ID") or "unknown").strip("<>"),
        subject=str(message.get("Subject") or ""),
        sender=parseaddr(str(message.get("From") or ""))[1],
        recipients=tuple(
            address
            for header in message.get_all("To", [])
            for _, address in [parseaddr(str(header))]
            if address
        ),
        text=text[:max_text_chars],
        attachments=tuple(attachments),
        raw=message,
    )


_ALLOWED: dict[str, set[str]] = {
    ".txt": {"text/plain"},
    ".pdf": {"application/pdf"},
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".pptx": {"application/vnd.openxmlformats-officedocument.presentationml.presentation"},
}


class AttachmentExtractor:
    def __init__(
        self,
        max_bytes: int,
        max_text_chars: int = 100_000,
        ocr: Callable[[bytes, str], str] | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        self.max_text_chars = max_text_chars
        self.ocr = ocr or _tesseract_ocr

    def can_analyze(self, meta: AttachmentMeta) -> bool:
        suffix = Path(meta.filename).suffix.lower()
        return (
            suffix in _ALLOWED
            and meta.mime_type in _ALLOWED[suffix]
            and meta.size_bytes <= self.max_bytes
        )

    def extract(self, meta: AttachmentMeta, stream: BinaryIO) -> ExtractedAttachment:
        suffix = Path(meta.filename).suffix.lower()
        if suffix not in _ALLOWED or meta.mime_type not in _ALLOWED[suffix]:
            return ExtractedAttachment(
                meta=meta, disposition=AttachmentDisposition.SKIPPED_UNSAFE
            )
        if meta.size_bytes > self.max_bytes:
            return ExtractedAttachment(
                meta=meta, disposition=AttachmentDisposition.SKIPPED_OVERSIZE
            )
        try:
            content = stream.read(self.max_bytes + 1)
            if len(content) > self.max_bytes:
                return ExtractedAttachment(
                    meta=meta, disposition=AttachmentDisposition.SKIPPED_OVERSIZE
                )
            text = self._extract_allowed(suffix, content)[: self.max_text_chars]
            return ExtractedAttachment(
                meta=meta, disposition=AttachmentDisposition.ANALYZED, text=text
            )
        except Exception as exc:  # parser failures are isolated to this attachment
            return ExtractedAttachment(
                meta=meta,
                disposition=AttachmentDisposition.FAILED,
                error=str(exc),
            )

    def _extract_allowed(self, suffix: str, content: bytes) -> str:
        if suffix == ".txt":
            return content.decode("utf-8", errors="replace")
        if suffix in {".png", ".jpg", ".jpeg"}:
            return self.ocr(content, suffix)
        if suffix == ".pdf":
            from pypdf import PdfReader

            return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages)
        if suffix == ".docx":
            from docx import Document

            return "\n".join(paragraph.text for paragraph in Document(BytesIO(content)).paragraphs)
        if suffix == ".xlsx":
            from openpyxl import load_workbook

            workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
            return "\n".join(
                "\t".join("" if value is None else str(value) for value in row)
                for sheet in workbook.worksheets
                for row in sheet.iter_rows(values_only=True)
            )
        if suffix == ".pptx":
            from pptx import Presentation

            return "\n".join(
                shape.text
                for slide in Presentation(BytesIO(content)).slides
                for shape in slide.shapes
                if hasattr(shape, "text") and shape.text
            )
        raise ValueError("unsupported attachment type")


def _tesseract_ocr(content: bytes, suffix: str) -> str:
    path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as temp:
            temp.write(content)
            path = Path(temp.name)
        completed = subprocess.run(
            ["tesseract", str(path), "stdout"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return completed.stdout
    finally:
        if path is not None:
            path.unlink(missing_ok=True)

