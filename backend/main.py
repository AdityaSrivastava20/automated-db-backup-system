"""FastAPI application exposing backup, recovery, verification, scheduling, PITR, and metrics APIs."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.backup_engine import run_backup
from backend.cloud_storage import CloudStorageClient
from backend.notification import record_audit, tail_log_lines
from backend.pitr import generate_pitr_recovery_plan, get_pitr_status, trigger_base_backup
from backend.recovery_engine import RecoveryValidationError, restore_backup
from backend.scheduler import apply_retention_policy, parse_trigger, scheduler_service, seed_default_schedules
from backend.verification import verify_backup_integrity
from config.settings import get_settings
from database.connection import get_db, get_pg_connection, init_db, session_scope
from database.models import (
    AlertEvent,
    AuditLog,
    BackupRecord,
    RecoveryRecord,
    ScheduleConfig,
    VerificationRecord,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with session_scope() as db:
        seed_default_schedules(db)
    scheduler_service.start()
    try:
        yield
    finally:
        scheduler_service.stop()


settings = get_settings()
app = FastAPI(
    title=settings.app_name,
    description="API for automated PostgreSQL backups, S3 storage, integrity verification, monitoring, and recovery.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list or ["*"],
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$" if settings.environment != "production" else None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Pydantic Schemas ----------

class TriggerBackupRequest(BaseModel):
    category: str = Field(default="manual", pattern="^(hourly|daily|weekly|monthly|manual)$")
    database_name: Optional[str] = None
    upload_to_cloud: bool = True
    encrypt: Optional[bool] = None
    verify_after: bool = True
    simulate_cloud_failure: Optional[bool] = None


class RestoreRequest(BaseModel):
    backup_id: str
    target_database: Optional[str] = None
    allow_production_overwrite: bool = False
    auth_token: Optional[str] = None
    initiated_by: str = "dashboard_operator"


class UpdateScheduleRequest(BaseModel):
    enabled: Optional[bool] = None
    cron_or_interval: Optional[str] = None
    retention_count: Optional[int] = Field(default=None, ge=0, le=365)
    upload_to_cloud: Optional[bool] = None
    run_verification: Optional[bool] = None


class PITRPlanRequest(BaseModel):
    target_time: str = Field(description="ISO-8601 timestamp, e.g. 2026-12-17T10:30:00Z")


# ---------- Helper Serializers ----------

def _serialize_backup(b: BackupRecord) -> dict:
    return {
        "id": b.id,
        "backup_id": b.backup_id,
        "database_name": b.database_name,
        "category": b.category,
        "filename": b.filename,
        "local_path": b.local_path,
        "backup_format": b.backup_format,
        "encrypted": b.encrypted,
        "compressed": b.compressed,
        "status": b.status,
        "file_size_bytes": b.file_size_bytes,
        "checksum_sha256": b.checksum_sha256,
        "duration_seconds": b.duration_seconds,
        "cloud_uploaded": b.cloud_uploaded,
        "cloud_provider": b.cloud_provider,
        "s3_bucket": b.s3_bucket,
        "s3_key": b.s3_key,
        "s3_etag": b.s3_etag,
        "s3_version_id": b.s3_version_id,
        "verified": b.verified,
        "verification_status": b.verification_status,
        "last_verified_at": b.last_verified_at.isoformat() if b.last_verified_at else None,
        "anomaly_flagged": b.anomaly_flagged,
        "anomaly_reason": b.anomaly_reason,
        "error_message": b.error_message,
        "triggered_by": b.triggered_by,
        "created_at": b.created_at.isoformat() if b.created_at else None,
        "completed_at": b.completed_at.isoformat() if b.completed_at else None,
    }


def _serialize_recovery(r: RecoveryRecord) -> dict:
    return {
        "id": r.id,
        "recovery_id": r.recovery_id,
        "source_backup_id": r.source_backup_id,
        "target_database": r.target_database,
        "is_isolated_test": r.is_isolated_test,
        "status": r.status,
        "duration_seconds": r.duration_seconds,
        "tables_verified": r.tables_verified,
        "rows_verified": r.rows_verified,
        "verification_summary": r.verification_summary,
        "error_message": r.error_message,
        "initiated_by": r.initiated_by,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "completed_at": r.completed_at.isoformat() if r.completed_at else None,
    }


# ---------- Endpoints ----------

@app.get("/")
def root():
    return {
        "service": settings.app_name,
        "status": "ok",
        "docs": "/docs",
        "health": "/api/health",
    }


@app.get("/api/health")
def health_check():
    cfg = get_settings()
    pg_ok = False
    pg_error = None
    try:
        conn = get_pg_connection(database="postgres")
        conn.close()
        pg_ok = True
    except Exception as exc:
        pg_error = str(exc)

    return {
        "status": "ok",
        "environment": cfg.environment,
        "postgresql_reachable": pg_ok,
        "postgresql_error": pg_error,
        "pg_bin_dir": cfg.pg_bin_dir,
        "cloud_storage_mode": cfg.cloud_storage_mode,
        "target_database": cfg.pg_database,
        "restore_test_database": cfg.restore_test_db,
    }


@app.get("/api/databases")
def list_databases():
    """List non-template databases available on the connected PostgreSQL server."""
    cfg = get_settings()
    databases: list[str] = []
    error: Optional[str] = None
    try:
        conn = get_pg_connection(database="postgres")
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT datname FROM pg_database WHERE datistemplate = false ORDER BY datname;"
                )
                databases = [row[0] for row in cur.fetchall()]
        finally:
            conn.close()
    except Exception as exc:
        error = str(exc)
        databases = [cfg.pg_database]

    return {
        "default_database": cfg.pg_database,
        "databases": databases or [cfg.pg_database],
        "error": error,
    }


@app.get("/api/metrics")
def get_dashboard_metrics(db: Session = Depends(get_db)):
    cfg = get_settings()
    all_backups = db.query(BackupRecord).filter(BackupRecord.status != "deleted").all()
    total_backups = len(all_backups)
    successful = [b for b in all_backups if b.status == "success"]
    failed = [b for b in all_backups if b.status == "failed"]
    verified = [b for b in successful if b.verified]
    anomalies = [b for b in all_backups if b.anomaly_flagged]

    last_success = max((b.completed_at or b.created_at for b in successful), default=None)
    local_storage_bytes = sum(
        Path(b.local_path).stat().st_size
        for b in successful
        if Path(b.local_path).exists()
    )
    cloud_storage_bytes = CloudStorageClient().get_storage_usage_bytes()

    # Measured RPO = elapsed minutes since last successful backup
    measured_rpo_minutes = None
    if last_success:
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        measured_rpo_minutes = round(max(0.0, (now_utc - last_success).total_seconds() / 60.0), 2)

    # Measured RTO = average / latest successful recovery duration
    recent_recoveries = (
        db.query(RecoveryRecord)
        .filter(RecoveryRecord.status == "success")
        .order_by(RecoveryRecord.created_at.desc())
        .limit(10)
        .all()
    )
    latest_rto_seconds = recent_recoveries[0].duration_seconds if recent_recoveries else None
    avg_rto_seconds = (
        round(sum(r.duration_seconds for r in recent_recoveries) / len(recent_recoveries), 2)
        if recent_recoveries
        else None
    )

    unack_alerts = db.query(AlertEvent).filter(AlertEvent.acknowledged.is_(False)).count()

    return {
        "total_backups": total_backups,
        "successful_backups": len(successful),
        "failed_backups": len(failed),
        "verified_backups": len(verified),
        "anomalies_detected": len(anomalies),
        "last_successful_backup": last_success.isoformat() if last_success else None,
        "local_storage_bytes": local_storage_bytes,
        "cloud_storage_bytes": cloud_storage_bytes,
        "cloud_storage_mode": cfg.cloud_storage_mode,
        "rpo_target_minutes": cfg.target_rpo_minutes,
        "measured_rpo_minutes": measured_rpo_minutes,
        "rpo_compliant": (
            measured_rpo_minutes is not None and measured_rpo_minutes <= cfg.target_rpo_minutes
        ),
        "rto_target_minutes": cfg.target_rto_minutes,
        "latest_rto_seconds": latest_rto_seconds,
        "avg_rto_seconds": avg_rto_seconds,
        "unacknowledged_alerts": unack_alerts,
    }


@app.get("/api/backups")
def list_backups(
    category: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    q = db.query(BackupRecord).filter(BackupRecord.status != "deleted")
    if category:
        q = q.filter(BackupRecord.category == category)
    if status:
        q = q.filter(BackupRecord.status == status)
    rows = q.order_by(BackupRecord.created_at.desc()).limit(limit).all()
    return {"items": [_serialize_backup(r) for r in rows]}


@app.post("/api/backups/trigger")
def trigger_backup(req: TriggerBackupRequest, db: Session = Depends(get_db)):
    rec = run_backup(
        db=db,
        category=req.category,
        database_name=req.database_name,
        upload_to_cloud=req.upload_to_cloud,
        encrypt=req.encrypt,
        verify_after=req.verify_after,
        triggered_by="api_operator",
        simulate_cloud_failure=req.simulate_cloud_failure,
    )
    return _serialize_backup(rec)


@app.post("/api/backups/{backup_id}/verify")
def verify_backup_endpoint(backup_id: str, db: Session = Depends(get_db)):
    backup = db.query(BackupRecord).filter(BackupRecord.backup_id == backup_id).first()
    if not backup:
        raise HTTPException(status_code=404, detail=f"Backup '{backup_id}' not found")
    outcome = verify_backup_integrity(
        db,
        backup,
        check_archive=True,
        check_cloud=backup.cloud_uploaded,
    )
    return {
        "backup_id": backup.backup_id,
        "passed": outcome.passed,
        "verification_type": outcome.verification_type,
        "expected_checksum": outcome.expected_checksum,
        "actual_checksum": outcome.actual_checksum,
        "file_size_bytes": outcome.file_size_bytes,
        "details": outcome.details,
        "duration_seconds": outcome.duration_seconds,
    }


@app.get("/api/backups/{backup_id}/verifications")
def list_backup_verifications(backup_id: str, db: Session = Depends(get_db)):
    backup = db.query(BackupRecord).filter(BackupRecord.backup_id == backup_id).first()
    if not backup:
        raise HTTPException(status_code=404, detail=f"Backup '{backup_id}' not found")
    rows = (
        db.query(VerificationRecord)
        .filter(VerificationRecord.backup_record_id == backup.id)
        .order_by(VerificationRecord.created_at.desc())
        .all()
    )
    return {
        "items": [
            {
                "id": v.id,
                "verification_type": v.verification_type,
                "status": v.status,
                "expected_checksum": v.expected_checksum,
                "actual_checksum": v.actual_checksum,
                "file_size_bytes": v.file_size_bytes,
                "details": v.details,
                "duration_seconds": v.duration_seconds,
                "created_at": v.created_at.isoformat(),
            }
            for v in rows
        ]
    }


@app.delete("/api/backups/{backup_id}")
def delete_backup(
    backup_id: str,
    x_admin_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    cfg = get_settings()
    if x_admin_token != cfg.admin_auth_token:
        record_audit(
            db,
            actor="api_operator",
            action="backup_delete",
            resource_type="backup",
            resource_id=backup_id,
            outcome="denied",
            details="Invalid or missing X-Admin-Token",
        )
        raise HTTPException(status_code=403, detail="Authorization token required to delete backups.")

    backup = db.query(BackupRecord).filter(BackupRecord.backup_id == backup_id).first()
    if not backup:
        raise HTTPException(status_code=404, detail=f"Backup '{backup_id}' not found")

    Path(backup.local_path).unlink(missing_ok=True)
    if backup.cloud_uploaded and backup.s3_bucket and backup.s3_key:
        CloudStorageClient(mode=backup.cloud_provider).delete_remote_object(
            backup.s3_bucket, backup.s3_key
        )
    backup.status = "deleted"
    db.add(backup)
    db.commit()
    record_audit(
        db,
        actor="api_operator",
        action="backup_delete",
        resource_type="backup",
        resource_id=backup_id,
        outcome="success",
        details="Deleted local and cloud backup artifacts",
    )
    return {"deleted": True, "backup_id": backup_id}


@app.get("/api/recoveries")
def list_recoveries(limit: int = Query(default=30, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.query(RecoveryRecord).order_by(RecoveryRecord.created_at.desc()).limit(limit).all()
    return {"items": [_serialize_recovery(r) for r in rows]}


@app.post("/api/recoveries/restore")
def execute_restore(req: RestoreRequest, db: Session = Depends(get_db)):
    try:
        rec = restore_backup(
            db=db,
            backup_id=req.backup_id,
            target_database=req.target_database,
            allow_production_overwrite=req.allow_production_overwrite,
            auth_token=req.auth_token,
            initiated_by=req.initiated_by,
        )
        return _serialize_recovery(rec)
    except RecoveryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/schedules")
def list_schedules(db: Session = Depends(get_db)):
    rows = seed_default_schedules(db)
    return {
        "items": [
            {
                "job_id": s.job_id,
                "enabled": s.enabled,
                "cron_or_interval": s.cron_or_interval,
                "retention_count": s.retention_count,
                "upload_to_cloud": s.upload_to_cloud,
                "run_verification": s.run_verification,
                "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None,
                "next_run_at": (
                    (scheduler_service.get_live_next_run(s.job_id) or s.next_run_at).isoformat()
                    if (scheduler_service.get_live_next_run(s.job_id) or s.next_run_at)
                    else None
                ),
            }
            for s in rows
        ]
    }


@app.put("/api/schedules/{job_id}")
def update_schedule(job_id: str, req: UpdateScheduleRequest, db: Session = Depends(get_db)):
    cfg = db.query(ScheduleConfig).filter(ScheduleConfig.job_id == job_id).first()
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Schedule '{job_id}' not found")

    if req.cron_or_interval is not None:
        try:
            parse_trigger(req.cron_or_interval)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cfg.cron_or_interval = req.cron_or_interval

    if req.enabled is not None:
        cfg.enabled = req.enabled
    if req.retention_count is not None:
        cfg.retention_count = req.retention_count
    if req.upload_to_cloud is not None:
        cfg.upload_to_cloud = req.upload_to_cloud
    if req.run_verification is not None:
        cfg.run_verification = req.run_verification

    db.add(cfg)
    db.commit()
    db.refresh(cfg)

    scheduler_service.register_or_update_job(cfg)
    record_audit(
        db,
        actor="api_operator",
        action="schedule_update",
        resource_type="schedule",
        resource_id=job_id,
        outcome="success",
        details=f"enabled={cfg.enabled}, expr={cfg.cron_or_interval}, retention={cfg.retention_count}",
    )
    return {
        "job_id": cfg.job_id,
        "enabled": cfg.enabled,
        "cron_or_interval": cfg.cron_or_interval,
        "retention_count": cfg.retention_count,
        "upload_to_cloud": cfg.upload_to_cloud,
        "run_verification": cfg.run_verification,
    }


@app.post("/api/retention/run")
def run_retention_sweep(db: Session = Depends(get_db)):
    return apply_retention_policy(db, actor="api_operator")


@app.get("/api/alerts")
def list_alerts(limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.query(AlertEvent).order_by(AlertEvent.created_at.desc()).limit(limit).all()
    return {
        "items": [
            {
                "id": a.id,
                "severity": a.severity,
                "category": a.category,
                "title": a.title,
                "message": a.message,
                "acknowledged": a.acknowledged,
                "created_at": a.created_at.isoformat(),
            }
            for a in rows
        ]
    }


@app.post("/api/alerts/{alert_id}/acknowledge")
def acknowledge_alert(alert_id: int, db: Session = Depends(get_db)):
    alert = db.query(AlertEvent).filter(AlertEvent.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    alert.acknowledged = True
    db.add(alert)
    db.commit()
    return {"acknowledged": True, "id": alert_id}


@app.get("/api/audit")
def list_audit_logs(limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).all()
    return {
        "items": [
            {
                "id": row.id,
                "actor": row.actor,
                "action": row.action,
                "resource_type": row.resource_type,
                "resource_id": row.resource_id,
                "outcome": row.outcome,
                "details": row.details,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@app.get("/api/logs")
def get_logs(limit: int = Query(default=120, ge=1, le=500)):
    return {"lines": tail_log_lines(limit=limit)}


@app.get("/api/pitr/status")
def pitr_status():
    return get_pitr_status()


@app.post("/api/pitr/plan")
def pitr_plan(req: PITRPlanRequest):
    return generate_pitr_recovery_plan(req.target_time)


@app.post("/api/pitr/base-backup")
def pitr_base_backup():
    return trigger_base_backup()
