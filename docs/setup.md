# Personal Email Agent Setup

This agent runs on your Windows laptop, reads Gmail with a read-only OAuth scope, analyzes mail locally, and posts useful alerts to one private Discord channel. It cannot send, delete, archive, label, or otherwise modify Gmail.

## 1. Install the project

The target laptop is Windows on ARM with 16 GB RAM. Python 3.12 under Windows ARM64 or Windows x64 emulation is supported. Install `uv`, then run from this repository:

```powershell
uv python install 3.12
uv sync --extra test
```

Keep the generated `.venv` inside this project. Do not copy OAuth files, bot credentials, local databases, or model files into Git.

## 2. Create Google read-only credentials

1. Open Google Cloud Console and create a project for this personal agent.
2. Enable the Gmail API.
3. Configure the OAuth consent screen for an external test application and add your own Gmail address as a test user.
4. Create an OAuth client with application type **Desktop app**.
5. Download the client JSON to a private local path.

The setup flow requests only `https://www.googleapis.com/auth/gmail.readonly`. Review the consent screen before accepting. If Google displays any write permission, stop and check the configuration.

## 3. Create the private Discord bot

1. In the Discord Developer Portal, create an application and bot.
2. Reset/copy the bot token once; the setup command stores it in Windows Credential Manager.
3. Invite the bot only to a private server you control.
4. Grant only View Channel, Send Messages, Embed Links, and Use Application Commands in one private channel.
5. Enable Discord Developer Mode and copy your guild/server ID, private channel ID, and your own user ID.

The agent rejects commands unless all three IDs match. Do not put the bot in a public channel: relevant email content is intentionally included in notifications.

## 4. Install OCR and a local model

Install Tesseract OCR and make `tesseract.exe` available on `PATH`. OCR is used only for text visible in PNG/JPEG attachments; the agent does not claim general visual understanding.

Choose a small quantized instruction model that fits the 16 GB laptop, normally in the 2B–4B range. Benchmark an ARM64-compatible llama.cpp-style runtime on this laptop. The configured model command must be a local worker that:

- reads one JSON request from standard input containing `task` and `content`;
- returns one JSON object containing `model` and `data`;
- exits after the response so model memory is released.

Do not point the setting at a persistent model server. The final resource check records the selected runtime/model and verifies that it exits after each job.

## 5. Create `agent.env`

Copy `.env.example` to a private file named `agent.env` and fill in every value:

```dotenv
MAIL_AGENT_GMAIL_CLIENT_SECRET_PATH=C:\private\gmail-client-secret.json
MAIL_AGENT_DISCORD_GUILD_ID=123456789012345678
MAIL_AGENT_DISCORD_CHANNEL_ID=123456789012345678
MAIL_AGENT_DISCORD_USER_ID=123456789012345678
MAIL_AGENT_DISCORD_TOKEN_KEY=discord-token
MAIL_AGENT_DATA_DIR=C:\Users\you\AppData\Local\PersonalEmailAgent
MAIL_AGENT_MODEL_COMMAND=C:\private\model-worker.exe --model C:\private\small-model.gguf
```

`MAIL_AGENT_DISCORD_TOKEN_KEY` is a Credential Manager key name, not the bot token itself. Quote executable/model paths inside the value when they contain spaces.

## 6. Authorize and run

Run setup interactively. It prompts for the Discord token without echoing it and opens Google's desktop OAuth flow:

```powershell
mail-agent --config agent.env setup
```

Check configuration without printing credentials or email content:

```powershell
mail-agent --config agent.env health
```

Start the agent in the foreground for the first test:

```powershell
mail-agent --config agent.env run
```

Send a safe test email to the connected Gmail account. A useful message should appear in Discord with an **Open original in Gmail** button. The button opens Gmail's original thread and still requires your normal Google sign-in.

The first run indexes the previous 30 days without sending old alerts. Later restarts notify useful mail received while the laptop was off. The agent cannot monitor Gmail while Windows is shut down or asleep.

## 7. Start automatically with Windows

Run the registration script as your normal Windows user; administrator rights are not required:

```powershell
.\scripts\register_startup.ps1 -Executable .\.venv\Scripts\python.exe -ConfigPath .\agent.env
```

It creates or replaces only the current user's `PersonalEmailAgent` Task Scheduler entry and starts it at logon. Remove only that task with:

```powershell
.\scripts\unregister_startup.ps1
```

## Privacy and deletion

Email metadata, relevant text, summaries, deadlines, and attachment findings remain in the local SQLite index until manually deleted. Attachment binaries are temporary and are not retained. Discord receives relevant content, but authentication links, one-time codes, and financial identifiers are masked.

Delete only the local index and synchronization state with:

```powershell
mail-agent --config agent.env delete-local-data
```

Type `DELETE` when prompted. This does not modify Gmail, revoke OAuth access, delete Windows credentials, or remove the scheduled task.

## Resource acceptance

After selecting the local model worker, measure it with a representative JSON request while no sensitive email text is present:

```powershell
.\scripts\measure_resources.ps1 -Executable C:\private\model-worker.exe -Arguments "--model C:\private\small-model.gguf"
```

The script suppresses worker output and reports only idle/peak working-set memory, approximate cold-inference time, total completion time, and exit code. Record the selected runtime, model, quantization, and measurements here after the live setup. Acceptance requires the worker process to exit after each job and peak memory to remain comfortable on the 16 GB laptop.

Current live measurement: **not yet recorded—requires the owner's selected local model and interactive setup.**

## Troubleshooting

- **No Discord alert:** confirm the laptop is awake, the private channel IDs are correct, and `mail-agent --config agent.env health` succeeds.
- **Google asks to reauthorize:** run `mail-agent --config agent.env setup` again. Never paste a Gmail password into this project.
- **OCR failure:** confirm `tesseract --version` works in a normal terminal. The email still processes and reports the failed attachment.
- **Model timeout/out of memory:** choose a smaller quantized model or reduce its context. Do not keep a model server running permanently.
- **Missed mail after restart:** keep the local database; it holds the Gmail history cursor and pending Discord work. If Gmail expires the cursor, the agent performs a bounded 30-day resynchronization and deduplicates known messages.
- **Suspicious message:** use the Gmail button only if you intend to inspect the original. The agent never opens message links and cannot guarantee a message is safe.

