"""执行中心活动任务发现接口的纯内存契约测试。"""
from __future__ import annotations

import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import runs
from backend.app.services import run_service


def _job(job_id: str, status: str, created_at: str, updated_at: str) -> dict:
    return {
        "id": job_id,
        "status": status,
        "task": f"任务 {job_id}",
        "script_id": None,
        "devices": [{"id": 1, "name": "台架", "serial": "192.0.2.1:5555"}],
        "created_at": created_at,
        "updated_at": updated_at,
        "done": 1,
        "total": 3,
        "_cancel_event": threading.Event(),
        "_secret": "never expose",
    }


def test_list_active_jobs_excludes_terminal_and_returns_safe_newest_first(monkeypatch):
    jobs = {
        "queued-old": _job(
            "queued-old", "queued", "2026-07-24T09:00:00.000", "2026-07-24T09:01:00.000"
        ),
        "running-new": _job(
            "running-new", "running", "2026-07-24T09:02:00.000", "2026-07-24T09:03:00.000"
        ),
        "done-newest": _job(
            "done-newest", "done", "2026-07-24T09:04:00.000", "2026-07-24T09:05:00.000"
        ),
    }
    monkeypatch.setattr(run_service, "_jobs", jobs)

    snapshots = run_service.list_active_jobs()

    assert [job["id"] for job in snapshots] == ["running-new", "queued-old"]
    assert all(not any(key.startswith("_") for key in job) for job in snapshots)
    snapshots[0]["devices"][0]["name"] = "客户端修改"
    assert jobs["running-new"]["devices"][0]["name"] == "台架"

    all_snapshots = run_service.list_active_jobs(include_terminal=True)
    assert [job["id"] for job in all_snapshots] == [
        "done-newest",
        "running-new",
        "queued-old",
    ]


def test_active_api_returns_array_and_precedes_dynamic_progress_route(monkeypatch):
    expected = [{"id": "running-job", "status": "running"}]
    monkeypatch.setattr(
        run_service,
        "list_active_jobs",
        lambda include_terminal=False: expected if not include_terminal else [],
    )

    app = FastAPI()
    app.include_router(runs.router)
    client = TestClient(app)

    response = client.get("/api/run/active")
    assert response.status_code == 200
    assert response.json() == expected
    assert client.get("/api/run/active?include_terminal=true").json() == []

    paths = [route.path for route in runs.router.routes]
    assert paths.index("/api/run/active") < paths.index("/api/run/{job_id}/progress")


def test_cancel_refreshes_updated_at(monkeypatch):
    job = _job(
        "running-job", "running", "2026-07-24T09:00:00.000", "2026-07-24T09:01:00.000"
    )
    job.update({"logs": [], "device_states": {}})
    monkeypatch.setattr(run_service, "_jobs", {job["id"]: job})
    monkeypatch.setattr(run_service, "_now_iso", lambda: "2026-07-24T09:02:00.000")

    assert run_service.cancel(job["id"]) == {"accepted": True, "status": "cancelling"}
    assert job["updated_at"] == "2026-07-24T09:02:00.000"
