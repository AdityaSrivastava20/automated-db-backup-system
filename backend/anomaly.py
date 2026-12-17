"""Rule-based and statistical anomaly detection for backup health monitoring.

Per design policy, anomaly alerts are strictly observational: they never
automatically delete backups or trigger unsafe production restores.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import Session

from backend.notification import record_alert
from database.models import BackupRecord


@dataclass
class AnomalyResult:
    """Result of evaluating a backup record against historical baselines."""

    flagged: bool
    reason: Optional[str] = None


def evaluate_backup_anomaly(db: Session, current: BackupRecord) -> AnomalyResult:
    """Check current backup size, duration, and recent failure streak against history."""
    reasons: list[str] = []

    # Check consecutive failure streak first
    recent = (
        db.query(BackupRecord)
        .filter(BackupRecord.database_name == current.database_name, BackupRecord.id != current.id)
        .order_by(BackupRecord.created_at.desc())
        .limit(5)
        .all()
    )
    if current.status == "failed":
        consecutive_failures = 1
        for rec in recent:
            if rec.status == "failed":
                consecutive_failures += 1
            else:
                break
        if consecutive_failures >= 2:
            reasons.append(f"Repeated backup failure streak ({consecutive_failures} consecutive failures)")

    # Need >= 3 successful historical backups for statistical baseline
    history = (
        db.query(BackupRecord)
        .filter(
            BackupRecord.database_name == current.database_name,
            BackupRecord.status == "success",
            BackupRecord.id != current.id,
        )
        .order_by(BackupRecord.created_at.desc())
        .limit(20)
        .all()
    )

    if current.status == "success" and len(history) >= 3:
        sizes = [float(b.file_size_bytes) for b in history if b.file_size_bytes > 0]
        durations = [float(b.duration_seconds) for b in history if b.duration_seconds >= 0]

        if sizes:
            mean_size = statistics.mean(sizes)
            if mean_size > 0:
                ratio = current.file_size_bytes / mean_size
                if ratio < 0.5 or ratio > 2.0:
                    reasons.append(
                        f"Unexpected backup size ({current.file_size_bytes}B vs baseline mean {int(mean_size)}B)"
                    )
                elif len(sizes) >= 4:
                    stdev_size = statistics.pstdev(sizes)
                    if stdev_size > 0 and abs(current.file_size_bytes - mean_size) > 3.0 * stdev_size:
                        reasons.append("Backup size exceeds 3-sigma historical threshold")

        if durations and len(durations) >= 3:
            mean_dur = statistics.mean(durations)
            stdev_dur = statistics.pstdev(durations)
            if mean_dur > 1.0 and current.duration_seconds > max(mean_dur * 3.0, mean_dur + 3.0 * stdev_dur):
                reasons.append(
                    f"Unusual backup duration ({current.duration_seconds:.2f}s vs baseline {mean_dur:.2f}s)"
                )

    if not reasons:
        return AnomalyResult(flagged=False, reason=None)

    summary = "; ".join(reasons)
    current.anomaly_flagged = True
    current.anomaly_reason = summary
    db.add(current)
    db.commit()

    record_alert(
        db,
        severity="warning",
        category="anomaly",
        title=f"Backup anomaly detected for {current.backup_id}",
        message=summary,
    )
    return AnomalyResult(flagged=True, reason=summary)
