"""执行链的纯后端契约测试；不连接真实设备。"""
from __future__ import annotations

from contextlib import closing
import subprocess
import sys
import threading
import time
import uuid

import pytest

from backend.app import config, db
from backend.app.services import (
    device_queue,
    media_runner,
    preflight_service,
    resource_service,
    run_service,
    runner_common,
)


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "jdo.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", data / "uploads")
    monkeypatch.setattr(config, "PROGRESS_DIR", data / "progress")
    monkeypatch.setattr(config, "RUN_WORK_DIR", data / "runs")
    db.init_db()
    return data


def test_device_id_resolves_database_serial_without_brand_map(isolated_db):
    device_id = resource_service.create_device(
        "契约测试设备", "奥迪", "R58M-CONTRACT-001")["id"]
    target = run_service._device_targets([device_id])[0]
    assert target["id"] == device_id
    assert target["serial"] == "R58M-CONTRACT-001"
    assert not hasattr(config, "REAL_DEVICE_MAP")


@pytest.mark.parametrize("serial", ["PORSCHE-CAYENNE-002", "192.0.2.99:5555"])
def test_placeholder_serial_is_rejected(isolated_db, serial):
    with closing(db.get_conn()) as conn:
        device_id = conn.execute(
            "INSERT INTO devices(name,brand,udid) VALUES(?,?,?)",
            ("旧占位设备", "保时捷", serial),
        ).lastrowid
        conn.commit()
    with pytest.raises(ValueError, match="真实 adb serial"):
        resource_service.get_devices([device_id])


def test_node_and_functional_case_counts_are_separate():
    job = {
        "cells": {}, "cell_meta": {}, "done": 0,
        "counts": {state: 0 for state in run_service._OUTCOMES},
        "case_counts": {state: 0 for state in run_service._OUTCOMES},
        "_node_states": {}, "pytest_nodes_completed": 0,
        "functional_cases_completed": 0,
    }
    run_service._mark(job, 0, 0, "passed", True, nodeid="tests/a.py::test_a")
    run_service._mark(job, 1, 0, "passed", True, nodeid="tests/a.py::test_a")
    assert job["counts"]["passed"] == 1       # 一个 pytest node
    assert job["case_counts"]["passed"] == 2  # 映射两条功能用例
    assert job["pytest_nodes_completed"] == 1
    assert job["functional_cases_completed"] == 2


def test_timeout_policy_uses_history_p95(isolated_db):
    with closing(db.get_conn()) as conn:
        for duration in ("10m", "12m", "15m"):
            conn.execute(
                "INSERT INTO reports(task,app,brand,pass,total,dur,status,time,trigger_type,"
                "script_id,framework,pytest_nodes_completed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("t", "酷我音乐", "奥迪", 10, 10, duration, "通过", "2026-07-13 12:00",
                 "手动", 12, config.FRAMEWORK_MEDIA, 10))
        conn.commit()
    policy = runner_common.timeout_policy(33, 12, config.FRAMEWORK_MEDIA)
    assert policy["source"] == "historical_p95_per_node"
    assert policy["sample_count"] == 3
    assert policy["p95_seconds_per_node"] == 90.0
    assert 2700 <= policy["seconds"] <= 14400


def test_blocked_and_not_run_are_not_failures():
    assert run_service._report_status({
        "passed": 0, "failed": 0, "skipped": 0, "xfailed": 0, "timeout": 0,
        "blocked": 33, "not_run": 0, "infrastructure_error": 0}) == "阻塞"
    assert run_service._report_status({
        "passed": 0, "failed": 0, "skipped": 0, "xfailed": 0, "timeout": 0,
        "blocked": 0, "not_run": 33, "infrastructure_error": 0}) == "未完成"


def test_media_home_preflight_rejects_initializing_screen():
    runtime = {
        "home_token_groups": [["tabLayout"], ["recyclerView"]],
        "home_forbidden_tokens": ["initScreenProgressBar"],
    }
    loading = (
        '<hierarchy><node resource-id="com.jidouauto.media:id/tabLayout" />'
        '<node resource-id="com.jidouauto.media:id/initScreenProgressBar" /></hierarchy>'
    )
    home = (
        '<hierarchy><node resource-id="com.jidouauto.media:id/tabLayout" />'
        '<node resource-id="com.jidouauto.media:id/recyclerView" /></hierarchy>'
    )

    loading_ok, loading_detail = preflight_service._home_markers_match(loading, runtime)
    home_ok, home_detail = preflight_service._home_markers_match(home, runtime)

    assert not loading_ok
    assert "recyclerView" in loading_detail and "initScreenProgressBar" in loading_detail
    assert home_ok and home_detail == "关键控件完整"


