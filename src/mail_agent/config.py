from pathlib import Path
from typing import Any, Literal

from pydantic import Field, PositiveInt, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MAIL_AGENT_",
        populate_by_name=True,
        extra="ignore",
    )

    gmail_client_secret_path: Path = Field(
        validation_alias="MAIL_AGENT_GMAIL_CLIENT_SECRET_PATH"
    )
    discord_guild_id: PositiveInt = Field(
        validation_alias="MAIL_AGENT_DISCORD_GUILD_ID"
    )
    discord_channel_id: PositiveInt = Field(
        validation_alias="MAIL_AGENT_DISCORD_CHANNEL_ID"
    )
    discord_user_id: PositiveInt = Field(
        validation_alias="MAIL_AGENT_DISCORD_USER_ID"
    )
    discord_token_key: str = Field(validation_alias="MAIL_AGENT_DISCORD_TOKEN_KEY")
    data_dir: Path = Field(validation_alias="MAIL_AGENT_DATA_DIR")
    model_command: str = Field(validation_alias="MAIL_AGENT_MODEL_COMMAND")
    poll_interval_seconds: PositiveInt = 120
    attachment_limit_bytes: PositiveInt = 20 * 1024 * 1024
    initial_backfill_days: PositiveInt = 30
    analysis_mode: Literal["local", "hybrid", "cloud"] = Field(
        default="local", validation_alias="MAIL_AGENT_ANALYSIS_MODE"
    )
    delivery_mode: Literal["all_inbox", "important"] = Field(
        default="important", validation_alias="MAIL_AGENT_DELIVERY_MODE"
    )
    openrouter_api_key_name: str = Field(
        default="openrouter-api-key", validation_alias="MAIL_AGENT_OPENROUTER_API_KEY_NAME"
    )
    openrouter_model: str = Field(
        default="openai/gpt-4o-mini", validation_alias="MAIL_AGENT_OPENROUTER_MODEL"
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", validation_alias="MAIL_AGENT_OPENROUTER_BASE_URL"
    )
    notify_categories: tuple[str, ...] = Field(
        default=(
            "security",
            "suspicious",
            "interview",
            "deadline",
            "internship",
            "personal",
            "account",
            "login",
        ),
        validation_alias="MAIL_AGENT_NOTIFY_CATEGORIES",
    )

    @field_validator("notify_categories", mode="before")
    @classmethod
    def parse_notify_categories(cls, value: Any) -> Any:
        if isinstance(value, str):
            return tuple(item.strip().lower() for item in value.split(",") if item.strip())
        return value

    @field_validator(
        "gmail_client_secret_path", "discord_token_key", "model_command", mode="before"
    )
    @classmethod
    def reject_blank(cls, value: Any) -> Any:
        if not str(value).strip():
            raise ValueError("value must not be blank")
        return value

    @computed_field
    @property
    def database_path(self) -> Path:
        return self.data_dir / "mail-agent.sqlite3"

    @computed_field
    @property
    def log_path(self) -> Path:
        return self.data_dir / "logs" / "mail-agent.log"

    @computed_field
    @property
    def pid_path(self) -> Path:
        return self.data_dir / "mail_agent.pid"

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Settings":
        return cls(_env_file=env_file)

