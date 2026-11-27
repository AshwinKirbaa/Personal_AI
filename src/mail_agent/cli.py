import argparse
import asyncio
import getpass
import shlex
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mail_agent.analysis import EmailAnalyzer
from mail_agent.config import Settings
from mail_agent.discord_bot import DiscordAgent, DiscordPyTransport
from mail_agent.extraction import AttachmentExtractor
from mail_agent.gmail import GmailClient
from mail_agent.inference import InferenceRunner
from mail_agent.secrets import KeyringSecretStore, SecretStore
from mail_agent.storage import Storage
from mail_agent.supervisor import Supervisor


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
    gmail = GmailClient.authorize(settings.gmail_client_secret_path, secrets)
    model = InferenceRunner(tuple(shlex.split(settings.model_command, posix=False)))
    analyzer = EmailAnalyzer(model)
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
        validate_setup(settings, secrets)
        GmailClient.authorize(settings.gmail_client_secret_path, secrets)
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
    validate_setup(settings, secrets)
    return run_supervisor(_build_supervisor(settings, secrets))
