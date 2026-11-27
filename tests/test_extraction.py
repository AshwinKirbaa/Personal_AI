from email.message import EmailMessage
from io import BytesIO

import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pypdf import PdfWriter

from mail_agent.extraction import AttachmentExtractor, parse_message, sanitize_html
from mail_agent.models import AttachmentDisposition, AttachmentMeta


def raw_multipart_message() -> bytes:
    message = EmailMessage()
    message["Message-ID"] = "<msg-1@example.com>"
    message["Subject"] = "=?utf-8?q?Internship_=E2=80=93_interview?="
    message["From"] = "Jobs <jobs@example.com>"
    message["To"] = "me@example.com"
    message["Date"] = "Fri, 27 Nov 2026 10:00:00 +0000"
    message.set_content("Plain instructions before Friday.")
    message.add_alternative(
        "<p>HTML instructions</p><script>steal()</script>"
        '<img src="https://tracker.example/pixel">',
        subtype="html",
    )
    message.add_attachment(
        b"attachment text", maintype="text", subtype="plain", filename="details.txt"
    )
    return message.as_bytes()


def test_parse_message_prefers_plain_text_and_lists_attachments() -> None:
    parsed = parse_message(raw_multipart_message())

    assert parsed.subject == "Internship – interview"
    assert parsed.sender == "jobs@example.com"
    assert parsed.text == "Plain instructions before Friday."
    assert parsed.attachments[0].filename == "details.txt"
    assert parsed.attachments[0].size_bytes == len(b"attachment text")


def test_sanitize_html_removes_active_content_and_does_not_fetch() -> None:
    sanitized = sanitize_html(
        '<p>Hello <b>there</b></p><script>alert(1)</script>'
        '<a href="https://bad.example">click</a><img src="https://tracker.example/p">'
    )

    assert sanitized == "Hello there click"
    assert "alert" not in sanitized
    assert "https://" not in sanitized


def test_parse_message_uses_sanitized_html_fallback_and_bounds_text() -> None:
    message = EmailMessage()
    message["Message-ID"] = "<msg-2@example.com>"
    message["Subject"] = "HTML only"
    message["From"] = "sender@example.com"
    message["Date"] = "Fri, 27 Nov 2026 10:00:00 +0000"
    message.set_content("<p>1234567890</p>", subtype="html")

    parsed = parse_message(message.as_bytes(), max_text_chars=5)

    assert parsed.text == "12345"


def test_malformed_message_degrades_to_bounded_text() -> None:
    parsed = parse_message(b"Subject: broken\n\nbody\xfftext", max_text_chars=20)

    assert parsed.subject == "broken"
    assert len(parsed.text) <= 20


def meta(filename: str, mime_type: str, size: int = 4) -> AttachmentMeta:
    return AttachmentMeta(
        attachment_id="att-1", filename=filename, mime_type=mime_type, size_bytes=size
    )


@pytest.mark.parametrize(
    "filename,mime_type",
    [
        ("macro.docm", "application/vnd.ms-word.document.macroEnabled.12"),
        ("archive.zip", "application/zip"),
        ("run.exe", "application/octet-stream"),
        ("fake.pdf", "application/x-msdownload"),
        ("nested.eml", "message/rfc822"),
    ],
)
def test_unsafe_or_mismatched_attachments_are_skipped_without_reading(
    filename: str, mime_type: str
) -> None:
    stream = BytesIO(b"data")
    extractor = AttachmentExtractor(max_bytes=20 * 1024 * 1024)

    result = extractor.extract(meta(filename, mime_type), stream)

    assert result.disposition is AttachmentDisposition.SKIPPED_UNSAFE
    assert stream.tell() == 0


def test_oversized_attachment_is_skipped_before_reading() -> None:
    stream = BytesIO(b"data")
    extractor = AttachmentExtractor(max_bytes=20)

    result = extractor.extract(meta("large.txt", "text/plain", size=21), stream)

    assert result.disposition is AttachmentDisposition.SKIPPED_OVERSIZE
    assert stream.tell() == 0


def test_policy_can_be_checked_before_attachment_download() -> None:
    extractor = AttachmentExtractor(max_bytes=20)

    assert extractor.can_analyze(meta("notes.txt", "text/plain", size=20)) is True
    assert extractor.can_analyze(meta("run.exe", "application/octet-stream", size=4)) is False
    assert extractor.can_analyze(meta("large.txt", "text/plain", size=21)) is False


def test_text_attachment_is_decoded_and_bounded() -> None:
    extractor = AttachmentExtractor(max_bytes=100, max_text_chars=5)

    result = extractor.extract(meta("notes.txt", "text/plain", 10), BytesIO(b"abcdefghij"))

    assert result.disposition is AttachmentDisposition.ANALYZED
    assert result.text == "abcde"


def test_image_uses_local_ocr_adapter() -> None:
    seen: list[bytes] = []
    extractor = AttachmentExtractor(
        max_bytes=100,
        ocr=lambda content, suffix: seen.append(content) or f"OCR from {suffix}",
    )

    result = extractor.extract(meta("scan.png", "image/png"), BytesIO(b"png!"))

    assert result.disposition is AttachmentDisposition.ANALYZED
    assert result.text == "OCR from .png"
    assert seen == [b"png!"]


def test_parser_failure_is_isolated_to_attachment() -> None:
    def failing_ocr(content: bytes, suffix: str) -> str:
        raise RuntimeError("parser failed")

    extractor = AttachmentExtractor(max_bytes=100, ocr=failing_ocr)
    result = extractor.extract(meta("scan.jpg", "image/jpeg"), BytesIO(b"jpg!"))

    assert result.disposition is AttachmentDisposition.FAILED
    assert result.error == "parser failed"


def test_pdf_is_parsed_without_execution() -> None:
    content = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(content)
    payload = content.getvalue()

    result = AttachmentExtractor(max_bytes=10_000).extract(
        meta("document.pdf", "application/pdf", len(payload)), BytesIO(payload)
    )

    assert result.disposition is AttachmentDisposition.ANALYZED


def test_docx_text_is_extracted() -> None:
    document = Document()
    document.add_paragraph("Interview details")
    content = BytesIO()
    document.save(content)
    payload = content.getvalue()

    result = AttachmentExtractor(max_bytes=100_000).extract(
        meta(
            "details.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            len(payload),
        ),
        BytesIO(payload),
    )

    assert result.text == "Interview details"


def test_xlsx_values_are_extracted() -> None:
    workbook = Workbook()
    workbook.active.append(["Deadline", "Friday"])
    content = BytesIO()
    workbook.save(content)
    payload = content.getvalue()

    result = AttachmentExtractor(max_bytes=100_000).extract(
        meta(
            "details.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            len(payload),
        ),
        BytesIO(payload),
    )

    assert result.text == "Deadline\tFriday"


def test_pptx_text_is_extracted() -> None:
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Internship presentation"
    content = BytesIO()
    presentation.save(content)
    payload = content.getvalue()

    result = AttachmentExtractor(max_bytes=100_000).extract(
        meta(
            "details.pptx",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            len(payload),
        ),
        BytesIO(payload),
    )

    assert result.text == "Internship presentation"

