"""Logging, secret redaction, operational alerts, and audit logging."""

from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional
from urllib import request as urllib_request

from sqlalchemy.orm import Session

from config.settings import get_settings, redact_secrets
from database.models import AlertEvent, AuditLog


class SecretRedactingFormatter(logging.Formatter):
    """Logging formatter that scrubs credentials and encryption keys."""

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return redact_secrets(rendered)


def get_logger(name: str = "backup_system") -> logging.Logger:
    """Return configured logger writing to console and logs/backup_logs.log."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    settings = get_settings()
    settings.ensure_directories()
    log_file = settings.log_root / "backup_logs.log"

    logger.setLevel(logging.INFO)
    fmt = SecretRedactingFormatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(fmt)

    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    logger.propagate = False
    return logger


def record_alert(
    db: Session,
    severity: str,
    category: str,
    title: str,
    message: str,
    dispatch_webhook: bool = True,
) -> AlertEvent:
    """Persist an operational alert (never storing raw secrets) and optionally notify a webhook."""
    logger = get_logger("backup_system.alerts")
    safe_title = redact_secrets(title)
    safe_message = redact_secrets(message)

    alert = AlertEvent(
        severity=severity.lower(),
        category=category.lower(),
        title=safe_title[:255],
        message=safe_message,
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)

    log_fn = logger.error if severity.lower() == "critical" else (
        logger.warning if severity.lower() == "warning" else logger.info
    )
    log_fn("[ALERT:%s:%s] %s - %s", severity.upper(), category, safe_title, safe_message)

    if dispatch_webhook:
        _send_webhook_notification(severity, category, safe_title, safe_message)

    return alert


def _send_webhook_notification(severity: str, category: str, title: str, message: str) -> None:
    """Best-effort webhook notification when ALERT_WEBHOOK_URL is configured."""
    settings = get_settings()
    if not settings.alert_webhook_url:
        return
    try:
        payload = json.dumps(
            {
                "severity": severity,
                "category": category,
                "title": title,
                "message": message,
                "text": f"[{severity.upper()}] ({category}) {title}: {message}",
            }
        ).encode("utf-8")
        req = urllib_request.Request(
            settings.alert_webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib_request.urlopen(req, timeout=4):
            pass
    except Exception as exc:  # pragma: no cover - network best-effort
        get_logger("backup_system.alerts").warning(
            "Alert webhook delivery failed: %s", redact_secrets(str(exc))
        )


def record_audit(
    db: Session,
    actor: str,
    action: str,
    resource_type: str,
    resource_id: str,
    outcome: str,
    details: Optional[str] = None,
) -> AuditLog:
    """Record an administrative action in the immutable audit log."""
    entry = AuditLog(
        actor=actor or "operator",
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        outcome=outcome,
        details=redact_secrets(details) if details else None,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    get_logger("backup_system.audit").info(
        "AUDIT actor=%s action=%s resource=%s:%s outcome=%s",
        entry.actor,
        entry.action,
        entry.resource_type,
        entry.resource_id,
        entry.outcome,
    )
    return entry


def tail_log_lines(limit: int = 150) -> list[str]:
    """Return the latest N lines from logs/backup_logs.log."""
    settings = get_settings()
    log_path: Path = settings.log_root / "backup_logs.log"
    if not log_path.exists():
        return []
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max(1, min(limit, 1000)):]
