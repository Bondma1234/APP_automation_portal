"""Cancellation integration tests with real subprocesses and isolated SQLite."""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from backend.app import config, db
from backend.app.services import allure_service, process_supervisor, run_service, runner_common


def _wait_until(predicate, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


def _pid_is_alive(pid: int) -> bool:
    if os.name == "nt":
        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_track_pytest_event_stops_real_process_tree_and_cancels_unfinished(
        tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    test_file = bundle / "test_cancelled_run.py"
    child_pid_file = tmp_path / "long-child.pid"
    progress_file = tmp_path / "runtime-progress.jsonl"

    test_file.write_text(
        "import os, pathlib, subprocess, sys, time\n"
        "def test_completed():\n"
        "    assert True\n"
        "def test_long_running():\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "    pathlib.Path(os.environ['LONG_CHILD_PID']).write_text(str(child.pid), encoding='ascii')\n"
        "    time.sleep(60)\n",
        encoding="utf-8",
    )
    (bundle / runner_common.PLUGIN_FILENAME).write_text(
        runner_common.PROGRESS_PLUGIN, encoding="utf-8")

    monkeypatch.setattr(config, "RUN_WORK_DIR", tmp_path / "runs")
    monkeypatch.setattr(
        runner_common,
        "timeout_policy",
        lambda *_args, **_kwargs: {
            "seconds": 30,
            "source": "integration_test",
            "sample_count": 0,
            "p95_seconds_per_node": None,
        },
    )

    real_start_process = process_supervisor.start_process
    started_processes = []

    def capture_start_process(*args, **kwargs):
        proc = real_start_process(*args, **kwargs)
        started_processes.append(proc)
        return proc

    monkeypatch.setattr(process_supervisor, "start_process", capture_start_process)

    completed_node = "test_cancelled_run.py::test_completed"
    long_node = "test_cancelled_run.py::test_long_running"
    node_rows = {completed_node: [0], long_node: [1]}
    rows = [("已完成节点", "CASE-1"), ("长时节点", "CASE-2")]
    cancel_event = threading.Event()
    marks: list[dict] = []
    logs: list[str] = []
    outcome: dict = {}
    errors: list[BaseException] = []

    def mark(ci, bi, state, count_done=False, nodeid=None, error=""):
        marks.append({
            "ci": ci, "bi": bi, "state": state, "count_done": count_done,
            "nodeid": nodeid, "error": error,
        })

    env = {
        **os.environ,
        "JDO_PROGRESS": str(progress_file),
        "LONG_CHILD_PID": str(child_pid_file),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    cmd = [
        sys.executable, "-m", "pytest", test_file.name, "-q", "--color=no",
        "-o", "addopts=", "-p", "no:cacheprovider",
        "-p", runner_common.PLUGIN_FILENAME[:-3],
    ]
    job = {
        "id": "real-cancel-integration",
        "script_id": None,
        "framework": config.FRAMEWORK_MEDIA,
        "_cancel_event": cancel_event,
    }

    def run_tracker() -> None:
        try:
            outcome.update(runner_common.track_pytest(
                job, rows, "测试台架", 0, bundle, node_rows, cmd, env,
                mark, logs.append, "integration", cancel_event=cancel_event,
            ))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run_tracker, daemon=True)
    thread.start()
    try:
        assert _wait_until(
            lambda: progress_file.exists() and completed_node in progress_file.read_text(
                encoding="utf-8", errors="replace")), "首个 pytest 节点未完成"
        assert _wait_until(
            lambda: child_pid_file.exists()
            and bool(child_pid_file.read_text(encoding="ascii").strip())
        ), "长时测试未启动子进程"
        long_child_pid = int(child_pid_file.read_text(encoding="ascii"))

        cancel_event.set()
        thread.join(20)

        assert not thread.is_alive(), "track_pytest 收到 Event 后未在时限内退出"
        assert errors == []
        assert outcome["cancelled"] is True
        assert outcome["nodes_completed"] == 1
        assert outcome["node_outcomes"][completed_node]["state"] == "passed"
        assert outcome["node_outcomes"][long_node] == {
            "state": "cancelled", "error": "用户终止执行",
        }
        assert outcome["termination"]["success"] is True
        assert outcome["termination"]["root_exited"] is True
        assert _wait_until(lambda: not _pid_is_alive(long_child_pid)), (
            "pytest 退出后长时子进程仍然存活"
        )
        assert any(
            item["nodeid"] == long_node and item["state"] == "cancelled"
            for item in marks
        )
    finally:
        cancel_event.set()
        for proc in started_processes:
            if proc.poll() is None:
                process_supervisor.terminate_process_tree(proc, grace_seconds=0)
        thread.join(5)


def test_track_pytest_circuit_breaker_blocks_remaining_nodes(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    test_file = bundle / "test_baseline_breaker.py"
    progress_file = tmp_path / "breaker-progress.jsonl"
    test_file.write_text(
        "import time\n"
        "def test_baseline_failure():\n"
        "    assert False, '酷我首页恢复失败；state=known_child'\n"
        "def test_should_be_blocked():\n"
        "    time.sleep(60)\n",
        encoding="utf-8",
    )
    (bundle / runner_common.PLUGIN_FILENAME).write_text(
        runner_common.PROGRESS_PLUGIN, encoding="utf-8")
    monkeypatch.setattr(config, "RUN_WORK_DIR", tmp_path / "runs")
    monkeypatch.setattr(
        runner_common, "timeout_policy",
        lambda *_args, **_kwargs: {
            "seconds": 30, "source": "integration_test", "sample_count": 0,
            "p95_seconds_per_node": None,
        },
    )

    failed_node = "test_baseline_breaker.py::test_baseline_failure"
    blocked_node = "test_baseline_breaker.py::test_should_be_blocked"
    node_rows = {failed_node: [0], blocked_node: [1]}
    rows = [("公共基线", "CASE-1"), ("后续用例", "CASE-2")]
    marks: list[dict] = []
    env = {
        **os.environ, "JDO_PROGRESS": str(progress_file),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1",
    }
    cmd = [
        sys.executable, "-m", "pytest", test_file.name, "-q", "--color=no",
        "-o", "addopts=", "-p", "no:cacheprovider",
        "-p", runner_common.PLUGIN_FILENAME[:-3],
    ]

    result = runner_common.track_pytest(
        {"id": "breaker-integration", "framework": config.FRAMEWORK_MEDIA},
        rows, "测试台架", 0, bundle, node_rows, cmd, env,
        lambda ci, bi, state, **kw: marks.append(
            {"ci": ci, "bi": bi, "state": state, **kw}),
        lambda _message: None, "integration",
        circuit_breaker=lambda nid, outcome, error, _outcomes: (
            f"{nid} 首页基线失败" if outcome == "failed" and "酷我首页恢复失败" in error
            else ""
        ),
    )

    assert result["circuit_broken"] is True
    assert result["nodes_completed"] == 1
    assert result["node_outcomes"][failed_node]["state"] == "failed"
    assert result["node_outcomes"][blocked_node]["state"] == "blocked"
    assert "执行熔断" in result["node_outcomes"][blocked_node]["error"]
    assert result["termination"]["success"] is True
    assert any(item["state"] == "blocked" for item in marks)


@pytest.fixture()
def isolated_cancel_db(tmp_path, monkeypatch):
    data = tmp_path / "data"
    reports = tmp_path / "reports"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "jdo.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", data / "uploads")
    monkeypatch.setattr(config, "PROGRESS_DIR", data / "progress")
    monkeypatch.setattr(config, "RUN_WORK_DIR", data / "runs")
    monkeypatch.setattr(config, "ALLURE_RESULTS_DIR", reports / "allure-results")
    monkeypatch.setattr(config, "ALLURE_HTML_DIR", reports / "allure-html")
    monkeypatch.setattr(allure_service, "enqueue", lambda _report_id: None)
    db.init_db()
    return data


def test_persist_reports_stores_cancelled_count_status_and_reason(isolated_cancel_db):
    rows = [
        ("酷我·已完成", "CASE-PASS"),
        ("酷我·取消映射一", "CASE-CANCEL-1"),
        ("酷我·取消映射二", "CASE-CANCEL-2"),
    ]
    cancelled_at = "2026-07-13T15:30:00"
    cancel_reason = "用户终止执行"
    cancelled_error = "用户在执行阶段终止执行"
    job = {
        "task": "cancel-persistence-integration",
        "framework": config.FRAMEWORK_MEDIA,
        "script_id": None,
        "script_version": "v-test",
        "pytest_nodes_per_device": 2,
        "_script": {"app": "酷我音乐"},
        "_targets": [{
            "id": None,
            "name": "测试台架",
            "brand": "测试品牌",
            "serial": "cancel-test:5555",
            "mode": "real",
            "column": "测试台架",
        }],
        "cells": {"0-0": "passed", "1-0": "cancelled", "2-0": "cancelled"},
        "cell_meta": {
            "0-0": {"nodeid": "tests/test_demo.py::test_passed", "error": ""},
            "1-0": {"nodeid": "tests/test_demo.py::test_cancelled", "error": cancelled_error},
            "2-0": {"nodeid": "tests/test_demo.py::test_cancelled", "error": cancelled_error},
        },
        "_executions": {0: {
            "node_outcomes": {
                "tests/test_demo.py::test_passed": {"state": "passed", "error": ""},
                "tests/test_demo.py::test_cancelled": {
                    "state": "cancelled", "error": cancelled_error,
                },
            },
            "nodes_total": 2,
            "nodes_completed": 1,
            "timeout_seconds": 2700,
            "timeout_source": "integration_test",
            "cancelled": True,
        }},
        "device_states": {"测试台架": {"status": "cancelled"}},
        "preflight": {},
        "cancelled_at": cancelled_at,
        "cancel_reason": cancel_reason,
    }

    run_service._persist_reports(job, rows, elapsed=12.3)

    with closing(db.get_conn()) as conn:
        report = dict(conn.execute(
            "SELECT * FROM reports WHERE task=? ORDER BY id DESC LIMIT 1",
            (job["task"],),
        ).fetchone())
        details = [dict(row) for row in conn.execute(
            "SELECT case_id,result,nodeid,error FROM report_cases "
            "WHERE report_id=? ORDER BY rowid",
            (report["id"],),
        )]

    assert report["status"] == "已取消"
    # cancelled_count 是 pytest 节点口径；两条功能用例映射同一节点，只计一次。
    assert report["cancelled_count"] == 1
    assert report["cancelled_at"] == cancelled_at
    assert report["cancel_reason"] == cancel_reason
    assert report["pytest_nodes_total"] == 2
    assert report["pytest_nodes_completed"] == 1
    assert report["functional_cases_total"] == 3
    assert report["functional_cases_completed"] == 1
    assert [item["result"] for item in details] == ["passed", "cancelled", "cancelled"]
    assert details[1]["error"] == cancelled_error
    assert details[2]["error"] == cancelled_error
