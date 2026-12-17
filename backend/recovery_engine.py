"""Database recovery engine with pre-restore validation, isolated DB safety, and RTO tracking."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from psycopg2 import sql
from sqlalchemy.orm import Session

from backend.cloud_storage import CloudStorageClient
from backend.notification import get_logger, record_alert, record_audit
from backend.verification import decrypt_backup_to_path, verify_backup_integrity
from config.settings import get_settings, redact_secrets
from database.connection import get_pg_connection
from database.models import BackupRecord, RecoveryRecord, utcnow

logger = get_logger("backup_system.recovery")

SAFE_DB_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,62}$")


class RecoveryValidationError(ValueError):
    """Raised when a restore request fails pre-flight validation or safety checks."""


def _validate_db_identifier(db_name: str) -> str:
    if not SAFE_DB_NAME_RE.match(db_name):
        raise RecoveryValidationError(
            f"Invalid PostgreSQL database identifier '{db_name}'. Use alphanumeric characters and underscores."
        )
    return db_name


def _ensure_isolated_database_exists(target_db: str, recreate: bool = True) -> None:
    """Create (or cleanly recreate) an isolated target database for safe restoration."""
    conn = get_pg_connection(database="postgres", autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_db,))
            exists = cur.fetchone() is not None
            if exists and recreate:
                cur.execute(
                    """
                    SELECT pg_terminate_backend(pid)
                    FROM pg_stat_activity
                    WHERE datname = %s AND pid <> pg_backend_pid()
                    """,
                    (target_db,),
                )
                cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(target_db)))
                exists = False
            if not exists:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target_db)))
    finally:
        conn.close()


def _verify_restored_database(target_db: str) -> tuple[int, int, str]:
    """Inspect restored public tables and row counts to confirm usable recovery."""
    conn = get_pg_connection(database=target_db)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = 'public'
                ORDER BY tablename
                """
            )
            tables = [row[0] for row in cur.fetchall()]
            total_rows = 0
            breakdown: list[str] = []
            for tbl in tables:
                cur.execute(sql.SQL("SELECT COUNT(*) FROM public.{}").format(sql.Identifier(tbl)))
                count = int(cur.fetchone()[0])
                total_rows += count
                breakdown.append(f"{tbl}: {count} rows")
            summary = (
                f"Verified {len(tables)} table(s), {total_rows} total row(s)"
                + (f" ({', '.join(breakdown)})" if breakdown else "")
            )
            return len(tables), total_rows, summary
    finally:
        conn.close()


