"""Automated PostgreSQL backup engine using pg_dump custom format (.dump)."""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from backend.anomaly import evaluate_backup_anomaly
from backend.cloud_storage import CloudStorageClient
from backend.notification import get_logger, record_alert, record_audit
from backend.verification import compute_sha256, verify_backup_integrity
from config.settings import get_settings, redact_secrets
from database.models import BackupRecord, utcnow

logger = get_logger("backup_system.engine")

VALID_CATEGORIES = {"hourly", "daily", "weekly", "monthly", "manual"}


def generate_backup_filename(database_name: str, category: str, encrypted: bool) -> str:
    """Create a deterministic, timestamped backup filename."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:-3]
    ext = ".dump.enc" if encrypted else ".dump"
    return f"{database_name}_{category}_{stamp}{ext}"


def run_backup(
    db: Session,
    category: str = "manual",
    database_name: Optional[str] = None,
    upload_to_cloud: bool = True,
    encrypt: Optional[bool] = None,
    verify_after: bool = True,
    triggered_by: str = "manual",
    simulate_cloud_failure: Optional[bool] = None,
    pg_dump_cmd_override: Optional[list[str]] = None,
) -> BackupRecord:
    """Execute a full PostgreSQL custom-format backup, encrypt/hash, upload to S3, and verify."""
    settings = get_settings()
    settings.ensure_directories()

    cat = category.lower() if category.lower() in VALID_CATEGORIES else "manual"
    target_db = database_name or settings.pg_database
    use_encryption = settings.backup_encryption_enabled if encrypt is None else encrypt

    backup_id = f"bkp_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"
    filename = generate_backup_filename(target_db, cat, use_encryption)
    dest_dir = settings.backup_root / cat
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / filename
    raw_dump_path = dest_dir / (filename[:-4] if use_encryption else filename)

    record = BackupRecord(
        backup_id=backup_id,
        database_name=target_db,
        category=cat,
        filename=filename,
        local_path=str(final_path),
        backup_format="custom",
        encrypted=use_encryption,
        compressed=True,
        status="running",
        triggered_by=triggered_by,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    logger.info(
        "Starting backup %s for database=%s category=%s encrypted=%s triggered_by=%s",
        backup_id,
        target_db,
        cat,
        use_encryption,
        triggered_by,
    )

    started = time.perf_counter()
    try:
        if use_encryption and not settings.backup_encryption_key:
            raise ValueError(
                "Backup encryption is enabled, but BACKUP_ENCRYPTION_KEY is not configured."
            )

        pg_dump_bin = settings.pg_executable("pg_dump")
        cmd = pg_dump_cmd_override or [
            pg_dump_bin,
            "-h",
            settings.pg_host,
            "-p",
            str(settings.pg_port),
            "-U",
            settings.pg_user,
            "-F",
            "c",
            "-Z",
            str(max(0, min(9, settings.backup_compress_level))),
            "-f",
            str(raw_dump_path),
            target_db,
        ]

        env = os.environ.copy()
        env["PGPASSWORD"] = settings.pg_password

        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if proc.returncode != 0:
            err_detail = redact_secrets(proc.stderr.strip() or proc.stdout.strip() or "pg_dump failed")
            raise RuntimeError(f"pg_dump exited with code {proc.returncode}: {err_detail}")

        if not raw_dump_path.exists() or raw_dump_path.stat().st_size == 0:
            raise RuntimeError("pg_dump completed without producing a non-empty backup file.")

        if use_encryption:
            fernet = Fernet(settings.backup_encryption_key.encode("utf-8"))
            encrypted_bytes = fernet.encrypt(raw_dump_path.read_bytes())
            final_path.write_bytes(encrypted_bytes)
            raw_dump_path.unlink(missing_ok=True)

        file_size = final_path.stat().st_size
        checksum = compute_sha256(final_path)
        duration = round(time.perf_counter() - started, 4)

        record.status = "success"
        record.file_size_bytes = file_size
        record.checksum_sha256 = checksum
        record.duration_seconds = duration
        record.completed_at = utcnow()
        db.add(record)
        db.commit()
        db.refresh(record)

        logger.info(
            "Backup %s created successfully (%d bytes, %.2fs, sha256=%s)",
            backup_id,
            file_size,
            duration,
            checksum[:12],
        )

        # Off-site cloud upload with retries
        if upload_to_cloud:
            cloud = CloudStorageClient(simulate_failure=simulate_cloud_failure)
            cloud_res = cloud.upload_backup(final_path, cat, checksum)
            if cloud_res.success:
                record.cloud_uploaded = True
                record.cloud_provider = cloud_res.provider
                record.s3_bucket = cloud_res.bucket
                record.s3_key = cloud_res.key
                record.s3_etag = cloud_res.etag
                record.s3_version_id = cloud_res.version_id
                db.add(record)
                db.commit()
                db.refresh(record)
            else:
                record_alert(
                    db,
                    severity="critical",
                    category="cloud",
                    title=f"Cloud upload failed for {backup_id}",
                    message=cloud_res.error or "Upload failed after configured retries.",
                )

        # Post-backup integrity verification
        if verify_after:
            verify_backup_integrity(
                db,
                record,
                check_archive=True,
                check_cloud=record.cloud_uploaded,
            )

        evaluate_backup_anomaly(db, record)
        record_audit(
            db,
            actor=triggered_by,
            action="backup_create",
            resource_type="backup",
            resource_id=backup_id,
            outcome="success",
            details=f"db={target_db}, category={cat}, size={file_size}B, cloud={record.cloud_uploaded}",
        )
        return record

    except Exception as exc:
        duration = round(time.perf_counter() - started, 4)
        safe_err = redact_secrets(str(exc))
        raw_dump_path.unlink(missing_ok=True)
        if final_path != raw_dump_path:
            final_path.unlink(missing_ok=True)

        record.status = "failed"
        record.duration_seconds = duration
        record.error_message = safe_err
        record.completed_at = utcnow()
        db.add(record)
        db.commit()
        db.refresh(record)

        record_alert(
            db,
            severity="critical",
            category="backup",
            title=f"Backup failed for {target_db} ({cat})",
            message=safe_err,
        )
        evaluate_backup_anomaly(db, record)
        record_audit(
            db,
            actor=triggered_by,
            action="backup_create",
            resource_type="backup",
            resource_id=backup_id,
            outcome="failed",
            details=safe_err,
        )
        return record
