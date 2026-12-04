import argparse
import asyncio
import getpass
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import shlex
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mail_agent.analysis import EmailAnalyzer
from mail_agent.config import Settings
from mail_agent.discord_bot import DiscordAgent, DiscordPyTransport
from mail_agent.extraction import AttachmentExtractor
from mail_agent.gmail import GmailClient
from mail_agent.inference import InferenceRunner, OpenRouterInferenceRunner
from mail_agent.secrets import KeyringSecretStore, SecretStore
from mail_agent.storage import Storage
from mail_agent.supervisor import Supervisor

logger = logging.getLogger("mail_agent")


OAUTH_SENSITIVE_PATTERNS = [
    re.compile(r"accounts\.google\.com/o/oauth2"),
    re.compile(r"state="),
    re.compile(r"code_challenge="),
    re.compile(r"client_id="),
    re.compile(r"redirect_uri="),
]


def redact_sensitive_oauth_text(text: str) -> str:
    # Redact full OAuth authorization URLs
    text = re.sub(
        r"https?://accounts\.google\.com/o/oauth2[^\s'\"]*",
        "[REDACTED_OAUTH_URL]",
        text,
    )
    # Redact query parameters or sensitive fragments containing OAuth parameters
    text = re.sub(r"(?i)(code)=[\w\-.~%/]+", r"\1=[REDACTED]", text)
    text = re.sub(r"(?i)(state)=[\w\-.~%]+", r"\1=[REDACTED]", text)
    text = re.sub(r"(?i)(code_challenge)=[\w\-.~%]+", r"\1=[REDACTED]", text)
    text = re.sub(r"(?i)(client_id)=[\w\-.~%@]+", r"\1=[REDACTED]", text)
    text = re.sub(r"(?i)(redirect_uri)=[\w\-.~%:/]+", r"\1=[REDACTED]", text)
    text = re.sub(r"(?i)(token|client_secret|password|api[_-]?key)=[\w\-.~]+", r"\1=[REDACTED]", text)
    text = re.sub(r"(?i)bearer\s+[\w\-.~]+", "Bearer [REDACTED]", text)
    return text


