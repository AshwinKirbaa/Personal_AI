# Personal Email Agent Design

## Intent

Build the first useful part of a broader personal AI assistant while teaching the owner how AI agents work. This first version is a local, read-only Gmail agent for Windows. It identifies useful email, analyzes the message and safe attachments, sends immediate Discord notifications, and answers later questions about mail.

The product should feel like an agent rather than a manual summarizer: it starts with Windows, catches up after downtime, notices new mail automatically, performs bounded work, and returns to an idle low-memory state.

## Goals

- Connect to one Gmail account through Google's official OAuth flow with Gmail read-only scope.
- Detect every new useful email and notify a private Discord channel promptly.
- Classify messages such as internships, interviews, deadlines, account creation, login/security activity, personal/action-required mail, promotions, spam, and suspicious mail.
- Extract the sender, subject, relevant content, deadlines, requested actions, and safety concerns.
- Analyze the email body and supported attachments together.
- Add an **Open original in Gmail** link button to every Discord email notification.
- Let one authorized Discord user ask natural-language questions about previously seen email.
- Start automatically at Windows sign-in and process mail received while the laptop was off.
- Keep the idle process small and load the local AI model only for bounded work.
- Use only free services and locally run, open-source software.
- Provide a codebase that is understandable enough for the owner to learn from and extend.

## Non-goals for Version One

- Sending, replying to, forwarding, deleting, archiving, labeling, starring, or otherwise modifying email.
- Clicking links found inside messages or attachments.
- Running continuously while the laptop is shut down, asleep, or disconnected.
- Remote cloud hosting or paid AI APIs.
- General laptop control or unrelated automations. Those may be later modules built on the same permission model.
- Perfect spam, phishing, or deadline detection. The agent advises; Gmail and the user remain authoritative.

## Anti-goals

- Never request or store the Gmail password.
- Never give the Discord bot broad Gmail write permissions.
- Never execute an attachment, macro, embedded script, installer, or downloaded program.
- Never keep a large language model resident in memory while idle.
- Never expose mail to public Discord channels or respond to unauthorized users.
- Never claim that a message is safe merely because no warning was detected.

## Constraints

- Target device: Windows on ARM laptop with Snapdragon X Plus, Qualcomm Adreno GPU, Qualcomm Hexagon NPU, and 16 GB RAM.
- No NVIDIA GPU is available.
- The solution must have no required subscription, hosting charge, or per-token API cost.
- Gmail and Discord require internet access. Local email analysis should not send content to an AI provider.
- Discord notifications may include relevant message and attachment content. Authentication links, passwords, one-time codes, financial identifiers, and comparable secrets should still be masked.
- Supported attachments in version one: PDF, plain text, common raster images, and standard Office documents.
- Image analysis in version one is OCR-only: extract and analyze visible text from screenshots, scans, and photographed documents. General interpretation of diagrams, scenes, and other non-text visual content is deferred.
- Maximum analyzed attachment size: 20 MB per file.
- Archives, executables, scripts, macro-enabled files, and unsupported types are listed but not opened or analyzed.
- Temporary attachment files are deleted after extraction. Durable data follows the storage policy below.

## Approaches Considered

### 1. Local Windows agent — selected

A lightweight local process reads Gmail, communicates with Discord, starts local inference only when needed, and stores its index locally. This best matches the privacy, zero-cost, learning, and future laptop-control goals. Its limitation is that it works only while the laptop is awake and online.

### 2. Cloud-hosted agent

A hosted process would notify continuously even when the laptop is off. It was rejected for version one because it adds hosting cost, remote secret management, and a larger security surface.

### 3. Forwarding-based assistant

Selected messages could be forwarded to a separate inbox for processing. This would be simpler but would not automatically monitor the mailbox or form a good base for a broader personal agent.

### Analysis alternatives

- A paid cloud model would likely provide stronger summaries but violates the zero-cost requirement and sends mail content to a provider.
- A permanently loaded local model would respond faster but violates the low-memory idle requirement.
- The selected hybrid pipeline uses deterministic parsing and safety rules first, then invokes a small quantized local model only when classification, summarization, attachment understanding, or a user question requires it.

## User Experience

### Automatic email alert

For every email judged useful, the bot posts immediately to one configured private Discord channel. A notification contains:

