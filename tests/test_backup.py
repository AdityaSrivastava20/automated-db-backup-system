"""Tests for manual backups, encryption, secret redaction, and safe DB failure handling."""

from __future__ import annotations

from pathlib import Path

from backend import backup_engine
from backend.notification import tail_log_lines
from database.models import AlertEvent
from tests.conftest import make_fake_pg_run


def test_manual_backup_creates_file_checksum_and_cloud_copy(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    record = backup_engine.run_backup(
        db=db_session,
        category="daily",
        upload_to_cloud=True,
        verify_after=True,
        triggered_by="pytest",
    )

    assert record.status == "success"
    assert record.category == "daily"
    assert record.file_size_bytes > 0
    assert record.checksum_sha256 is not None and len(record.checksum_sha256) == 64
    assert Path(record.local_path).exists()
    assert record.cloud_uploaded is True
    assert record.verified is True
    assert record.verification_status == "passed"


def test_encrypted_backup_creates_fernet_ciphertext_and_verifies(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    record = backup_engine.run_backup(
        db=db_session,
        category="manual",
        encrypt=True,
        upload_to_cloud=True,
        verify_after=True,
    )

    assert record.status == "success"
    assert record.encrypted is True
    assert record.filename.endswith(".dump.enc")
    raw = Path(record.local_path).read_bytes()
    assert not raw.startswith(b"PGDMP")  # encrypted on disk
    assert record.verified is True


def test_stopped_database_fails_safely_and_redacts_secrets(db_session, monkeypatch):
    monkeypatch.setattr(
        "backend.backup_engine.subprocess.run",
        make_fake_pg_run(
            should_fail=True,
            fail_stderr="pg_dump: error: connection to server failed using password super-secret-pg-pass",
        ),
    )

    record = backup_engine.run_backup(db=db_session, category="manual")

    assert record.status == "failed"
    assert not Path(record.local_path).exists()
    assert "super-secret-pg-pass" not in (record.error_message or "")
    assert "***REDACTED***" in (record.error_message or "")

    alerts = db_session.query(AlertEvent).all()
    assert any(a.severity == "critical" and a.category == "backup" for a in alerts)
    logs = "\n".join(tail_log_lines(50))
    assert "super-secret-pg-pass" not in logs
