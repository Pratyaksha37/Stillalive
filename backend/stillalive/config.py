from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables prefixed with STILLALIVE_."""

    model_config = SettingsConfigDict(env_prefix="STILLALIVE_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://stillalive:stillalive@localhost:5432/stillalive"
    base_url: str = "http://localhost:8000"
    dashboard_url: str = "http://localhost:3000"

    # Secrets: "local" wraps data keys with a master key from the environment,
    # "aws-kms" wraps them with an AWS KMS key that never leaves the KMS.
    secrets_backend: str = "local"
    master_key: str = ""
    kms_key_id: str = ""

    session_ttl_hours: int = 24 * 7

    # Alerts
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "alerts@stillalive.local"
    telegram_bot_token: str = ""

    # Worker
    worker_poll_seconds: float = 5.0
    worker_batch_size: int = 20
    job_max_attempts: int = 6
    planner_interval_minutes: int = 15
    heartbeat_url: str = ""

    # Database backups taken before a migration
    backup_dir: str = "./backups"

    # Smart links
    edge_shared_secret: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
