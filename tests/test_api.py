"""End-to-end FastAPI endpoint tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.main import app
from tests.conftest import make_fake_pg_run


def test_api_backup_verify_metrics_schedule_and_pitr_flow(isolated_env, monkeypatch):
    monkeypatch.setattr("backend.backup_engine.subprocess.run", make_fake_pg_run())
    monkeypatch.setattr("backend.verification.subprocess.run", make_fake_pg_run())

    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        trigger = client.post(
            "/api/backups/trigger",
            json={"category": "daily", "upload_to_cloud": True, "verify_after": True},
        )
        assert trigger.status_code == 200
        bkp = trigger.json()
        assert bkp["status"] == "success"
        assert bkp["verified"] is True

        verify = client.post(f"/api/backups/{bkp['backup_id']}/verify")
        assert verify.status_code == 200
        assert verify.json()["passed"] is True

        metrics = client.get("/api/metrics")
        assert metrics.status_code == 200
        m = metrics.json()
        assert m["total_backups"] == 1
        assert m["successful_backups"] == 1

        schedules = client.get("/api/schedules")
        assert schedules.status_code == 200
        assert len(schedules.json()["items"]) == 4

        pitr = client.post("/api/pitr/plan", json={"target_time": "2026-12-17T12:00:00Z"})
        assert pitr.status_code == 200
        assert "recovery_target_time = '2026-12-17T12:00:00Z'" in pitr.json()["recovery_conf_snippet"]

        # Unauthorized delete must return 403
        bad_del = client.delete(f"/api/backups/{bkp['backup_id']}")
        assert bad_del.status_code == 403

        # Authorized delete succeeds
        good_del = client.delete(
            f"/api/backups/{bkp['backup_id']}",
            headers={"X-Admin-Token": "test-secret-token"},
        )
        assert good_del.status_code == 200
        assert good_del.json()["deleted"] is True