- importance/category and any safety warning;
- sender and subject;
- relevant email content;
- attachment names and combined attachment findings;
- detected deadline and required action, when present;
- an **Open original in Gmail** link button.

Obvious marketing can remain silent. Likely spam or phishing is reported when it has safety relevance, with the reason for suspicion. The agent does not open links to investigate them.

### Asking about mail

Only the configured Discord user and allowed private channel can query the bot. Example questions include:

- "Did I receive any internship email this week?"
- "What is the application deadline in the Microsoft message?"
- "Which login alerts arrived while my laptop was off?"

The agent searches its local structured index first, retrieves the smallest relevant context, invokes the local model if needed, answers with source message references, and includes Gmail links where applicable. If evidence is missing or ambiguous, it says so rather than inventing an answer.

### Startup and catch-up

Windows Task Scheduler starts the agent when the user signs in. The agent records Gmail's durable synchronization cursor and processed message IDs transactionally. At startup and after connectivity returns, it requests all changes since the last committed cursor, processes unhandled messages in chronological order, and advances the cursor only after durable processing. Duplicate delivery must be harmless.

The agent cannot observe mail while the laptop is off. It reports missed mail after the next successful startup catch-up.

### First-run history import

On first setup, the agent imports and analyzes the previous 30 days of Gmail history to make initial questions useful. This backfill populates the local search index but does not send Discord alerts for historical messages, preventing an onboarding notification flood. Only messages arriving after the initial live synchronization boundary generate normal alerts.

## System Design

### Lightweight supervisor

A small long-running process owns scheduling, Gmail synchronization, the Discord gateway connection, authorization checks, work queues, and health logging. It must not import or initialize the local model runtime on startup.

It checks Gmail approximately every two minutes, immediately on startup, and after network reconnection. The polling interval is configurable. Work is serialized or tightly bounded to prevent a burst of mail from exhausting memory.

### Gmail adapter

- Uses OAuth authorization-code flow appropriate for an installed desktop application.
- Requests the minimum Gmail read-only scope.
- Stores refresh credentials using the Windows credential-protection mechanism rather than plain text.
- Uses Gmail history/synchronization identifiers plus an idempotent processed-message ledger.
- Builds the canonical Gmail web URL for the original thread/message without visiting it.

### Extraction and safety pipeline

1. Parse headers and MIME structure without executing active content.
2. Normalize plain text and sanitized HTML into bounded text.
3. Inventory attachments and enforce type and 20 MB size allowlists before download or parsing.
4. Extract text from supported PDF, text, image, and Office attachments using non-executing parsers. For images, perform local OCR only; do not claim to interpret non-text visual meaning.
5. Apply deterministic signals for category, urgency, dates, action language, authentication codes, suspicious sender/link patterns, and sensitive data masking.
6. Invoke the local model with bounded relevant content for uncertain classification, combined summarization, and question answering.
7. Validate the model's structured result before saving or notifying.

Extraction failures are isolated to the affected part. The notification should say that an attachment could not be analyzed instead of failing the entire email.

### Local inference worker

The inference runtime is a child process created only when queued work requires it. The supervisor sends one bounded job at a time. After the queue drains, the worker exits and releases its model memory. A short configurable idle grace period may combine a burst of nearby jobs without keeping the model resident indefinitely.

The builder should benchmark ARM64-compatible local runtimes and small quantized instruction models on the target laptop, then select the smallest combination that meets acceptable classification and summary quality. Hardware acceleration is an optimization, not a correctness dependency; CPU fallback must work. Model/runtime selection remains an implementation decision because compatibility and performance must be measured on this device.

### Local storage

Use a local SQLite database with migrations and full-text search. Store only what is needed for reliable synchronization and later questions:

- Gmail message/thread IDs and synchronization cursor;
- sender, recipients needed for context, subject, timestamps, and attachment metadata;
- category, importance, safety signals, extracted deadlines/actions, summaries, and relevant normalized text;
- Discord notification status and message ID for idempotency;
- processing errors and model/extractor versions.

Do not durably store attachment binaries. Full raw MIME content is not required. Protect the database as user-private local application data. Logs must redact tokens, codes, credentials, and message content by default.

