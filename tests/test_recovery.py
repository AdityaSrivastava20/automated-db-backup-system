"""Tests for isolated recovery, tampered backup rejection, production guard, and RTO tracking."""

from __future__ import annotations

from pathlib import Path

from backend import backup_engine, recovery_engine
from tests.conftest import make_fake_pg_run


def test_restore_valid_backup_to_isolated_db_records_rto(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.recovery_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.recovery_engine._ensure_isolated_database_exists", lambda db, recreate=True: None)
    monkeypatch.setattr(
        "backend.recovery_engine._verify_restored_database",
        lambda db: (3, 7, "Verified 3 table(s), 7 total row(s) (employees: 4 rows)"),
    )

    bkp = backup_engine.run_backup(db=db_session, category="daily", encrypt=True)
    rec = recovery_engine.restore_backup(
        db=db_session,
        backup_id=bkp.backup_id,
        target_database="company_db_restore_test",
    )

    assert rec.status == "success"
    assert rec.is_isolated_test is True
    assert rec.tables_verified == 3
    assert rec.rows_verified == 7
    assert rec.duration_seconds >= 0.0


def test_restore_corrupted_backup_is_rejected(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    bkp = backup_engine.run_backup(db=db_session, category="manual", upload_to_cloud=False)
    Path(bkp.local_path).write_bytes(b"corrupted-bytes")

    rec = recovery_engine.restore_backup(
        db=db_session,
        backup_id=bkp.backup_id,
        target_database="company_db_restore_test",
    )
    assert rec.status == "rejected"
    assert "verification failed" in (rec.error_message or "").lower()


def test_production_overwrite_rejected_without_explicit_authorization(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    bkp = backup_engine.run_backup(db=db_session, category="daily")

    # Attempt to overwrite primary company_db without flag/token
    rec = recovery_engine.restore_backup(
        db=db_session,
        backup_id=bkp.backup_id,
        target_database="company_db",
        allow_production_overwrite=False,
    )
    assert rec.status == "rejected"
    assert rec.is_isolated_test is False
    assert "production overwrite rejected" in (rec.error_message or "").lower()
