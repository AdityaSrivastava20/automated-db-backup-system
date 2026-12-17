"""APScheduler job orchestration and safe backup retention policy enforcement."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.orm import Session

from backend.backup_engine import run_backup
from backend.cloud_storage import CloudStorageClient
from backend.notification import get_logger, record_alert, record_audit
from config.settings import get_settings
from database.connection import session_scope
from database.models import BackupRecord, ScheduleConfig, utcnow

logger = get_logger("backup_system.scheduler")


def seed_default_schedules(db: Session) -> list[ScheduleConfig]:
    """Ensure default hourly, daily, weekly, and monthly schedule configs exist."""
    settings = get_settings()
    defaults = [
        {
            "job_id": "hourly",
            "enabled": settings.hourly_enabled,
            "cron_or_interval": "interval:60m",
            "retention_count": settings.retention_hourly,
        },
        {
            "job_id": "daily",
            "enabled": settings.daily_enabled,
            "cron_or_interval": f"cron:{settings.daily_minute} {settings.daily_hour} * * *",
            "retention_count": settings.retention_daily,
        },
        {
            "job_id": "weekly",
            "enabled": settings.weekly_enabled,
            "cron_or_interval": "cron:0 3 * * 0",
            "retention_count": settings.retention_weekly,
        },
        {
            "job_id": "monthly",
            "enabled": settings.monthly_enabled,
            "cron_or_interval": "cron:0 4 1 * *",
            "retention_count": settings.retention_monthly,
        },
    ]
    created_or_existing: list[ScheduleConfig] = []
    for item in defaults:
        existing = db.query(ScheduleConfig).filter(ScheduleConfig.job_id == item["job_id"]).first()
        if existing:
            created_or_existing.append(existing)
        else:
            cfg = ScheduleConfig(
                job_id=item["job_id"],
                enabled=item["enabled"],
                cron_or_interval=item["cron_or_interval"],
                retention_count=item["retention_count"],
                upload_to_cloud=True,
                run_verification=True,
            )
            db.add(cfg)
            db.commit()
            db.refresh(cfg)
            created_or_existing.append(cfg)
    return created_or_existing


def parse_trigger(expr: str):
    """Parse 'interval:60m' / 'interval:30s' / 'interval:2h' or 'cron:0 2 * * *' into APScheduler trigger."""
    raw = expr.strip()
    if raw.startswith("interval:"):
        spec = raw[len("interval:"):].strip().lower()
        if spec.endswith("s"):
            return IntervalTrigger(seconds=max(5, int(spec[:-1])))
        if spec.endswith("m"):
            return IntervalTrigger(minutes=max(1, int(spec[:-1])))
        if spec.endswith("h"):
            return IntervalTrigger(hours=max(1, int(spec[:-1])))
        return IntervalTrigger(minutes=max(1, int(spec)))

    if raw.startswith("cron:"):
        parts = raw[len("cron:"):].strip().split()
        if len(parts) != 5:
            raise ValueError(f"Cron expression must have 5 fields, got: '{raw}'")
        minute, hour, day, month, day_of_week = parts
        return CronTrigger(
            minute=minute,
            hour=hour,
            day=day,
            month=month,
            day_of_week=day_of_week,
            timezone=timezone.utc,
        )

    raise ValueError(f"Unsupported schedule expression '{expr}'. Use 'interval:60m' or 'cron:0 2 * * *'.")


def apply_retention_policy(
    db: Session,
    categories: Optional[list[str]] = None,
    actor: str = "retention_scheduler",
) -> dict[str, Any]:
    """Prune expired backups per tier while protecting minimum required recovery points."""
    settings = get_settings()
    configs = {
        c.job_id: c.retention_count
        for c in db.query(ScheduleConfig).all()
    }
    tier_limits = {
        "hourly": configs.get("hourly", settings.retention_hourly),
        "daily": configs.get("daily", settings.retention_daily),
        "weekly": configs.get("weekly", settings.retention_weekly),
        "monthly": configs.get("monthly", settings.retention_monthly),
    }

    target_tiers = categories or list(tier_limits.keys())
    cloud = CloudStorageClient()

    total_valid_backups = (
        db.query(BackupRecord)
        .filter(BackupRecord.status == "success")
        .count()
    )

    deleted_ids: list[str] = []
    skipped_reasons: list[str] = []

    for tier in target_tiers:
        keep_count = max(0, int(tier_limits.get(tier, 7)))
        tier_backups = (
            db.query(BackupRecord)
            .filter(BackupRecord.category == tier, BackupRecord.status == "success")
            .order_by(BackupRecord.created_at.desc())
            .all()
        )
        if len(tier_backups) <= keep_count:
            continue

        candidates = tier_backups[keep_count:]
        for candidate in candidates:
            # Guard: always retain at least MIN_REQUIRED_BACKUPS valid recovery points overall
            if total_valid_backups <= settings.min_required_backups:
                msg = (
                    f"Retention halted for {candidate.backup_id}: "
                    f"minimum required recovery points ({settings.min_required_backups}) must remain."
                )
                skipped_reasons.append(msg)
                logger.warning(msg)
                break

            local_path = Path(candidate.local_path)
            if local_path.exists():
                local_path.unlink(missing_ok=True)

            if candidate.cloud_uploaded and candidate.s3_bucket and candidate.s3_key:
                try:
                    cloud.delete_remote_object(candidate.s3_bucket, candidate.s3_key)
                except Exception as exc:
                    skipped_reasons.append(
                        f"Failed to delete cloud object for {candidate.backup_id}: {exc}"
                    )
                    continue

            candidate.status = "deleted"
            candidate.deleted_at = utcnow()
            db.add(candidate)
            total_valid_backups -= 1
            deleted_ids.append(candidate.backup_id)

            record_audit(
                db,
                actor=actor,
                action="retention_prune",
                resource_type="backup",
                resource_id=candidate.backup_id,
                outcome="success",
                details=f"Pruned expired {tier} backup (keep={keep_count})",
            )

    db.commit()
    if deleted_ids:
        logger.info("Retention sweep pruned %d backup(s): %s", len(deleted_ids), deleted_ids)
    return {
        "deleted_count": len(deleted_ids),
        "deleted_backup_ids": deleted_ids,
        "skipped": skipped_reasons,
        "remaining_valid_backups": total_valid_backups,
    }


class BackupSchedulerService:
    """Manages APScheduler lifecycle and dynamic job rescheduling."""

    def __init__(self) -> None:
        self.scheduler = BackgroundScheduler(timezone=timezone.utc)
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        with session_scope() as db:
            configs = seed_default_schedules(db)

        settings = get_settings()
        if not settings.scheduler_enabled:
            logger.info("Scheduler disabled via SCHEDULER_ENABLED=false")
            return

        self.scheduler.start()
        self._started = True

        for cfg in configs:
            if cfg.enabled:
                self.register_or_update_job(cfg)
        logger.info("APScheduler started with %d active job(s)", len(self.scheduler.get_jobs()))

    def stop(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False
            logger.info("APScheduler stopped")

    def register_or_update_job(self, cfg: ScheduleConfig) -> None:
        if not self._started:
            return
        job_id = f"backup_{cfg.job_id}"
        existing = self.scheduler.get_job(job_id)
        if existing:
            self.scheduler.remove_job(job_id)

        if not cfg.enabled:
            return

        trigger = parse_trigger(cfg.cron_or_interval)
        job = self.scheduler.add_job(
            func=execute_scheduled_job,
            trigger=trigger,
            id=job_id,
            args=[cfg.job_id],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        with session_scope() as db:
            row = db.query(ScheduleConfig).filter(ScheduleConfig.job_id == cfg.job_id).first()
            if row and job.next_run_time:
                row.next_run_at = job.next_run_time.replace(tzinfo=None)
                db.add(row)

    def get_live_next_run(self, job_name: str) -> Optional[datetime]:
        if not self._started:
            return None
        job = self.scheduler.get_job(f"backup_{job_name}")
        if job and job.next_run_time:
            return job.next_run_time.replace(tzinfo=None)
        return None


def execute_scheduled_job(category: str) -> None:
    """Callback executed by APScheduler for a scheduled backup tier."""
    logger.info("Executing scheduled '%s' backup job", category)
    with session_scope() as db:
        cfg = db.query(ScheduleConfig).filter(ScheduleConfig.job_id == category).first()
        upload_cloud = cfg.upload_to_cloud if cfg else True
        verify = cfg.run_verification if cfg else True

        rec = run_backup(
            db=db,
            category=category,
            upload_to_cloud=upload_cloud,
            verify_after=verify,
            triggered_by=f"scheduler:{category}",
        )
        if cfg:
            cfg.last_run_at = utcnow()
            next_run = scheduler_service.get_live_next_run(category)
            if next_run:
                cfg.next_run_at = next_run
            db.add(cfg)
            db.commit()

        if rec.status == "success":
            apply_retention_policy(db, categories=[category], actor=f"scheduler:{category}")
        else:
            record_alert(
                db,
                severity="critical",
                category="backup",
                title=f"Scheduled {category} backup failed",
                message=rec.error_message or "Unknown scheduled backup error",
            )


scheduler_service = BackupSchedulerService()
