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


def test_oauth_log_redaction_and_third_party_logger_configuration(tmp_path: Path) -> None:
    import logging
    from mail_agent.cli import configure_logging

    log_file = tmp_path / "test-mail-agent.log"
    configure_logging(log_file)

    oauth_logger = logging.getLogger("google_auth_oauthlib.flow")
    sample_url = (
        "Please visit this URL to authorize this application: "
        "https://accounts.google.com/o/oauth2/auth?response_type=code"
        "&client_id=123456789-abc.apps.googleusercontent.com"
        "&redirect_uri=http%3A%2F%2Flocalhost%3A8080%2F"
        "&scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fgmail.readonly"
        "&state=secret_state_token_xyz"
        "&code_challenge=test_code_challenge_123"
        "&code_challenge_method=S256"
    )

    oauth_logger.info(sample_url)

    # Also log directly to root logger with individual sensitive parameters
    root_logger = logging.getLogger("mail_agent")
    root_logger.info("Redirect uri is redirect_uri=http://localhost:8080/ with state=sensitive123")
    root_logger.info("Credentials client_id=sample_client_id and code_challenge=sample_challenge")

    # Flush all handlers
    for h in logging.getLogger().handlers:
        h.flush()

    content = log_file.read_text(encoding="utf-8")

    # Required: Redact any message containing the forbidden patterns
    assert "accounts.google.com/o/oauth2" not in content
    assert "state=secret_state_token_xyz" not in content
    assert "code_challenge=test_code_challenge_123" not in content
    assert "client_id=123456789-abc" not in content
    assert "redirect_uri=http%3A%2F%2Flocalhost" not in content
    assert "state=sensitive123" not in content
    assert "client_id=sample_client_id" not in content
    assert "code_challenge=sample_challenge" not in content
    assert "redirect_uri=http://localhost" not in content

    # Verify redaction placeholders are present
    assert "[REDACTED" in content


def test_oauth_callback_log_line_redacts_code_and_params(tmp_path: Path) -> None:
    import logging
    from mail_agent.cli import configure_logging

    log_file = tmp_path / "callback-mail-agent.log"
    configure_logging(log_file)

    callback_line = (
        '127.0.0.1 - - [01/Dec/2026 14:20:00] "GET '
        "/?state=kplH2xTaFARcxhjEKwwj66I23SGXMC"
        "&code=4/0AfrIepB9xYzSecretAuthCode12345"
        "&scope=https://www.googleapis.com/auth/gmail.readonly "
        'HTTP/1.1" 200 -'
    )
    logging.getLogger("google_auth_oauthlib.flow").info(callback_line)

    for h in logging.getLogger().handlers:
        h.flush()

    content = log_file.read_text(encoding="utf-8")
    assert "4/0AfrIepB9xYzSecretAuthCode12345" not in content
    assert "kplH2xTaFARcxhjEKwwj66I23SGXMC" not in content
    assert "code=[REDACTED]" in content
    assert "state=[REDACTED]" in content




