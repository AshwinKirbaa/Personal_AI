# Personal Email Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a free, local, read-only Gmail agent that wakes to analyze useful email and safe attachments, notifies a private Discord channel, and answers authorized questions about indexed mail.

**Architecture:** A small async Python supervisor polls Gmail and maintains a Discord connection while SQLite holds synchronization state, message evidence, and durable work. Deterministic parsing and safety rules run first; a configured ARM64-compatible local model command starts as a child process only for bounded inference work and exits after the queue drains.

**Tech Stack:** Python 3.12, asyncio, SQLite/FTS5, Google Gmail API and OAuth desktop flow, discord.py, Pydantic, pytest, pytest-asyncio, respx, pypdf, python-docx, openpyxl, python-pptx, Pillow, Tesseract OCR, keyring/Windows Credential Manager, external local-model runner configured after device benchmarking.

**Spec:** `docs/superpowers/specs/2026-11-26-personal-email-agent-design.md`

## Global Constraints

- Target Windows on ARM: Snapdragon X Plus, Qualcomm Adreno, Qualcomm Hexagon NPU, 16 GB RAM, no NVIDIA GPU.
- No paid service, cloud AI, subscription, or per-token dependency.
- Gmail OAuth scope must be exactly read-only; no email mutation code or permissions.
- Discord access is limited to one configured user ID, guild ID, and private channel ID.
- The resident supervisor must not load the model runtime; inference runs in a bounded child process and exits after work.
- Poll Gmail every two minutes by default, plus startup and network-recovery catch-up.
- First run indexes the prior 30 days without sending historical alerts.
- Analyze PDF, plain text, common raster images with OCR-only, and standard non-macro Office files up to 20 MB each.
- Never execute attachments, macros, scripts, installers, archives, active content, or embedded links.
- Retain extracted/indexed evidence indefinitely until the user runs the manual local-data deletion control; never retain attachment binaries.
- Mask passwords, one-time codes, authentication links, financial identifiers, and comparable secrets before Discord output and ordinary logs.
- Every notification includes an **Open original in Gmail** URL button.

## Review Focus

- Gmail history cursor expires after extended downtime: bounded resync must deduplicate stored message IDs and preserve new mail.
- Shutdown occurs after indexing but before Discord delivery: restart must deliver the pending alert exactly once in normal operation.
- MIME/attachment is malformed, mislabeled, nested, or oversized: skip safely and continue the rest of the message.
- A Discord interaction comes from the wrong user, guild, or channel: disclose nothing and do not invoke retrieval/model work.
- A large catch-up burst or long document arrives: enforce sequential bounded work and text limits without losing synchronization state.

---

## File Structure

```text
pyproject.toml                         Packaging, runtime and test dependencies, CLI entry points
.env.example                          Non-secret configuration names only
.gitignore                            Secrets, local state, model artifacts, caches
src/mail_agent/config.py              Validated settings and application paths
src/mail_agent/models.py              Shared immutable domain types and enums
src/mail_agent/storage.py             SQLite schema, transactions, FTS, work ledger
src/mail_agent/secrets.py             Windows-backed token/secret storage interface
src/mail_agent/gmail.py               Gmail OAuth, history sync, message fetch, Gmail URLs
src/mail_agent/extraction.py          MIME normalization and safe attachment extraction
src/mail_agent/safety.py              Sensitive-data masking and deterministic signals
src/mail_agent/inference.py           Lazy child-process local model adapter
src/mail_agent/analysis.py            Classification/summarization pipeline
src/mail_agent/discord_bot.py         Authorized alerts, buttons, and query commands
src/mail_agent/supervisor.py          Polling, queues, retries, lifecycle orchestration
src/mail_agent/cli.py                 Setup, run, health, and delete-local-data commands
scripts/register_startup.ps1          Idempotent Windows Task Scheduler registration
scripts/unregister_startup.ps1        Removes only this application's scheduled task
tests/...                             Unit, contract, integration, and resource tests
docs/setup.md                         Owner-facing Gmail, Discord, model, OCR, startup setup
```

