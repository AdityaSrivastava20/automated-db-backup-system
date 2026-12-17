"""Application settings loaded from environment variables and .env files."""

from __future__ import annotations

import glob
import os
import shutil
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


def detect_pg_bin_dir() -> str:
    """Locate the directory containing pg_dump/pg_restore if available."""
    pg_dump_path = shutil.which("pg_dump")
    if pg_dump_path:
        return str(Path(pg_dump_path).parent)

    if os.name == "nt":
        candidates = sorted(
            glob.glob(r"C:\Program Files\PostgreSQL\*\bin"),
            reverse=True,
        )
        for candidate in candidates:
            if (Path(candidate) / "pg_dump.exe").exists():
                return candidate
    else:
        for candidate in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
            if (Path(candidate) / "pg_dump").exists():
                return candidate
    return ""


class Settings(BaseSettings):
    """Centralized configuration for backup, cloud storage, recovery, and API."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_name: str = "Automated Database Backup & Disaster Recovery System"
    environment: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8001
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174"
    admin_auth_token: str = "dr-operator-token"

    # Metadata database
    metadata_database_url: str = f"sqlite:///{(BASE_DIR / 'logs' / 'backup_metadata.db').as_posix()}"

    # Primary PostgreSQL Target
    pg_host: str = "localhost"
    pg_port: int = 5432
    pg_user: str = "postgres"
    pg_password: str = "postgres"
    pg_database: str = "company_db"
    restore_test_db: str = "company_db_restore_test"
    pg_bin_dir: str = Field(default_factory=detect_pg_bin_dir)

    @field_validator("pg_bin_dir", mode="before")
    @classmethod
    def _fallback_pg_bin_dir(cls, value: str | None) -> str:
        if value and str(value).strip():
            return str(value).strip()
        return detect_pg_bin_dir()

    # Paths & Backup options
    backup_dir: str = str(BASE_DIR / "backups")
    log_dir: str = str(BASE_DIR / "logs")
    backup_compress_level: int = 6
    backup_encryption_enabled: bool = False
    backup_encryption_key: str = ""

    # Cloud Storage
    cloud_storage_mode: str = "local_mock"  # "local_mock" or "s3"
    aws_region: str = "us-east-1"
    s3_bucket_name: str = "company-db-backups"
    s3_prefix: str = "postgresql/company_db"
    aws_kms_key_id: str = ""
    s3_max_retries: int = 3
    simulate_s3_failure: bool = False

    # Retention Policy
    retention_hourly: int = 24
    retention_daily: int = 7
    retention_weekly: int = 4
    retention_monthly: int = 12
    min_required_backups: int = 1

    # Scheduler
    scheduler_enabled: bool = True
    hourly_enabled: bool = False
    daily_enabled: bool = True
    weekly_enabled: bool = True
    monthly_enabled: bool = True
    daily_hour: int = 2
    daily_minute: int = 0

    # RPO / RTO Targets
    target_rpo_minutes: int = 60
    target_rto_minutes: int = 120

    # PITR
    wal_archive_dir: str = str(BASE_DIR / "backups" / "wal_archive")
    base_backup_dir: str = str(BASE_DIR / "backups" / "base_backups")

    # Alerting
    alert_webhook_url: str = ""

    @property
    def backup_root(self) -> Path:
        path = Path(self.backup_dir)
        return path if path.is_absolute() else (BASE_DIR / path).resolve()

    @property
    def log_root(self) -> Path:
        path = Path(self.log_dir)
        return path if path.is_absolute() else (BASE_DIR / path).resolve()

    @property
    def local_s3_mock_root(self) -> Path:
        return self.backup_root / "_s3_mirror"

    @property
    def wal_archive_root(self) -> Path:
        path = Path(self.wal_archive_dir)
        return path if path.is_absolute() else (BASE_DIR / path).resolve()

    @property
    def base_backup_root(self) -> Path:
        path = Path(self.base_backup_dir)
        return path if path.is_absolute() else (BASE_DIR / path).resolve()

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def pg_executable(self, binary_name: str) -> str:
        """Return full path to a PostgreSQL client executable (e.g., pg_dump)."""
        exe_name = f"{binary_name}.exe" if os.name == "nt" else binary_name
        if self.pg_bin_dir:
            candidate = Path(self.pg_bin_dir) / exe_name
            if candidate.exists():
                return str(candidate)
        found = shutil.which(binary_name)
        return found or exe_name

    def ensure_directories(self) -> None:
        """Create required backup, WAL, S3 mirror, and log directories."""
        for sub in ("hourly", "daily", "weekly", "monthly", "manual", "_s3_mirror", "wal_archive", "base_backups"):
            (self.backup_root / sub).mkdir(parents=True, exist_ok=True)
        self.log_root.mkdir(parents=True, exist_ok=True)


def redact_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Scrub database passwords or encryption keys from log/error strings."""
    if not text:
        return text
    settings = get_settings()
    candidates = [
        settings.pg_password,
        settings.backup_encryption_key,
        settings.admin_auth_token,
        os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
        os.environ.get("AWS_SESSION_TOKEN", ""),
    ]
    if extra_secrets:
        candidates.extend(extra_secrets)

    sanitized = text
    for secret in candidates:
        if secret and len(secret) >= 3:
            sanitized = sanitized.replace(secret, "***REDACTED***")
    return sanitized


_settings_instance: Settings | None = None


def get_settings() -> Settings:
    """Return cached Settings instance."""
    global _settings_instance
    if _settings_instance is None:
        _settings_instance = Settings()
        _settings_instance.ensure_directories()
    return _settings_instance


def reset_settings_cache() -> None:
    """Reset cached settings (primarily for tests)."""
    global _settings_instance
    _settings_instance = None
