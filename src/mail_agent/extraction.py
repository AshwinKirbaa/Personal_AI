import html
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

from mail_agent.models import (
    AttachmentDisposition,
    AttachmentMeta,
    ExtractedAttachment,
)


_DROP_BLOCKS = re.compile(r"(?is)<(script|style|object|iframe)[^>]*>.*?</\1\s*>")
_TAGS = re.compile(r"(?s)<[^>]+>")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class ParsedMessage:
    message_id: str
    subject: str
    sender: str
    recipients: tuple[str, ...]
    text: str
    attachments: tuple[AttachmentMeta, ...]
    raw: EmailMessage


def sanitize_html(value: str) -> str:
    without_active = _DROP_BLOCKS.sub(" ", value)
    without_tags = _TAGS.sub(" ", without_active)
    return _SPACE.sub(" ", html.unescape(without_tags)).strip()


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
            plain.append(content)
        elif part.get_content_type() == "text/html":
            html_parts.append(sanitize_html(content))
    text = "\n".join(plain).strip() or "\n".join(html_parts).strip()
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