### Task 1: Project Foundation, Configuration, and Domain Contracts

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`
- Create: `src/mail_agent/__init__.py`, `src/mail_agent/config.py`, `src/mail_agent/models.py`
- Test: `tests/test_config.py`, `tests/test_models.py`

**Interfaces:**
- Consumes: none
- Produces: `Settings.load() -> Settings`; `EmailEnvelope`, `AttachmentMeta`, `ExtractedAttachment`, `AnalyzedEmail`, `StoredEmail`, `SyncState`, `PendingAlert`; enums `MailCategory`, `Importance`, `AttachmentDisposition`

- [ ] **Step 1: Write failing configuration tests** for required Gmail credential path, Discord IDs/token key name, two-minute default poll interval, 20 MB limit, 30-day backfill, local app-data paths, and rejection of missing/invalid IDs.
- [ ] **Step 2: Run `pytest tests/test_config.py -v`** and verify collection/import failure.
- [ ] **Step 3: Create packaging and `Settings`** using Pydantic settings; keep secrets out of `.env.example`, expose command/config names only, and define console entry point `mail-agent = mail_agent.cli:main`.
- [ ] **Step 4: Write failing domain serialization tests** asserting stable enums, timezone-aware timestamps, Gmail IDs, attachment metadata, evidence/source references, and validation of model outputs.
- [ ] **Step 5: Implement the shared frozen domain models** in `models.py`; keep Gmail/Discord SDK types outside these contracts.
- [ ] **Step 6: Run `pytest tests/test_config.py tests/test_models.py -v`** and expect all tests to pass.
- [ ] **Step 7: Initialize Git if needed and commit** with `chore: scaffold personal email agent`.

### Task 2: Durable SQLite Memory and Work Ledger

**Files:**
- Create: `src/mail_agent/storage.py`
- Test: `tests/test_storage.py`

**Interfaces:**
- Consumes: domain types from Task 1
- Produces: `Storage.open(path: Path) -> Storage`; `initialize()`, `get_sync_state()`, `save_processed_email(email, next_cursor, alert_required)`, `claim_pending_alert()`, `complete_alert()`, `release_alert()`, `search(query, limit)`, `delete_all_local_data()`

- [ ] **Step 1: Write failing schema/round-trip tests** for migrations, processed-message uniqueness, email/attachment fields, FTS search, sync cursor, and alert ledger.
- [ ] **Step 2: Run `pytest tests/test_storage.py -v`** and verify failure because `Storage` is absent.
- [ ] **Step 3: Implement schema and transactional writes** so email evidence, processed ID, next Gmail cursor, and optional pending alert commit atomically.
- [ ] **Step 4: Add crash/idempotency tests** proving duplicate Gmail IDs do not create duplicate records and a claimed-but-uncompleted alert becomes available after its lease expires.
- [ ] **Step 5: Implement leased alert claiming and bounded FTS retrieval** with deterministic timestamp ordering and source IDs.
- [ ] **Step 6: Add retention-control test** proving `delete_all_local_data()` removes indexed mail, cursors, and pending work but does not touch configuration/credentials.
- [ ] **Step 7: Run `pytest tests/test_storage.py -v`** and expect all tests to pass.
- [ ] **Step 8: Commit** with `feat: add durable email memory and work ledger`.

### Task 3: MIME Parsing, Attachment Guardrails, and Extraction

**Files:**
- Create: `src/mail_agent/extraction.py`
- Create: `tests/fixtures/mail/` with synthetic MIME fixtures only
- Test: `tests/test_extraction.py`

**Interfaces:**
- Consumes: `EmailEnvelope`, `AttachmentMeta`, `ExtractedAttachment`, settings size/type limits
- Produces: `parse_message(raw: bytes) -> ParsedMessage`; `AttachmentExtractor.extract(meta, stream) -> ExtractedAttachment`; `sanitize_html(html) -> str`

- [ ] **Step 1: Write failing MIME tests** for multipart alternatives, nested messages, sanitized HTML, encoded headers, malformed MIME, and bounded normalized body text.
- [ ] **Step 2: Run `pytest tests/test_extraction.py -v`** and verify failure.
- [ ] **Step 3: Implement MIME normalization** without browser rendering, external fetches, or active content; prefer plain text and sanitize HTML fallback.
- [ ] **Step 4: Write failing attachment policy tests** for allowed PDF/TXT/PNG/JPEG/DOCX/XLSX/PPTX, 20 MB boundary, macro-enabled files, archives, executables, MIME/extension mismatch, and nested/oversized payloads.
- [ ] **Step 5: Implement allowlist-before-download/extraction policy** returning explicit `ANALYZED`, `SKIPPED_UNSAFE`, `SKIPPED_OVERSIZE`, or `FAILED` dispositions.
- [ ] **Step 6: Write failing extractor tests** for PDF, Office, text, and OCR adapters using tiny synthetic files; assert extracted text limits and temporary-file cleanup on success and exception.
- [ ] **Step 7: Implement non-executing parsers and local Tesseract OCR adapter** with sequential chunking and no durable binary storage.
- [ ] **Step 8: Run `pytest tests/test_extraction.py -v`** and expect all tests to pass.
- [ ] **Step 9: Commit** with `feat: safely extract email bodies and attachments`.

### Task 4: Safety Rules and Lazy Local Inference

**Files:**
- Create: `src/mail_agent/safety.py`, `src/mail_agent/inference.py`
- Test: `tests/test_safety.py`, `tests/test_inference.py`

**Interfaces:**
- Consumes: normalized body/attachment text and configuration
- Produces: `mask_sensitive(text: str) -> str`; `detect_signals(message: ParsedMessage) -> SafetySignals`; `InferenceRunner.run(request: InferenceRequest) -> InferenceResult`; `InferenceRunner.close()`

- [ ] **Step 1: Write failing masking tests** for one-time codes, password-reset/authentication URLs, financial identifiers, and ordinary dates/numbers that must remain readable.
- [ ] **Step 2: Implement bounded deterministic masking and safety signals** without visiting links; preserve reasons and uncertainty rather than declaring messages safe.
- [ ] **Step 3: Write failing runner contract tests** using a fake child executable: no process at construction/idle, JSON request/response, timeout, invalid output, nonzero exit, max input, and process exit after each bounded job or grace-period drain.
- [ ] **Step 4: Implement `InferenceRunner`** as an async subprocess adapter configured by executable/model/arguments; validate structured output with Task 1 models and guarantee termination in `finally` paths.
- [ ] **Step 5: Add resource-behavior test** proving importing/constructing the supervisor-facing runner does not import a model SDK or start a process.
- [ ] **Step 6: Run `pytest tests/test_safety.py tests/test_inference.py -v`** and expect all tests to pass.
- [ ] **Step 7: Commit** with `feat: add safety filters and lazy local inference`.

### Task 5: Email Analysis Pipeline

**Files:**
- Create: `src/mail_agent/analysis.py`
- Test: `tests/test_analysis.py`

**Interfaces:**
- Consumes: `ParsedMessage`, extraction results, `SafetySignals`, `InferenceRunner`
- Produces: `EmailAnalyzer.analyze(message: ParsedMessage) -> AnalyzedEmail`; `EmailAnalyzer.answer(question: str, evidence: list[StoredEmail]) -> Answer`

- [ ] **Step 1: Write failing classification tests** for internship/interview/deadline, login/account creation, security alert, personal action, promotion, spam, suspicious mail, and unknown cases.
- [ ] **Step 2: Implement deterministic preclassification and bounded inference prompts** that request category, importance, summary, relevant content, deadline/action, uncertainty, and attachment findings as validated JSON.
- [ ] **Step 3: Write failing usefulness/notification tests** asserting useful and safety-relevant mail alerts, obvious promotion can remain silent, and uncertainty does not silently discard mail with a detected deadline/action.
- [ ] **Step 4: Implement alert decision policy** separately from classification so it can be tuned/tested without changing retrieval.
- [ ] **Step 5: Write failing answer tests** for evidence citation, ambiguity, no evidence, masked output, and bounded context selection.
- [ ] **Step 6: Implement question answering** over supplied evidence only; include Gmail source IDs/URLs and explicitly refuse to invent missing facts.
- [ ] **Step 7: Run `pytest tests/test_analysis.py -v`** and expect all tests to pass.
- [ ] **Step 8: Commit** with `feat: classify summarize and answer from email evidence`.

### Task 6: Read-only Gmail OAuth, Fetch, and Synchronization

**Files:**
- Create: `src/mail_agent/secrets.py`, `src/mail_agent/gmail.py`
- Test: `tests/test_secrets.py`, `tests/test_gmail.py`

**Interfaces:**
- Consumes: `Settings`, `SyncState`, `EmailEnvelope`; keyring-backed secret store
- Produces: `GmailClient.authorize()`; `initial_backfill(since: datetime) -> AsyncIterator[EmailEnvelope]`; `changes_after(cursor: str) -> SyncBatch`; `fetch_message(id) -> EmailEnvelope`; `fetch_attachment(...)`; `gmail_url(message_id, thread_id) -> str`

- [ ] **Step 1: Write failing secret-store tests** proving OAuth refresh and Discord tokens use a keyring abstraction and never serialize to config/log output.
- [ ] **Step 2: Implement Windows Credential Manager through `keyring`** with an in-memory fake for tests.
- [ ] **Step 3: Write failing Gmail request tests** asserting the exact Gmail read-only scope, desktop OAuth flow, 30-day query, pagination, fields requested, message/thread URL construction, and no mutation endpoints.
- [ ] **Step 4: Implement Gmail adapter** behind a narrow transport interface so HTTP/API behavior is testable without a live account.
- [ ] **Step 5: Write failing history tests** for pagination, duplicate IDs, expired cursor, network errors, and a large catch-up batch processed in bounded pages.
- [ ] **Step 6: Implement history synchronization and explicit `HistoryExpired` result**; leave resync/dedup orchestration to Task 8.
- [ ] **Step 7: Run `pytest tests/test_secrets.py tests/test_gmail.py -v`** and expect all tests to pass.
- [ ] **Step 8: Commit** with `feat: add read-only Gmail synchronization`.

### Task 7: Authorized Discord Alerts and Questions

**Files:**
- Create: `src/mail_agent/discord_bot.py`
- Test: `tests/test_discord_bot.py`

**Interfaces:**
- Consumes: `PendingAlert`, `AnalyzedEmail`, `Storage.search`, `EmailAnalyzer.answer`, allowlisted Discord IDs
- Produces: `DiscordAgent.start()`, `stop()`, `send_alert(alert) -> DiscordMessageId`; registered `/mail ask` and `/mail status` interactions

- [ ] **Step 1: Write failing authorization tests** for allowed user+guild+channel and each wrong/missing identity; assert unauthorized requests return no email data and do not call storage or inference.
- [ ] **Step 2: Implement centralized authorization guard** applied before command parsing, retrieval, logging content, or model calls.
- [ ] **Step 3: Write failing alert-rendering tests** for relevant body/attachment content, category, deadline/action, safety warning, sensitive masking, Discord length splitting, and URL button labeled `Open original in Gmail`.
- [ ] **Step 4: Implement embeds/messages and Gmail URL button** while keeping deadline/action and warning visible when content is split or trimmed.
- [ ] **Step 5: Write failing query tests** for `/mail ask`, authorized evidence retrieval, cited response, empty results, transient Discord failure, and retry-safe returned message IDs.
- [ ] **Step 6: Implement commands and adapter lifecycle** without giving Discord any Gmail token or mutation capability.
- [ ] **Step 7: Run `pytest tests/test_discord_bot.py -v`** and expect all tests to pass.
- [ ] **Step 8: Commit** with `feat: add private Discord email interface`.

### Task 8: Supervisor, Catch-up, Recovery, and End-to-End Flow

**Files:**
- Create: `src/mail_agent/supervisor.py`
- Test: `tests/test_supervisor.py`, `tests/integration/test_agent_flow.py`

**Interfaces:**
- Consumes: Tasks 2–7 adapters
- Produces: `Supervisor.run()`, `request_stop()`, `poll_once()`, `drain_alerts_once()`

- [ ] **Step 1: Write failing startup tests** for first-run 30-day silent backfill followed by live boundary, normal cursor catch-up, immediate startup poll, and two-minute default scheduling.
- [ ] **Step 2: Implement supervisor state machine** with one bounded processing queue and one inference job at a time; model runtime remains absent while idle.
- [ ] **Step 3: Write failing transaction/recovery tests** for shutdown before save, shutdown after save/before Discord, duplicate history IDs, Discord outage, network recovery, OAuth revocation, and attachment/model failure that must not lose the email cursor.
- [ ] **Step 4: Implement durable retries/backoff and alert leases**; advance the sync cursor only through Task 2 transactional storage.
- [ ] **Step 5: Write failing expired-history and burst tests** asserting bounded paged resync, deduplication, sequential processing, restart continuation, and no historical notification flood.
- [ ] **Step 6: Implement expired-history resync and backpressure** with configurable page/text limits.
- [ ] **Step 7: Write one integration test** using fake Gmail, fake inference executable, temporary SQLite, and fake Discord: new useful mail with PDF creates exactly one indexed record and one alert with combined findings and Gmail URL; restart creates no duplicate.
- [ ] **Step 8: Run `pytest tests/test_supervisor.py tests/integration/test_agent_flow.py -v`** and expect all tests to pass.
- [ ] **Step 9: Commit** with `feat: orchestrate reliable email agent workflow`.

### Task 9: CLI, Windows Startup, Data Deletion, and Setup Guide

**Files:**
- Create: `src/mail_agent/cli.py`
- Create: `scripts/register_startup.ps1`, `scripts/unregister_startup.ps1`
- Create: `docs/setup.md`
- Test: `tests/test_cli.py`, `tests/test_startup_scripts.py`

**Interfaces:**
- Consumes: `Settings`, `Storage`, `GmailClient`, `DiscordAgent`, `Supervisor`
- Produces: CLI commands `setup`, `run`, `health`, `delete-local-data`; scheduled task named `PersonalEmailAgent`

- [ ] **Step 1: Write failing CLI tests** for setup validation, run lifecycle, redacted health output, confirmation-required local-data deletion, and graceful Ctrl+C shutdown.
- [ ] **Step 2: Implement CLI composition root**; keep SDK construction here and dependency interfaces elsewhere.
- [ ] **Step 3: Write failing PowerShell script tests** checking explicit resolved executable/config paths, current-user logon trigger, idempotent registration, no administrator requirement, and narrowly targeted unregister behavior.
- [ ] **Step 4: Implement startup scripts** using Windows Task Scheduler; do not use broad deletion or shell-built paths.
- [ ] **Step 5: Write `docs/setup.md`** covering Python/ARM64 prerequisites, Google OAuth desktop credentials and read-only consent, private Discord bot/channel/user IDs, Tesseract, local-model benchmark/configuration, setup/run/startup commands, privacy, shutdown limitations, Gmail link behavior, and troubleshooting.
- [ ] **Step 6: Add guide verification test** asserting every referenced CLI command and config key exists in code/example configuration.
- [ ] **Step 7: Run `pytest tests/test_cli.py tests/test_startup_scripts.py -v`** and expect all tests to pass.
- [ ] **Step 8: Commit** with `feat: add Windows lifecycle and owner setup`.

### Task 10: Verification and Resource Acceptance

**Files:**
- Create: `tests/acceptance/test_resource_behavior.py`
- Create: `scripts/measure_resources.ps1`
- Modify: `docs/setup.md`

**Interfaces:**
- Consumes: complete application
- Produces: repeatable verification commands and measured device results

- [ ] **Step 1: Write acceptance test** that starts the supervisor with fakes, verifies no model child exists while idle, triggers one job, observes the fake model child, drains work, and verifies it exits.
- [ ] **Step 2: Implement the minimal test instrumentation** needed to expose worker PID/state without coupling production behavior to Task Manager.
- [ ] **Step 3: Create resource measurement script** reporting idle working set, peak working set during one representative email+attachment, cold inference latency, and completion latency; it must not print email content or secrets.
- [ ] **Step 4: Run `pytest -v`** and expect the full suite to pass.
- [ ] **Step 5: Run `python -m build`** and expect wheel and source distribution creation without warnings that affect installation.
- [ ] **Step 6: Run the setup smoke test on the target laptop** with a dedicated test Gmail message and private Discord channel; verify one alert, a working Gmail button, authorized question answering, catch-up after a controlled stop, and no duplicate.
- [ ] **Step 7: Run `scripts/measure_resources.ps1`** and record actual measurements plus selected local runtime/model in `docs/setup.md`; if memory is excessive, reduce model/context/concurrency before acceptance.
- [ ] **Step 8: Inspect logs and local state** to confirm tokens, OTPs, authentication URLs, and ordinary message content are absent from logs and no attachment binaries remain.
- [ ] **Step 9: Commit** with `test: verify email agent acceptance and resources`.

## Implementation Notes

- Use only synthetic email fixtures in the repository. Never commit real mail, Gmail credentials, Discord tokens, OAuth refresh tokens, local databases, extracted attachments, or model files.
- Do not treat model output as trusted. Validate it, preserve deterministic safety signals, and render uncertainty.
- The exact local runtime/model remains intentionally benchmark-driven. The stable subprocess JSON contract allows trying ARM64-compatible runtimes without rewriting Gmail, storage, or Discord code.
- Live OAuth and Discord setup are owner actions documented in `docs/setup.md`; automated tests use fakes and do not require external accounts.

