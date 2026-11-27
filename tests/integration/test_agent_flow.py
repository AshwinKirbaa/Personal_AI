import sys
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter

from mail_agent.analysis import EmailAnalyzer
from mail_agent.extraction import AttachmentExtractor
from mail_agent.gmail import SyncBatch
from mail_agent.inference import InferenceRunner
from mail_agent.models import AttachmentMeta, EmailEnvelope
from mail_agent.storage import Storage
from mail_agent.supervisor import Supervisor


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


class Gmail:
    def __init__(self, message: EmailEnvelope, pdf: bytes) -> None:
        self.message = message
        self.pdf = pdf
        self.live = False

    async def initial_backfill(self, since):
        if False:
            yield self.message

    def current_cursor(self):
        return "start"

    def changes_after(self, cursor):
        return SyncBatch((self.message.message_id,) if self.live else (), "end" if self.live else "start")

    def fetch_message(self, message_id):
        return self.message

    def fetch_attachment(self, message_id, attachment_id):
        return self.pdf


class Discord:
    def __init__(self) -> None:
        self.alerts: list[str] = []

    async def start(self): pass
    async def stop(self): pass

    async def send_alert(self, alert):
        self.alerts.append(alert.message_id)
        return "discord-1"


@pytest.mark.asyncio
async def test_new_email_with_pdf_is_indexed_notified_and_not_duplicated(tmp_path: Path) -> None:
    model = tmp_path / "fake_model.py"
    model.write_text(
        "import json,sys\njson.load(sys.stdin)\n"
        "print(json.dumps({'model':'fake','data':{"
        "'category':'unknown','importance':'medium','summary':'Project mail',"
        "'relevant_content':'Review the attached document','deadline':None,"
        "'required_action':'Review document','safety_warnings':[]}}))\n",
        encoding="utf-8",
    )
    pdf_buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.write(pdf_buffer)
    pdf = pdf_buffer.getvalue()
    attachment = AttachmentMeta(
        attachment_id="pdf-1",
        filename="offer.pdf",
        mime_type="application/pdf",
        size_bytes=len(pdf),
    )
    message = EmailEnvelope(
        message_id="m1",
        thread_id="t1",
        history_id="h1",
        sender="project@example.com",
        recipients=("me@example.com",),
        subject="Project information",
        received_at=NOW,
        text_body="Please see the document",
        html_body=None,
        attachments=(attachment,),
    )
    gmail = Gmail(message, pdf)
    discord = Discord()
    storage = Storage.open(tmp_path / "mail.sqlite3")
    storage.initialize()
    runner = InferenceRunner((sys.executable, str(model)), timeout_seconds=2)
    app = Supervisor(
        gmail=gmail,
        storage=storage,
        analyzer=EmailAnalyzer(runner),
        extractor=AttachmentExtractor(max_bytes=20 * 1024 * 1024),
        discord=discord,
    )

    await app.poll_once(NOW)
    gmail.live = True
    await app.poll_once(NOW)
    assert await app.drain_alerts_once(NOW) is True
    await app.poll_once(NOW)

    record = storage.get_email("m1")
    assert record is not None
    assert record.attachment_findings == ("offer.pdf: analyzed",)
    assert discord.alerts == ["m1"]
    assert storage.pending_alert_count() == 0
    assert runner.active_pid is None