Retain extracted email content, metadata, summaries, and structured findings indefinitely by default so the agent can answer questions about old mail. Provide a manual local-data deletion control that can remove the index without modifying Gmail. Automatic age-based deletion is not required in version one.

### Discord adapter

- Connect one bot to one allowlisted private server/channel.
- Accept commands only from the configured Discord user ID.
- Post alert embeds with a URL-style **Open original in Gmail** button.
- Split or trim content to Discord limits without silently losing deadline or action information.
- Retry transient failures with backoff and persist pending notification work so restarts do not lose alerts.
- Never place Gmail OAuth credentials or model controls in Discord messages.

## Resource Behavior

- Idle state: supervisor, Discord connection, scheduler, and SQLite only.
- Active state: bounded extraction followed by one local inference worker when necessary.
- Only a small number of messages/attachments may be processed concurrently; default to one inference job.
- Cap prompt/input sizes and extracted text. Summarize long attachments in chunks sequentially rather than loading everything at once.
- Exit the model worker when work is complete.
- Backpressure a large catch-up queue and continue safely across restarts.

The implementation should measure idle working-set memory, peak processing memory, cold-start latency, and time per representative email on the actual laptop. Exact budgets are left to the builder after measurement, but unnecessary always-resident frameworks should be avoided.

## Security and Privacy

- Gmail access is read-only by OAuth scope and also read-only in application behavior.
- Discord is treated as a remote copy of whatever is posted. The design follows the owner's choice to include relevant content, while masking high-risk secrets.
- OAuth tokens, Discord bot tokens, and local encryption material never enter source control or logs.
- All Discord commands require both user and channel authorization.
- Attachment parsing occurs without shell execution, macros, browser navigation, or external link fetching.
- The system displays uncertainty and evidence for phishing/safety assessments.
- A local kill switch stops monitoring and model invocation without revoking data manually.

## Failure Handling

- Network unavailable: remain idle and retry with bounded exponential backoff.
- OAuth expired/revoked: stop Gmail access and report that reauthorization is required without looping aggressively.
- Discord unavailable: retain pending alerts locally and retry later.
- Process or laptop shutdown mid-message: transaction boundaries prevent cursor advancement until required durable records exist; restart safely reprocesses the message.
- Model unavailable or out of memory: use deterministic classification where possible and queue/degrade gracefully; do not lose the email cursor.
- Malformed/unsafe attachment: skip it, record the reason, and continue processing the email.
- Gmail history cursor expired: perform a bounded resynchronization that deduplicates against stored message IDs.

## Learning-Oriented Structure

Keep clear boundaries between the Gmail adapter, extraction/safety pipeline, classifier/summarizer, local model worker, storage/retrieval, Discord adapter, and Windows lifecycle integration. Each boundary should have a small interface and test doubles so the owner can learn one agent concept at a time: perception, tools, memory, reasoning, action, permissions, and scheduling.

Include a setup guide explaining Google OAuth credentials, Discord bot creation, local model installation, configuration, startup registration, privacy implications, and common troubleshooting. Keep secrets in environment-specific configuration excluded from version control.

## Acceptance Criteria

- After Windows sign-in, the agent starts without manually opening a terminal.
- With no work, the local AI model is not resident in memory.
- A new useful test email produces one Discord alert with relevant content, combined safe-attachment analysis, and a working Gmail link.
- A promotional test email can be ignored according to classification policy.
- A suspicious test email is clearly marked without the agent visiting its links.
- Supported attachments up to 20 MB are processed without execution; unsupported types are listed and skipped.
- After stopping the agent, receiving email, and restarting it, each missed useful email is notified exactly once in normal operation.
- An authorized Discord question retrieves and cites relevant stored email evidence.
- An unauthorized Discord user/channel receives no email information.
- Gmail mutation attempts are impossible with the granted OAuth scope.
- Secrets and sensitive email content do not appear in ordinary logs.
- The model worker exits after the queue drains and releases its memory.

## Decisions Left to the Builder

- Programming language and specific libraries, favoring reliable Windows ARM64 support and a small understandable dependency set.
- The measured choice of local inference runtime and quantized model.
- Exact idle grace period, retry timing, batching limits, and text chunk sizes.
- Specific extraction and local OCR libraries that meet the resource budget.
- Command wording and Discord embed styling, while preserving the behavior above.
- Exact local application-data paths and database migration mechanism.

