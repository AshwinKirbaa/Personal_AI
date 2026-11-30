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

This project includes a short-lived `mail_agent.llama_worker` adapter for the installed native ARM64 llama.cpp runtime and Qwen3 1.7B Q4_K_M model. It starts `llama-server` on localhost for one request, disables Qwen reasoning, requires schema-constrained JSON, and terminates the server afterward.

Use this command in `agent.env` (adjust the project path if it moves):

```dotenv
MAIL_AGENT_MODEL_COMMAND=D:\Projects\Mypersonalai\.venv\Scripts\python.exe -m mail_agent.llama_worker --server D:\Projects\Mypersonalai\runtime\llama.cpp\llama-server.exe --model D:\Projects\Mypersonalai\runtime\models\reasoning-model\Qwen3-1.7B-Q4_K_M.gguf --threads 8 --context-size 2048 --max-tokens 256
```

Do not replace this with a persistent model server. Keeping the one-request worker preserves the wake–work–sleep memory behavior.

## 5. Create `agent.env`

Copy `.env.example` to a private file named `agent.env` and fill in every value:

```dotenv
MAIL_AGENT_GMAIL_CLIENT_SECRET_PATH=C:\private\gmail-client-secret.json
MAIL_AGENT_DISCORD_GUILD_ID=123456789012345678
MAIL_AGENT_DISCORD_CHANNEL_ID=123456789012345678
MAIL_AGENT_DISCORD_USER_ID=123456789012345678
MAIL_AGENT_DISCORD_TOKEN_KEY=discord-token
MAIL_AGENT_DATA_DIR=C:\Users\you\AppData\Local\PersonalEmailAgent
MAIL_AGENT_MODEL_COMMAND=D:\Projects\Mypersonalai\.venv\Scripts\python.exe -m mail_agent.llama_worker --server D:\Projects\Mypersonalai\runtime\llama.cpp\llama-server.exe --model D:\Projects\Mypersonalai\runtime\models\reasoning-model\Qwen3-1.7B-Q4_K_M.gguf --threads 8 --context-size 2048 --max-tokens 256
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

## 7. Start automatically with Windows (Scheduled Task)

Run the registration script as your normal Windows user; administrator rights are not required:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\register_startup.ps1" `
  -Executable "D:\Projects\Mypersonalai\.venv\Scripts\python.exe" `
  -ConfigPath "D:\Projects\Mypersonalai\agent.env"
```

This creates or updates a named Task Scheduler task `PersonalEmailAgent` configured to:
- Trigger at user sign-in (`AtLogOn`).
- Run without a visible console window.
- Execute directly via `python.exe` without `uv run`.
- Use `StartWhenAvailable` and `MultipleInstances = IgnoreNew`.
- Automatically restart after failure (3 attempts, 1 minute interval).
- Run continuously without execution time cutoff (`ExecutionTimeLimit = PT0S`).

### Management Commands

- **Start task immediately:**
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\start_agent.ps1"
  ```
- **Check agent & task status:**
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\agent_status.ps1"
  ```
- **Inspect task using PowerShell cmdlets:**
  ```powershell
  Get-ScheduledTask -TaskName PersonalEmailAgent | Format-List *
  Get-ScheduledTaskInfo -TaskName PersonalEmailAgent | Format-List *
  ```
- **View recent logs:**
  ```powershell
  Get-Content -Tail 50 -Wait "D:\Projects\Mypersonalai\data\PersonalEmailAgent\logs\mail-agent.log"
  ```
- **Stop supervisor and any child model process:**
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\stop_agent.ps1"
  ```
- **Disable automatic startup:**
  ```powershell
  Disable-ScheduledTask -TaskName PersonalEmailAgent
  ```
- **Enable automatic startup:**
  ```powershell
  Enable-ScheduledTask -TaskName PersonalEmailAgent
  ```
- **Completely unregister the task:**
  ```powershell
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\unregister_startup.ps1"
  ```

### Configuring CPU Threads for Inference
The default model command in `agent.env` configures `--threads 4`. If lower CPU usage during inference is desired, you can edit `agent.env` and change `--threads 4` to `--threads 2`:
```dotenv
MAIL_AGENT_MODEL_COMMAND=D:\Projects\Mypersonalai\.venv\Scripts\python.exe -m mail_agent.llama_worker --server D:\Projects\Mypersonalai\runtime\llama.cpp\llama-server.exe --model D:\Projects\Mypersonalai\runtime\models\reasoning-model\Qwen3-1.7B-Q4_K_M.gguf --threads 2 --context-size 4096 --max-tokens 512
```
To revert back to 4 threads, change `--threads 2` back to `--threads 4`.

## Privacy and deletion

Email metadata, relevant text, summaries, deadlines, and attachment findings remain in the local SQLite index until manually deleted. Attachment binaries are temporary and are not retained. Discord receives relevant content, but authentication links, one-time codes, and financial identifiers are masked.

Delete only the local index and synchronization state with:

```powershell
mail-agent --config agent.env delete-local-data
```

Type `DELETE` when prompted. This does not modify Gmail, revoke OAuth access, delete Windows credentials, or remove the scheduled task.

## Resource acceptance

Measure the local worker with a synthetic JSON request while no sensitive email text is present. Use `-InputPath` for the request and include the short-lived `llama-server` child in memory accounting:

```powershell
.\scripts\measure_resources.ps1 -Executable .\.venv\Scripts\python.exe -Arguments "-m mail_agent.llama_worker --server .\runtime\llama.cpp\llama-server.exe --model .\runtime\models\reasoning-model\Qwen3-1.7B-Q4_K_M.gguf --threads 8 --context-size 2048 --max-tokens 256 --child-pid-file `"{CHILD_PID_FILE}`"" -InputPath .\synthetic-request.json
```

The script suppresses worker output and reports only idle/peak working-set memory, approximate cold-inference time, total completion time, and exit code. Record the selected runtime, model, quantization, and measurements here after the live setup. Acceptance requires the worker process to exit after each job and peak memory to remain comfortable on the 16 GB laptop.

Measured on 27 November 2026 with native ARM64 llama.cpp build `b12810-ca123ba76`, Qwen3 1.7B Q4_K_M, 8 threads, 2048-token context, and a synthetic Gmail classification request:

- Idle worker working set: **28.04 MB**
- Peak worker + llama-server working set: **2448.12 MB**
- Time to peak/cold inference: **4.232 seconds**
- Full load, classification, and unload: **7.073 seconds**
- Exit code: **0**
- Child llama-server process measured explicitly: **yes**
- Interactive model benchmark observed by the owner: approximately **143.2 prompt tokens/second** and **32.6 generation tokens/second**

## Troubleshooting

- **No Discord alert:** confirm the laptop is awake, the private channel IDs are correct, and `mail-agent --config agent.env health` succeeds.
- **Google asks to reauthorize:** run `mail-agent --config agent.env setup` again. Never paste a Gmail password into this project.
- **OCR failure:** confirm `tesseract --version` works in a normal terminal. The email still processes and reports the failed attachment.
- **Model timeout/out of memory:** choose a smaller quantized model or reduce its context. Do not keep a model server running permanently.
- **Missed mail after restart:** keep the local database; it holds the Gmail history cursor and pending Discord work. If Gmail expires the cursor, the agent performs a bounded 30-day resynchronization and deduplicates known messages.
- **Suspicious message:** use the Gmail button only if you intend to inspect the original. The agent never opens message links and cannot guarantee a message is safe.

