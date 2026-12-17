"""Shared pytest fixtures for isolated settings, metadata DB, and pg_dump/pg_restore mocks."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from config.settings import reset_settings_cache
from database.connection import init_db, reset_engine, session_scope


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    """Configure isolated backup, log, and SQLite metadata paths for each test."""
    backup_dir = tmp_path / "backups"
    log_dir = tmp_path / "logs"
    backup_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    meta_db = log_dir / "test_metadata.db"

    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("LOG_DIR", str(log_dir))
    monkeypatch.setenv("WAL_ARCHIVE_DIR", str(backup_dir / "wal_archive"))
    monkeypatch.setenv("BASE_BACKUP_DIR", str(backup_dir / "base_backups"))
    monkeypatch.setenv("METADATA_DATABASE_URL", f"sqlite:///{meta_db.as_posix()}")
    monkeypatch.setenv("CLOUD_STORAGE_MODE", "local_mock")
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("ADMIN_AUTH_TOKEN", "test-secret-token")
    monkeypatch.setenv("PG_PASSWORD", "super-secret-pg-pass")
    monkeypatch.setenv("BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("BACKUP_ENCRYPTION_ENABLED", "false")

    reset_settings_cache()
    reset_engine()
    init_db()
    yield tmp_path
    reset_engine()
    reset_settings_cache()


@pytest.fixture()
def db_session(isolated_env):
    with session_scope() as db:
        yield db


def make_fake_pg_run(should_fail: bool = False, fail_stderr: str = "pg_dump: connection refused"):
    """Return a subprocess.run replacement simulating pg_dump and pg_restore."""

    def _fake_run(cmd, env=None, capture_output=True, text=True, timeout=600):
        exe = Path(cmd[0]).name.lower()
        if should_fail:
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr=fail_stderr)

        if "pg_dump" in exe:
            # Find output path after '-f'
            if "-f" in cmd:
                out_file = Path(cmd[cmd.index("-f") + 1])
                out_file.parent.mkdir(parents=True, exist_ok=True)
                out_file.write_bytes(b"PGDMP\x01\x0e\x00mock-custom-dump-payload-" + b"X" * 512)
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

        if "pg_restore" in exe:
            if "--list" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    returncode=0,
                    stdout="; Archive created\n1; 0 0 TABLE public employees\n2; 0 0 TABLE DATA public employees\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    return _fake_run