def test_same_serial_is_strict_fifo():
    """B、C 确认入队后才释放 A，消除线程调度对 FIFO 断言的影响。"""
    serial = "192.0.2.89:5555"
    entered = {token: threading.Event() for token in "ABC"}
    queued = {token: threading.Event() for token in "BC"}
    release_a = threading.Event()
    order: list[str] = []

    def worker(token: str):
        on_wait = ((lambda _position: queued[token].set()) if token in queued else None)
        with device_queue.acquire(serial, token, on_wait=on_wait):
            order.append(token)
            entered[token].set()
            if token == "A":
                assert release_a.wait(3), "A 未在超时前收到释放信号"

    threads = {token: threading.Thread(target=worker, args=(token,)) for token in "ABC"}
    threads["A"].start()
    assert entered["A"].wait(1), "A 未取得设备锁"
    threads["B"].start()
    assert queued["B"].wait(1), "B 未进入等待队列"
    threads["C"].start()
    assert queued["C"].wait(1), "C 未进入等待队列"

    assert not entered["B"].is_set() and not entered["C"].is_set()
    release_a.set()
    for thread in threads.values():
        thread.join(3)
        assert not thread.is_alive(), "设备队列线程未正常退出"

    assert order == ["A", "B", "C"]
    assert device_queue.snapshot().get(serial) is None


def test_different_serials_can_run_in_parallel():
    serials = ("192.0.2.89:5555", "192.0.2.32:5555")
    entered = {serial: threading.Event() for serial in serials}
    release = threading.Event()

    def worker(serial: str):
        with device_queue.acquire(serial, serial):
            entered[serial].set()
            assert release.wait(3), f"{serial} 未在超时前收到释放信号"

    threads = [threading.Thread(target=worker, args=(serial,)) for serial in serials]
    for thread in threads:
        thread.start()

    # 在释放任一锁之前，两台不同 serial 都必须已经进入各自临界区。
    assert all(event.wait(1) for event in entered.values())
    snapshot = device_queue.snapshot()
    assert all(snapshot.get(serial) == "running" for serial in serials)

    release.set()
    for thread in threads:
        thread.join(3)
        assert not thread.is_alive(), "并行设备线程未正常退出"
    assert all(device_queue.snapshot().get(serial) is None for serial in serials)


def test_same_serial_is_exclusive_across_processes(tmp_path):
    """不同平台端口对应不同 Python 进程，也必须共享同一把 serial 锁。"""
    serial = f"cross-process-{uuid.uuid4().hex}:5555"
    marker = tmp_path / "child-entered.txt"
    child_code = (
        "import pathlib, sys\n"
        "from backend.app.services import device_queue\n"
        "with device_queue.acquire(sys.argv[1], 'child'):\n"
        "    pathlib.Path(sys.argv[2]).write_text('entered', encoding='utf-8')\n"
    )
    child = None
    try:
        with device_queue.acquire(serial, "parent"):
            child = subprocess.Popen(
                [sys.executable, "-c", child_code, serial, str(marker)],
                cwd=str(config.BASE_DIR.parent), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(0.6)
            assert child.poll() is None, child.communicate(timeout=1)
            assert not marker.exists(), "子进程越过主进程持有的 serial 锁"
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, f"stdout={stdout}\nstderr={stderr}"
        assert marker.read_text(encoding="utf-8") == "entered"
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_media_execution_order_runs_smoke_before_regular_and_stateful():
    node_rows = {
        "tests/kuwo/test_kuwo_driving_mode.py::test_driving_mode": [0],
        "tests/kuwo/test_kuwo_search.py::test_search": [1],
        "tests/kuwo/test_smoke.py::test_launch_kuwo_home": [2],
        "tests/kuwo/test_smoke.py::test_other_smoke": [3],
        "tests/kuwo/test_kuwo_stateful_pages.py::test_stateful": [4],
    }

    ordered = list(media_runner._order_node_rows(node_rows))

    assert ordered == [
        "tests/kuwo/test_smoke.py::test_launch_kuwo_home",
        "tests/kuwo/test_smoke.py::test_other_smoke",
        "tests/kuwo/test_kuwo_search.py::test_search",
        "tests/kuwo/test_kuwo_driving_mode.py::test_driving_mode",
        "tests/kuwo/test_kuwo_stateful_pages.py::test_stateful",
    ]


def test_media_baseline_circuit_breaker_is_specific_to_home_recovery():
    reason = media_runner._baseline_circuit_breaker(
        "tests/kuwo/test_demo.py::test_demo", "failed",
        "kuwo_home_page.py: 酷我首页恢复失败；state=known_child", {})
    assert "BLOCKED" in reason
    assert media_runner._baseline_circuit_breaker(
        "tests/kuwo/test_demo.py::test_demo", "failed", "普通业务断言失败", {}) == ""
