"""Tests for checksum verification, tamper detection, and anomaly detection."""

from __future__ import annotations

from pathlib import Path

from backend import backup_engine
from backend.verification import verify_backup_integrity
from tests.conftest import make_fake_pg_run


def test_modified_backup_file_fails_checksum_verification(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    record = backup_engine.run_backup(db=db_session, category="daily", upload_to_cloud=False)
    assert record.verified is True

    # Tamper with local backup artifact
    p = Path(record.local_path)
    p.write_bytes(p.read_bytes() + b"TAMPERED")

    outcome = verify_backup_integrity(db_session, record, check_archive=True, check_cloud=False)
    assert outcome.passed is False
    assert "checksum mismatch" in outcome.details.lower()
    assert record.verified is False
    assert record.verification_status == "failed"


def test_anomaly_detection_flags_unexpected_size_drop(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    # Create 3 baseline backups (~540 bytes each)
    for _ in range(3):
        rec = backup_engine.run_backup(db=db_session, category="daily", upload_to_cloud=False)
        assert rec.anomaly_flagged is False

    # Create a tiny anomalous backup (< 50% of baseline mean)
    def _tiny_dump(cmd, **kwargs):
        out_file = Path(cmd[cmd.index("-f") + 1])
        out_file.write_bytes(b"PGDMPtiny")
        import subprocess
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend.backup_engine.subprocess.run", _tiny_dump)
    anomalous = backup_engine.run_backup(db=db_session, category="daily", upload_to_cloud=False)
    assert anomalous.status == "success"
    assert anomalous.anomaly_flagged is True
    assert "unexpected backup size" in (anomalous.anomaly_reason or "").lower()
