"""执行终止的纯内存契约测试。

这些测试不启动 pytest 子进程、不连接 ADB，也不修改业务数据。它们先固定取消语义，
允许在业务实现落地前保持失败，用来防止“页面显示已取消、后台仍继续执行”一类回归。
"""
from __future__ import annotations

import threading

import pytest

from backend.app.services import device_queue, run_service


def _counts() -> dict[str, int]:
    """兼容实现前后的状态集合，同时明确 cancelled 必须拥有独立计数。"""
    return {state: 0 for state in (*run_service._OUTCOMES, "cancelled")}


def test_queued_cancel_is_removed_atomically_without_breaking_fifo():
    """A 持锁时取消队首 B，C 应在 A 之后取得锁，B 永远不能进入临界区。"""
    serial = "cancel-contract-device:5555"
    entered_a = threading.Event()
    release_a = threading.Event()
    queued_b = threading.Event()
    queued_c = threading.Event()
    entered_c = threading.Event()
    cancel_b = threading.Event()
    order: list[str] = []
    errors: dict[str, BaseException] = {}

    def worker_a() -> None:
        with device_queue.acquire(serial, "A"):
            order.append("A")
            entered_a.set()
            assert release_a.wait(3), "A 未在超时前收到释放信号"

    def worker_b() -> None:
        try:
            with device_queue.acquire(
                    serial, "B", cancel_event=cancel_b,
                    on_wait=lambda _position: queued_b.set()):
                order.append("B")
        except BaseException as exc:  # 在线程内回传异常，避免 pytest 漏掉线程失败。
            errors["B"] = exc

    def worker_c() -> None:
        try:
            with device_queue.acquire(
                    serial, "C", on_wait=lambda _position: queued_c.set()):
                order.append("C")
                entered_c.set()
        except BaseException as exc:
            errors["C"] = exc

    threads = {
        "A": threading.Thread(target=worker_a),
        "B": threading.Thread(target=worker_b),
        "C": threading.Thread(target=worker_c),
    }
    try:
        threads["A"].start()
        assert entered_a.wait(1), "A 未取得设备锁"

        threads["B"].start()
        assert queued_b.wait(1), "B 未进入等待队列（acquire 必须接受 cancel_event）"
        threads["C"].start()
        assert queued_c.wait(1), "C 未排在 B 后面等待"

        cancel_b.set()
        threads["B"].join(2)
        assert not threads["B"].is_alive(), "B 收到取消信号后仍滞留在设备队列"
        assert "B" in errors, "取消等待必须以明确异常结束，不能进入临界区"
        assert "cancel" in type(errors["B"]).__name__.lower(), (
            "队列取消应抛出名称含 Cancel 的专用异常，不能伪装成普通执行错误"
        )

        release_a.set()
        assert entered_c.wait(2), "移除 B 后，C 未按 FIFO 取得设备锁"
    finally:
        cancel_b.set()
        release_a.set()
        for thread in threads.values():
            if thread.ident is not None:
                thread.join(3)

    assert errors.get("C") is None
    assert order == ["A", "C"]
    assert device_queue.snapshot().get(serial) is None


def test_cancel_unknown_job_returns_none(monkeypatch):
    monkeypatch.setattr(run_service, "_jobs", {})
    assert run_service.cancel("missing-job") is None


def test_cancel_running_job_is_idempotent(monkeypatch):
    event = threading.Event()
    job = {
        "id": "running-job",
        "status": "running",
        "logs": [],
        "_cancel_event": event,
        "cancel_requested_at": None,
    }
    monkeypatch.setattr(run_service, "_jobs", {job["id"]: job})

    first = run_service.cancel(job["id"])
    first_requested_at = job.get("cancel_requested_at")
    second = run_service.cancel(job["id"])

    assert first is not None and second is not None
    assert event.is_set()
    assert job["status"] in {"cancelling", "cancelled"}
    assert first_requested_at
    assert job.get("cancel_requested_at") == first_requested_at
    assert sum("终止" in line or "取消" in line for line in job["logs"]) == 1


@pytest.mark.parametrize(
    "terminal_status",
    ["done", "completed", "failed", "blocked", "timeout", "infrastructure_error", "cancelled"],
)
def test_cancel_does_not_mutate_terminal_job(monkeypatch, terminal_status):
    event = threading.Event()
    job = {
        "id": f"terminal-{terminal_status}",
        "status": terminal_status,
        "logs": [],
        "_cancel_event": event,
        "cancel_requested_at": None,
    }
    monkeypatch.setattr(run_service, "_jobs", {job["id"]: job})

    result = run_service.cancel(job["id"])

    assert job["status"] == terminal_status
    assert not event.is_set()
    assert job.get("cancel_requested_at") is None
    if result is not None:
        assert result.get("status") == terminal_status


def test_cancelling_rows_preserves_finished_results_and_marks_only_unfinished():
    assert "cancelled" in run_service._TERMINAL
    assert "cancelled" in run_service._OUTCOMES
    job = {
        "cells": {},
        "cell_meta": {},
        "done": 0,
        "counts": _counts(),
        "case_counts": _counts(),
        "_node_states": {},
        "pytest_nodes_completed": 0,
        "functional_cases_completed": 0,
    }

    run_service._mark(job, 0, 0, "passed", True, nodeid="tests/a.py::test_passed")
    run_service._mark(job, 1, 0, "run", False, nodeid="tests/a.py::test_running")

    # 终止收口可以遍历全部计划行；已经完成的终态必须保持不可覆盖。
    run_service._mark(
        job, 0, 0, "cancelled", True,
        nodeid="tests/a.py::test_passed", error="用户终止",
    )
    run_service._mark(
        job, 1, 0, "cancelled", True,
        nodeid="tests/a.py::test_running", error="用户终止",
    )
    run_service._mark(
        job, 2, 0, "cancelled", True,
        nodeid="tests/a.py::test_not_started", error="用户终止",
    )

    assert job["cells"] == {"0-0": "passed", "1-0": "cancelled", "2-0": "cancelled"}
    assert job["counts"]["passed"] == 1
    assert job["counts"]["cancelled"] == 2
    assert job["case_counts"]["passed"] == 1
    assert job["case_counts"]["cancelled"] == 2
    assert job["pytest_nodes_completed"] == 1
    assert job["functional_cases_completed"] == 1


def test_run_job_does_not_overwrite_cancelled_terminal_state(monkeypatch):
    counts = _counts()
    counts["cancelled"] = 2
    job = {
        "id": "already-cancelled",
        "status": "cancelled",
        "device_states": {"台架 A": {"status": "cancelled"}},
        "_targets": [],
        "_executions": {},
        "counts": counts,
        "case_counts": dict(counts),
        "pytest_nodes_total": 2,
        "pytest_nodes_completed": 0,
    }
    persisted: list[str] = []
    monkeypatch.setattr(
        run_service,
        "_persist_reports",
        lambda current_job, _rows, _elapsed: persisted.append(current_job["status"]),
    )

    run_service._run_job(job, [])

    assert job["status"] == "cancelled"
    assert persisted == ["cancelled"]
