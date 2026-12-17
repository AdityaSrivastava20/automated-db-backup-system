"""SQLAlchemy ORM models for backups, verifications, recoveries, schedules, alerts, and audits."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.connection import Base


def utcnow() -> datetime:
    """Return timezone-naive UTC datetime for consistent SQLite/Postgres storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class BackupRecord(Base):
    """Tracks every database backup job, local file, cloud copy, and checksum."""

    __tablename__ = "backup_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backup_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    database_name: Mapped[str] = mapped_column(String(128), index=True)
    category: Mapped[str] = mapped_column(String(32), default="manual", index=True)  # hourly/daily/weekly/monthly/manual
    filename: Mapped[str] = mapped_column(String(255))
    local_path: Mapped[str] = mapped_column(String(512))
    backup_format: Mapped[str] = mapped_column(String(32), default="custom")
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    compressed: Mapped[bool] = mapped_column(Boolean, default=True)

    status: Mapped[str] = mapped_column(String(32), default="running", index=True)  # running/success/failed/deleted
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    checksum_sha256: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)

    # Cloud S3 state
    cloud_uploaded: Mapped[bool] = mapped_column(Boolean, default=False)
    cloud_provider: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # s3 / local_mock
    s3_bucket: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    s3_key: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    s3_etag: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    s3_version_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)

    # Verification state
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verification_status: Mapped[str] = mapped_column(String(32), default="pending")  # pending/passed/failed
    last_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Anomaly / Diagnostics
    anomaly_flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    anomaly_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(64), default="manual")

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    verifications: Mapped[list["VerificationRecord"]] = relationship(
        back_populates="backup", cascade="all, delete-orphan"
    )
    recoveries: Mapped[list["RecoveryRecord"]] = relationship(
        back_populates="backup"
    )


class VerificationRecord(Base):
    """Records checksum checks, archive structural checks, and isolated restore test outcomes."""

    __tablename__ = "verification_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    backup_record_id: Mapped[int] = mapped_column(ForeignKey("backup_records.id", ondelete="CASCADE"))
    verification_type: Mapped[str] = mapped_column(String(64))  # checksum, archive_list, cloud_sync, isolated_restore
    status: Mapped[str] = mapped_column(String(32))  # passed, failed
    expected_checksum: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    actual_checksum: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    backup: Mapped["BackupRecord"] = relationship(back_populates="verifications")


class RecoveryRecord(Base):
    """Tracks every database recovery operation and measured RTO."""

    __tablename__ = "recovery_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    recovery_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    backup_record_id: Mapped[Optional[int]] = mapped_column(ForeignKey("backup_records.id"), nullable=True)
    source_backup_id: Mapped[str] = mapped_column(String(64))
    target_database: Mapped[str] = mapped_column(String(128))
    is_isolated_test: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="running")  # running, success, failed, rejected
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0)
    tables_verified: Mapped[int] = mapped_column(Integer, default=0)
    rows_verified: Mapped[int] = mapped_column(Integer, default=0)
    verification_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    initiated_by: Mapped[str] = mapped_column(String(64), default="operator")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    backup: Mapped[Optional["BackupRecord"]] = relationship(back_populates="recoveries")


class ScheduleConfig(Base):
    """Configurable backup schedule jobs and retention counts."""

    __tablename__ = "schedule_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # hourly, daily, weekly, monthly
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    cron_or_interval: Mapped[str] = mapped_column(String(128))  # e.g., "interval:60m" or "cron:0 2 * * *"
    retention_count: Mapped[int] = mapped_column(Integer, default=7)
    upload_to_cloud: Mapped[bool] = mapped_column(Boolean, default=True)
    run_verification: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    next_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AlertEvent(Base):
    """Operational alerts for failures, overdue backups, anomalies, and recoveries."""

    __tablename__ = "alert_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)  # info, warning, critical
    category: Mapped[str] = mapped_column(String(64), index=True)  # backup, cloud, verification, recovery, anomaly, retention
    title: Mapped[str] = mapped_column(String(255))
    message: Mapped[str] = mapped_column(Text)
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AuditLog(Base):
    """Immutable audit trail for operator actions (restore, delete, schedule changes)."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(64), default="operator")
    action: Mapped[str] = mapped_column(String(64), index=True)
    resource_type: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(128))
    outcome: Mapped[str] = mapped_column(String(32))  # allowed, denied, success, failed
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
