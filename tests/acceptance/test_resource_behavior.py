import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_agent.analysis import EmailAnalyzer
from mail_agent.extraction import AttachmentExtractor
from mail_agent.gmail import SyncBatch
from mail_agent.inference import InferenceRunner
from mail_agent.models import AttachmentMeta, EmailEnvelope
from mail_agent.storage import Storage
from mail_agent.supervisor import Supervisor


NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)


class Gmail:
    live = False

    def __init__(self, message):
        self.message = message

    async def initial_backfill(self, since):
        if False:
            yield self.message

    def current_cursor(self): return "start"
    def changes_after(self, cursor): return SyncBatch(("m1",) if self.live else (), "end" if self.live else "start")
    def fetch_message(self, message_id): return self.message
    def fetch_attachment(self, message_id, attachment_id): return b"attachment details"


class Discord:
    alerts = 0
    async def start(self): pass
    async def stop(self): pass
    async def send_alert(self, alert):
        self.alerts += 1
        return "d1"


@pytest.mark.asyncio
async def test_model_process_exists_only_during_bounded_supervisor_work(tmp_path: Path) -> None:
    worker = tmp_path / "slow_model.py"
    worker.write_text(
        "import json,sys,time\njson.load(sys.stdin)\ntime.sleep(.3)\n"
        "print(json.dumps({'model':'fake','data':{"
        "'category':'unknown','importance':'medium','summary':'Useful update',"
        "'relevant_content':'Read attachment','deadline':None,"
        "'required_action':'Read attachment','safety_warnings':[]}}))\n",
        encoding="utf-8",
    )
    attachment = AttachmentMeta(
        attachment_id="a1", filename="details.txt", mime_type="text/plain", size_bytes=18
    )
    message = EmailEnvelope(
        message_id="m1", thread_id="t1", history_id="h1",
        sender="sender@example.com", recipients=("me@example.com",),
        subject="General update", received_at=NOW, text_body="See attached",
        html_body=None, attachments=(attachment,),
    )
    gmail = Gmail(message)
    discord = Discord()
    store = Storage.open(tmp_path / "mail.sqlite3")
    store.initialize()
    runner = InferenceRunner((sys.executable, str(worker)), timeout_seconds=2)
    app = Supervisor(
        gmail=gmail, storage=store, analyzer=EmailAnalyzer(runner),
        extractor=AttachmentExtractor(max_bytes=1000), discord=discord,
    )

    assert runner.active_pid is None
    await app.poll_once(NOW)
    gmail.live = True
    work = asyncio.create_task(app.poll_once(NOW))
    for _ in range(100):
        if runner.active_pid is not None:
            break
        await asyncio.sleep(0.01)
    assert runner.active_pid is not None
    await work
    assert runner.active_pid is None
    assert await app.drain_alerts_once(NOW) is True
    assert discord.alerts == 1