class OAuthRedactionFilter(logging.Filter):
    """Filter that intercepts log records and redacts any OAuth URLs or sensitive parameters."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive_oauth_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_sensitive_oauth_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_sensitive_oauth_text(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


class _RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = super().format(record)
        return redact_sensitive_oauth_text(msg)


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=10 * 1024 * 1024,  # 10 MB per file
        backupCount=5,
        encoding="utf-8",
    )
    formatter = _RedactingFormatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(OAuthRedactionFilter())
    root.addHandler(file_handler)

    # Explicitly configure third-party oauth logger to never write unredacted OAuth URLs
    oauth_logger = logging.getLogger("google_auth_oauthlib.flow")
    oauth_logger.addFilter(OAuthRedactionFilter())


class SingleInstanceLock:
    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                import msvcrt
                # Open or create file for read/write
                self._fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR)
                msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
                os.write(self._fd, str(os.getpid()).encode("ascii"))
                return True
            else:
                import fcntl
                self._fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR)
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.write(self._fd, str(os.getpid()).encode("ascii"))
                return True
        except (OSError, BlockingIOError, PermissionError):
            if self._fd is not None:
                try:
                    os.close(self._fd)
                except Exception:
                    pass
                self._fd = None
            return False

    def release(self) -> None:
        if self._fd is not None:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                os.close(self._fd)
            except Exception:
                pass
            self._fd = None
            try:
                self.lock_path.unlink(missing_ok=True)
            except Exception:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mail-agent")
    parser.add_argument("--config", type=Path, default=None)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("setup", "run", "health", "delete-local-data"):
        subparsers.add_parser(command)
    return parser


def validate_setup(settings: Settings, secrets: SecretStore) -> None:
    if not settings.gmail_client_secret_path.is_file():
        raise ValueError("Gmail client secret file does not exist")
    if not secrets.get(settings.discord_token_key):
        raise ValueError("Discord bot token is not stored")
    if not settings.model_command.strip():
        raise ValueError("Local model command is not configured")


def health_report(settings: Settings, *, database_exists: bool) -> str:
    return (
        f"guild={settings.discord_guild_id} channel={settings.discord_channel_id} "
        f"database={'ready' if database_exists else 'not-initialized'}"
    )


def confirm_and_delete(storage: Storage, prompt: Callable[[str], str] = input) -> bool:
    answer = prompt("Type DELETE to remove the local email index: ")
    if answer != "DELETE":
        return False
    storage.delete_all_local_data()
    return True


def run_supervisor(
    supervisor: Supervisor, runner: Callable[[Any], Any] = asyncio.run
) -> int:
    try:
        runner(supervisor.run())
    except KeyboardInterrupt:
        supervisor.request_stop()
        return 130
    return 0


def _build_supervisor(settings: Settings, secrets: SecretStore) -> Supervisor:
    storage = Storage.open(settings.database_path)
    storage.initialize()
    gmail = GmailClient.authorize(
        settings.gmail_client_secret_path, secrets, allow_interactive=False
    )
    model = InferenceRunner(tuple(shlex.split(settings.model_command, posix=False)))
    cloud_runner = None
    if settings.analysis_mode in {"hybrid", "cloud"}:
        or_key = secrets.get(settings.openrouter_api_key_name)
        if settings.analysis_mode == "cloud" and not or_key:
            raise ValueError(
                "OpenRouter API key is not stored in Keyring. Run setup first."
            )
        if or_key:
            cloud_runner = OpenRouterInferenceRunner(
                api_key=or_key,
                model=settings.openrouter_model,
                base_url=settings.openrouter_base_url,
            )
    analyzer = EmailAnalyzer(
        model,
        analysis_mode=settings.analysis_mode,
        cloud_runner=cloud_runner,
        notify_categories=settings.notify_categories,
    )
    token = secrets.get(settings.discord_token_key)
    if token is None:
        raise ValueError("Discord bot token is not stored")
    discord = DiscordAgent(
        guild_id=settings.discord_guild_id,
        channel_id=settings.discord_channel_id,
        user_id=settings.discord_user_id,
        storage=storage,
        analyzer=analyzer,
        transport=DiscordPyTransport(token),
    )
    return Supervisor(
        gmail=gmail,
        storage=storage,
        analyzer=analyzer,
        extractor=AttachmentExtractor(settings.attachment_limit_bytes),
        discord=discord,
        poll_interval_seconds=settings.poll_interval_seconds,
        backfill_days=settings.initial_backfill_days,
        delivery_mode=settings.delivery_mode,
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.load(args.config)
    secrets = KeyringSecretStore()
    if args.command == "setup":
        if not secrets.get(settings.discord_token_key):
            secrets.set(
                settings.discord_token_key,
                getpass.getpass("Discord bot token: "),
            )
        if settings.analysis_mode in {"hybrid", "cloud"} and not secrets.get(
            settings.openrouter_api_key_name
        ):
            secrets.set(
                settings.openrouter_api_key_name,
                getpass.getpass("OpenRouter API key: "),
            )
        validate_setup(settings, secrets)
        GmailClient.authorize(
            settings.gmail_client_secret_path, secrets, allow_interactive=True
        )
        print("Setup complete. Gmail access is read-only.")
        return 0
    if args.command == "health":
        print(health_report(settings, database_exists=settings.database_path.exists()))
        return 0
    if args.command == "delete-local-data":
        storage = Storage.open(settings.database_path)
        storage.initialize()
        deleted = confirm_and_delete(storage)
        print("Local email data deleted." if deleted else "No data deleted.")
        return 0 if deleted else 1
    configure_logging(settings.log_path)
    try:
        validate_setup(settings, secrets)
    except Exception as exc:
        logger.exception("Supervisor startup validation failed: %s", type(exc).__name__)
        raise
    logger.info("Initializing supervisor (data_dir: %s)", settings.data_dir)
    lock = SingleInstanceLock(settings.data_dir / "mail_agent.lock")
    if not lock.acquire():
        logger.warning("Another supervisor instance is already running; exiting.")
        if sys.stderr is not None:
            sys.stderr.write("Another supervisor instance is already running.\n")
        return 0

    settings.pid_path.parent.mkdir(parents=True, exist_ok=True)
    settings.pid_path.write_text(str(os.getpid()), encoding="ascii")
    try:
        logger.info("Starting supervisor (PID: %d)", os.getpid())
        return run_supervisor(_build_supervisor(settings, secrets))
    except Exception as exc:
        logger.exception("Supervisor exited with error: %s", type(exc).__name__)
        raise
    finally:
        logger.info("Supervisor shut down; releasing locks and PID file")
        try:
            settings.pid_path.unlink(missing_ok=True)
        except Exception:
            pass
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())

