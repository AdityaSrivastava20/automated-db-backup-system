"""Point-in-Time Recovery (PITR) helpers: WAL archive inspection, pg_basebackup, and recovery config."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config.settings import get_settings, redact_secrets
from database.connection import get_pg_connection


def get_pitr_status() -> dict[str, Any]:
    """Inspect WAL archive files, base backups, and live PostgreSQL archive_mode if reachable."""
    settings = get_settings()
    settings.ensure_directories()

    wal_files = sorted(
        [p for p in settings.wal_archive_root.iterdir() if p.is_file() and p.name != ".gitkeep"],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    base_backups = sorted(
        [p for p in settings.base_backup_root.iterdir() if p.is_dir()],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    pg_archive_mode = "unknown (PostgreSQL unreachable)"
    pg_wal_level = "unknown"
    pg_reachable = False
    try:
        conn = get_pg_connection(database="postgres")
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW archive_mode;")
                pg_archive_mode = cur.fetchone()[0]
                cur.execute("SHOW wal_level;")
                pg_wal_level = cur.fetchone()[0]
                pg_reachable = True
        finally:
            conn.close()
    except Exception as exc:
        pg_archive_mode = f"unreachable ({redact_secrets(str(exc))})"

    pitr_ready = pg_archive_mode == "on" and pg_wal_level in ("replica", "logical") and len(base_backups) > 0

    return {
        "pitr_ready": pitr_ready,
        "postgresql_reachable": pg_reachable,
        "archive_mode": pg_archive_mode,
        "wal_level": pg_wal_level,
        "wal_archive_dir": str(settings.wal_archive_root),
        "wal_segment_count": len(wal_files),
        "latest_wal_segment": wal_files[0].name if wal_files else None,
        "base_backup_dir": str(settings.base_backup_root),
        "base_backup_count": len(base_backups),
        "latest_base_backup": base_backups[0].name if base_backups else None,
    }


def generate_pitr_recovery_plan(target_time_iso: str) -> dict[str, Any]:
    """Generate PostgreSQL postgresql.conf WAL archiving and recovery.signal PITR plan."""
    settings = get_settings()
    wal_dir = settings.wal_archive_root.as_posix()
    base_dir = settings.base_backup_root.as_posix()

    if os.name == "nt":
        archive_cmd = f'copy "%p" "{settings.wal_archive_root}\\%f"'
        restore_cmd = f'copy "{settings.wal_archive_root}\\%f" "%p"'
    else:
        archive_cmd = f"test ! -f {wal_dir}/%f && cp %p {wal_dir}/%f"
        restore_cmd = f"cp {wal_dir}/%f %p"

    postgresql_conf_snippet = (
        "# Add to postgresql.conf on primary server to enable WAL archiving:\n"
        "wal_level = replica\n"
        "archive_mode = on\n"
        f"archive_command = '{archive_cmd}'\n"
        "archive_timeout = 300\n"
    )

    recovery_conf_snippet = (
        "# On isolated recovery instance after extracting base backup:\n"
        "# 1. Create empty file: <PGDATA>/recovery.signal\n"
        "# 2. Append to <PGDATA>/postgresql.auto.conf:\n"
        f"restore_command = '{restore_cmd}'\n"
        f"recovery_target_time = '{target_time_iso}'\n"
        "recovery_target_action = 'promote'\n"
    )

    return {
        "target_time": target_time_iso,
        "base_backup_command": (
            f"pg_basebackup -h {settings.pg_host} -p {settings.pg_port} -U {settings.pg_user} "
            f"-D {base_dir}/base_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')} -Ft -z -P -Xs"
        ),
        "postgresql_conf_snippet": postgresql_conf_snippet,
        "recovery_conf_snippet": recovery_conf_snippet,
        "note": (
            "PITR requires a physical base backup (pg_basebackup) plus archived WAL segments. "
            "Logical pg_dump backups alone cannot perform timestamp-level WAL replay."
        ),
    }


def trigger_base_backup() -> dict[str, Any]:
    """Run pg_basebackup into backups/base_backups/<timestamp>."""
    settings = get_settings()
    settings.ensure_directories()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = settings.base_backup_root / f"base_{stamp}"
    dest.mkdir(parents=True, exist_ok=True)

    pg_basebackup_bin = settings.pg_executable("pg_basebackup")
    cmd = [
        pg_basebackup_bin,
        "-h",
        settings.pg_host,
        "-p",
        str(settings.pg_port),
        "-U",
        settings.pg_user,
        "-D",
        str(dest),
        "-Ft",
        "-z",
        "-Xs",
    ]
    env = os.environ.copy()
    env["PGPASSWORD"] = settings.pg_password
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        return {
            "success": False,
            "path": str(dest),
            "error": redact_secrets(proc.stderr.strip() or "pg_basebackup failed"),
        }
    return {"success": True, "path": str(dest)}
