from pathlib import Path

import pytest

from mail_agent.config import Settings


def valid_environment(tmp_path: Path) -> dict[str, str]:
    return {
        "MAIL_AGENT_GMAIL_CLIENT_SECRET_PATH": str(tmp_path / "client.json"),
        "MAIL_AGENT_DISCORD_GUILD_ID": "123",
        "MAIL_AGENT_DISCORD_CHANNEL_ID": "456",
        "MAIL_AGENT_DISCORD_USER_ID": "789",
        "MAIL_AGENT_DISCORD_TOKEN_KEY": "discord-token",
        "MAIL_AGENT_DATA_DIR": str(tmp_path / "data"),
        "MAIL_AGENT_MODEL_COMMAND": "llama-cli --model model.gguf",
    }


def test_settings_use_safe_resource_defaults(tmp_path: Path) -> None:
    settings = Settings.model_validate(valid_environment(tmp_path))

    assert settings.poll_interval_seconds == 120
    assert settings.attachment_limit_bytes == 20 * 1024 * 1024
    assert settings.initial_backfill_days == 30
    assert settings.database_path == tmp_path / "data" / "mail-agent.sqlite3"
    assert settings.log_path == tmp_path / "data" / "logs" / "mail-agent.log"
    assert settings.pid_path == tmp_path / "data" / "mail_agent.pid"


@pytest.mark.parametrize(
    "field,value",
    [
        ("MAIL_AGENT_DISCORD_GUILD_ID", "0"),
        ("MAIL_AGENT_DISCORD_CHANNEL_ID", "not-an-id"),
        ("MAIL_AGENT_DISCORD_USER_ID", "-1"),
        ("MAIL_AGENT_GMAIL_CLIENT_SECRET_PATH", ""),
    ],
)
def test_settings_reject_missing_or_invalid_identity(
    tmp_path: Path, field: str, value: str
) -> None:
    data = valid_environment(tmp_path)
    data[field] = value

    with pytest.raises(ValueError):
        Settings.model_validate(data)

