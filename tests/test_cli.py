from pathlib import Path
import re

import pytest

from mail_agent.cli import (
    SingleInstanceLock,
    build_parser,
    confirm_and_delete,
    health_report,
    run_supervisor,
    validate_setup,
)
from mail_agent.config import Settings
from mail_agent.secrets import MemorySecretStore


def settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(
        {
            "MAIL_AGENT_GMAIL_CLIENT_SECRET_PATH": str(tmp_path / "client.json"),
            "MAIL_AGENT_DISCORD_GUILD_ID": "10",
            "MAIL_AGENT_DISCORD_CHANNEL_ID": "20",
            "MAIL_AGENT_DISCORD_USER_ID": "30",
            "MAIL_AGENT_DISCORD_TOKEN_KEY": "discord-token",
            "MAIL_AGENT_DATA_DIR": str(tmp_path / "data"),
            "MAIL_AGENT_MODEL_COMMAND": "llama-cli --model model.gguf",
        }
    )


def test_setup_validation_requires_credentials_token_and_model(tmp_path: Path) -> None:
    configured = settings(tmp_path)
    secrets = MemorySecretStore()

    with pytest.raises(ValueError, match="Gmail client secret"):
        validate_setup(configured, secrets)

    configured.gmail_client_secret_path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Discord bot token"):
        validate_setup(configured, secrets)

    secrets.set("discord-token", "token")
    validate_setup(configured, secrets)


def test_health_report_redacts_secrets_and_email_content(tmp_path: Path) -> None:
    configured = settings(tmp_path)

    report = health_report(configured, database_exists=True)

    assert "guild=10" in report
    assert "database=ready" in report
    assert "token" not in report.lower()
    assert "client.json" not in report


def test_delete_local_data_requires_exact_confirmation() -> None:
    calls: list[str] = []

    class Store:
        def delete_all_local_data(self) -> None:
            calls.append("deleted")

    assert confirm_and_delete(Store(), lambda _: "no") is False
    assert calls == []
    assert confirm_and_delete(Store(), lambda _: "DELETE") is True
    assert calls == ["deleted"]


def test_run_supervisor_handles_ctrl_c_and_requests_stop() -> None:
    class Supervisor:
        stopped = False

        async def run(self): pass

        def request_stop(self):
            self.stopped = True

    supervisor = Supervisor()

    def interrupted(coro):
        coro.close()
        raise KeyboardInterrupt

    assert run_supervisor(supervisor, runner=interrupted) == 130
    assert supervisor.stopped is True


def test_cli_exposes_required_commands() -> None:
    parser = build_parser()

    for command in ("setup", "run", "health", "delete-local-data"):
        assert parser.parse_args([command]).command == command


def test_cli_accepts_explicit_environment_file(tmp_path: Path) -> None:
    config = tmp_path / "agent.env"

    parsed = build_parser().parse_args(["--config", str(config), "run"])

    assert parsed.config == config


def test_setup_guide_commands_match_cli_and_documents_configuration() -> None:
    root = Path(__file__).parents[1]
    guide = (root / "docs" / "setup.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"mail-agent(?: --config agent\.env)? (setup|run|health|delete-local-data)", guide))

    assert documented == {"setup", "run", "health", "delete-local-data"}
    parser = build_parser()
    for command in documented:
        assert parser.parse_args([command]).command == command

    keys = {
        line.split("=", 1)[0]
        for line in (root / ".env.example").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    }
    assert all(key in guide for key in keys)


def test_single_instance_lock_prevents_duplicate_runs(tmp_path: Path) -> None:
    lock_file = tmp_path / "agent.lock"
    lock1 = SingleInstanceLock(lock_file)
    lock2 = SingleInstanceLock(lock_file)

    assert lock1.acquire() is True
    assert lock2.acquire() is False

    lock1.release()
    assert lock2.acquire() is True
    lock2.release()


def test_cli_module_execution_prints_help() -> None:
    import subprocess
    import sys

    root = Path(__file__).parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "mail_agent.cli", "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "usage:" in completed.stdout or "mail_agent.cli" in completed.stdout
    assert "--help" in completed.stdout
    assert "run" in completed.stdout
    assert "setup" in completed.stdout



