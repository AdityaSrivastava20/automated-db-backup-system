"""Tests for retention policy pruning, cloud upload failure/retry, and scheduled job execution."""

from __future__ import annotations

from pathlib import Path

from backend import backup_engine, scheduler
from database.models import AlertEvent, BackupRecord
from tests.conftest import make_fake_pg_run


def test_retention_policy_prunes_only_expired_backups_and_protects_minimum(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    scheduler.seed_default_schedules(db_session)
    # Set daily retention to 2
    daily_cfg = db_session.query(scheduler.ScheduleConfig).filter_by(job_id="daily").first()
    daily_cfg.retention_count = 2
    db_session.add(daily_cfg)
    db_session.commit()

    created = []
    for _ in range(4):
        created.append(backup_engine.run_backup(db=db_session, category="daily", upload_to_cloud=True))

    result = scheduler.apply_retention_policy(db_session, categories=["daily"])
    assert result["deleted_count"] == 2
    assert result["remaining_valid_backups"] == 2

    active_daily = (
        db_session.query(BackupRecord)
        .filter(BackupRecord.category == "daily", BackupRecord.status == "success")
        .all()
    )
    assert len(active_daily) == 2
    # Oldest 2 files were deleted from local disk
    assert not Path(created[0].local_path).exists()
    assert not Path(created[1].local_path).exists()
    assert Path(created[2].local_path).exists()
    assert Path(created[3].local_path).exists()


def test_simulated_cloud_upload_failure_retries_and_logs_alert(db_session, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    rec = backup_engine.run_backup(
        db=db_session,
        category="manual",
        upload_to_cloud=True,
        simulate_cloud_failure=True,
    )

    assert rec.status == "success"  # local backup succeeded
    assert rec.cloud_uploaded is False
    cloud_alerts = db_session.query(AlertEvent).filter(AlertEvent.category == "cloud").all()
    assert len(cloud_alerts) >= 1


def test_scheduled_job_execution_runs_backup_and_updates_schedule(isolated_env, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    from database.connection import session_scope

    with session_scope() as db:
        scheduler.seed_default_schedules(db)

    scheduler.execute_scheduled_job("hourly")

    with session_scope() as db:
        backups = db.query(BackupRecord).filter(BackupRecord.category == "hourly").all()
        assert len(backups) == 1
        assert backups[0].triggered_by == "scheduler:hourly"
        cfg = db.query(scheduler.ScheduleConfig).filter_by(job_id="hourly").first()
        assert cfg.last_run_at is not None
