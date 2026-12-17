"""Backup integrity verification: SHA-256 checksums, archive listing, and cloud sync checks."""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from backend.cloud_storage import CloudStorageClient
from backend.notification import get_logger, record_alert
from config.settings import get_settings, redact_secrets
from database.models import BackupRecord, VerificationRecord, utcnow

logger = get_logger("backup_system.verification")


@dataclass
class VerificationOutcome:
    """Result of verifying a backup artifact."""

    passed: bool
    verification_type: str
    expected_checksum: Optional[str]
    actual_checksum: Optional[str]
    file_size_bytes: int
    details: str
    duration_seconds: float


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest for a file in streaming chunks."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decrypt_backup_to_path(encrypted_path: Path, output_path: Path, encryption_key: str) -> Path:
    """Decrypt a Fernet-encrypted backup file to output_path."""
    if not encryption_key:
        raise ValueError("BACKUP_ENCRYPTION_KEY is required to decrypt an encrypted backup.")
    fernet = Fernet(encryption_key.encode("utf-8"))
    try:
        decrypted = fernet.decrypt(encrypted_path.read_bytes())
    except InvalidToken as exc:
        raise ValueError("Decryption failed: invalid key or tampered backup file.") from exc
    output_path.write_bytes(decrypted)
    return output_path


def validate_pg_dump_archive(dump_path: Path) -> tuple[bool, str]:
    """Validate custom-format PostgreSQL dump archive using pg_restore --list (or PGDMP header fallback)."""
    if not dump_path.exists() or dump_path.stat().st_size == 0:
        return False, "Dump file missing or empty."

    with dump_path.open("rb") as fh:
        magic = fh.read(5)
    if magic != b"PGDMP":
        return False, f"Invalid PostgreSQL custom dump header (expected PGDMP, got {magic!r})."

    settings = get_settings()
    pg_restore_bin = settings.pg_executable("pg_restore")
    try:
        proc = subprocess.run(
            [pg_restore_bin, "--list", str(dump_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0:
            entries = [line for line in proc.stdout.splitlines() if line and not line.startswith(";")]
            return True, f"pg_restore --list passed ({len(entries)} TOC entries)."
        return False, f"pg_restore --list failed: {redact_secrets(proc.stderr.strip())}"
    except FileNotFoundError:
        # If pg_restore binary is unavailable in minimal container, PGDMP header check already passed
        return True, "PGDMP archive header verified (pg_restore CLI unavailable)."
    except Exception as exc:
        return False, f"Archive inspection error: {redact_secrets(str(exc))}"


def verify_backup_integrity(
    db: Session,
    backup: BackupRecord,
    check_archive: bool = True,
    check_cloud: bool = True,
) -> VerificationOutcome:
    """Verify local file existence, size, SHA-256 checksum, archive structure, and cloud copy."""
    started = time.perf_counter()
    settings = get_settings()
    local_path = Path(backup.local_path)

    if not local_path.exists():
        outcome = VerificationOutcome(
            passed=False,
            verification_type="checksum",
            expected_checksum=backup.checksum_sha256,
            actual_checksum=None,
            file_size_bytes=0,
            details=f"Local backup file missing: {local_path}",
            duration_seconds=round(time.perf_counter() - started, 4),
        )
        _persist_verification(db, backup, outcome)
        return outcome

    size_bytes = local_path.stat().st_size
    if size_bytes <= 0:
        outcome = VerificationOutcome(
            passed=False,
            verification_type="checksum",
            expected_checksum=backup.checksum_sha256,
            actual_checksum=None,
            file_size_bytes=size_bytes,
            details="Backup file is empty (0 bytes).",
            duration_seconds=round(time.perf_counter() - started, 4),
        )
        _persist_verification(db, backup, outcome)
        return outcome

    actual_sha = compute_sha256(local_path)
    if backup.checksum_sha256 and actual_sha != backup.checksum_sha256:
        outcome = VerificationOutcome(
            passed=False,
            verification_type="checksum",
            expected_checksum=backup.checksum_sha256,
            actual_checksum=actual_sha,
            file_size_bytes=size_bytes,
            details="SHA-256 checksum mismatch! Backup file may be corrupted or tampered.",
            duration_seconds=round(time.perf_counter() - started, 4),
        )
        _persist_verification(db, backup, outcome)
        return outcome

    details_parts = [f"SHA-256 verified ({actual_sha[:12]}...), size={size_bytes}B"]

    # Archive structural check
    v_type = "checksum"
    if check_archive:
        v_type = "archive_list"
        if backup.encrypted:
            try:
                with tempfile.TemporaryDirectory() as tmpdir:
                    tmp_dump = Path(tmpdir) / "decrypted.dump"
                    decrypt_backup_to_path(local_path, tmp_dump, settings.backup_encryption_key)
                    ok, archive_msg = validate_pg_dump_archive(tmp_dump)
            except Exception as exc:
                ok, archive_msg = False, str(exc)
        else:
            ok, archive_msg = validate_pg_dump_archive(local_path)

        if not ok:
            outcome = VerificationOutcome(
                passed=False,
                verification_type=v_type,
                expected_checksum=backup.checksum_sha256,
                actual_checksum=actual_sha,
                file_size_bytes=size_bytes,
                details=archive_msg,
                duration_seconds=round(time.perf_counter() - started, 4),
            )
            _persist_verification(db, backup, outcome)
            return outcome
        details_parts.append(archive_msg)

    # Cloud sync check
    if check_cloud and backup.cloud_uploaded and backup.s3_bucket and backup.s3_key:
        cloud = CloudStorageClient(mode=backup.cloud_provider)
        ok_cloud, cloud_msg = cloud.verify_remote_object(
            bucket=backup.s3_bucket,
            key=backup.s3_key,
            expected_size=size_bytes,
            expected_sha256=actual_sha,
        )
        if not ok_cloud:
            outcome = VerificationOutcome(
                passed=False,
                verification_type="cloud_sync",
                expected_checksum=backup.checksum_sha256,
                actual_checksum=actual_sha,
                file_size_bytes=size_bytes,
                details=cloud_msg,
                duration_seconds=round(time.perf_counter() - started, 4),
            )
            _persist_verification(db, backup, outcome)
            return outcome
        details_parts.append(cloud_msg)

    outcome = VerificationOutcome(
        passed=True,
        verification_type=v_type,
        expected_checksum=backup.checksum_sha256,
        actual_checksum=actual_sha,
        file_size_bytes=size_bytes,
        details=" | ".join(details_parts),
        duration_seconds=round(time.perf_counter() - started, 4),
    )
    _persist_verification(db, backup, outcome)
    return outcome


def _persist_verification(db: Session, backup: BackupRecord, outcome: VerificationOutcome) -> None:
    record = VerificationRecord(
        backup_record_id=backup.id,
        verification_type=outcome.verification_type,
        status="passed" if outcome.passed else "failed",
        expected_checksum=outcome.expected_checksum,
        actual_checksum=outcome.actual_checksum,
        file_size_bytes=outcome.file_size_bytes,
        details=outcome.details,
        duration_seconds=outcome.duration_seconds,
    )
    db.add(record)

    backup.verified = outcome.passed
    backup.verification_status = "passed" if outcome.passed else "failed"
    backup.last_verified_at = utcnow()
    db.add(backup)
    db.commit()
    db.refresh(backup)

    if not outcome.passed:
        record_alert(
            db,
            severity="critical",
            category="verification",
            title=f"Integrity verification failed for {backup.backup_id}",
            message=outcome.details,
        )
    else:
        logger.info("Verification passed for %s: %s", backup.backup_id, outcome.details)