def restore_backup(
    db: Session,
    backup_id: str,
    target_database: Optional[str] = None,
    allow_production_overwrite: bool = False,
    auth_token: Optional[str] = None,
    initiated_by: str = "operator",
    pg_restore_cmd_override: Optional[list[str]] = None,
    skip_db_verification: bool = False,
) -> RecoveryRecord:
    """Validate and restore a selected backup into an isolated (or explicitly authorized) database."""
    settings = get_settings()
    backup = db.query(BackupRecord).filter(BackupRecord.backup_id == backup_id).first()
    if not backup:
        raise RecoveryValidationError(f"Backup '{backup_id}' not found.")

    dest_db = _validate_db_identifier(target_database or settings.restore_test_db)
    is_isolated = dest_db != settings.pg_database

    recovery_id = f"rec_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"

    # Safety requirement: never overwrite primary database without explicit flag & valid auth token
    if not is_isolated:
        if not allow_production_overwrite or auth_token != settings.admin_auth_token:
            rec = RecoveryRecord(
                recovery_id=recovery_id,
                backup_record_id=backup.id,
                source_backup_id=backup.backup_id,
                target_database=dest_db,
                is_isolated_test=False,
                status="rejected",
                error_message=(
                    "Production overwrite rejected: requires allow_production_overwrite=true and valid authorization token."
                ),
                initiated_by=initiated_by,
                completed_at=utcnow(),
            )
            db.add(rec)
            db.commit()
            db.refresh(rec)
            record_audit(
                db,
                actor=initiated_by,
                action="restore_production",
                resource_type="database",
                resource_id=dest_db,
                outcome="denied",
                details=f"Rejected unverified/unauthorized production overwrite from {backup_id}",
            )
            return rec

    rec = RecoveryRecord(
        recovery_id=recovery_id,
        backup_record_id=backup.id,
        source_backup_id=backup.backup_id,
        target_database=dest_db,
        is_isolated_test=is_isolated,
        status="running",
        initiated_by=initiated_by,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)

    started = time.perf_counter()
    try:
        if backup.status != "success":
            raise RecoveryValidationError(
                f"Backup '{backup_id}' has status '{backup.status}' and cannot be restored."
            )

        local_path = Path(backup.local_path)
        if not local_path.exists() and backup.cloud_uploaded and backup.s3_bucket and backup.s3_key:
            logger.info("Local file missing; downloading %s from cloud storage...", backup_id)
            cloud = CloudStorageClient(mode=backup.cloud_provider)
            cloud.download_backup(backup.s3_bucket, backup.s3_key, local_path)

        # Pre-restore integrity & archive check
        v_outcome = verify_backup_integrity(db, backup, check_archive=True, check_cloud=False)
        if not v_outcome.passed:
            raise RecoveryValidationError(f"Pre-restore verification failed: {v_outcome.details}")

        with tempfile.TemporaryDirectory() as tmpdir:
            restore_source = local_path
            if backup.encrypted:
                restore_source = Path(tmpdir) / "restore_decrypted.dump"
                decrypt_backup_to_path(local_path, restore_source, settings.backup_encryption_key)

            if pg_restore_cmd_override is None:
                _ensure_isolated_database_exists(dest_db, recreate=is_isolated)

            pg_restore_bin = settings.pg_executable("pg_restore")
            cmd = pg_restore_cmd_override or [
                pg_restore_bin,
                "-h",
                settings.pg_host,
                "-p",
                str(settings.pg_port),
                "-U",
                settings.pg_user,
                "--clean",
                "--if-exists",
                "--no-owner",
                "-d",
                dest_db,
                str(restore_source),
            ]
            env = os.environ.copy()
            env["PGPASSWORD"] = settings.pg_password

            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
            if proc.returncode != 0:
                err = redact_secrets(proc.stderr.strip() or proc.stdout.strip() or "pg_restore failed")
                raise RuntimeError(f"pg_restore exited with code {proc.returncode}: {err}")

        if skip_db_verification:
            tables_count, rows_count, summary = 0, 0, "pg_restore succeeded (DB inspection skipped)"
        else:
            tables_count, rows_count, summary = _verify_restored_database(dest_db)

        duration = round(time.perf_counter() - started, 4)
        rec.status = "success"
        rec.duration_seconds = duration
        rec.tables_verified = tables_count
        rec.rows_verified = rows_count
        rec.verification_summary = summary
        rec.completed_at = utcnow()
        db.add(rec)
        db.commit()
        db.refresh(rec)

        record_audit(
            db,
            actor=initiated_by,
            action="restore_execute",
            resource_type="database",
            resource_id=dest_db,
            outcome="success",
            details=f"backup={backup_id}, isolated={is_isolated}, duration={duration}s, {summary}",
        )
        logger.info("Recovery %s succeeded into %s in %.2fs", recovery_id, dest_db, duration)
        return rec

    except RecoveryValidationError as exc:
        duration = round(time.perf_counter() - started, 4)
        safe_err = redact_secrets(str(exc))
        rec.status = "rejected"
        rec.duration_seconds = duration
        rec.error_message = safe_err
        rec.completed_at = utcnow()
        db.add(rec)
        db.commit()
        db.refresh(rec)

        record_alert(
            db,
            severity="warning",
            category="recovery",
            title=f"Restore rejected for {backup_id}",
            message=safe_err,
        )
        record_audit(
            db,
            actor=initiated_by,
            action="restore_execute",
            resource_type="database",
            resource_id=dest_db,
            outcome="denied",
            details=safe_err,
        )
        return rec

    except Exception as exc:
        duration = round(time.perf_counter() - started, 4)
        safe_err = redact_secrets(str(exc))
        rec.status = "failed"
        rec.duration_seconds = duration
        rec.error_message = safe_err
        rec.completed_at = utcnow()
        db.add(rec)
        db.commit()
        db.refresh(rec)

        record_alert(
            db,
            severity="critical",
            category="recovery",
            title=f"Recovery failed for {backup_id} -> {dest_db}",
            message=safe_err,
        )
        record_audit(
            db,
            actor=initiated_by,
            action="restore_execute",
            resource_type="database",
            resource_id=dest_db,
            outcome="failed",
            details=safe_err,
        )
        return rec
