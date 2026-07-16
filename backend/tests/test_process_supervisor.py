"""Process supervisor tests use only local, disposable Python subprocesses."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.app.services.process_supervisor import start_process, terminate_process_tree


def _wait_until(predicate, timeout: float = 5) -> bool:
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


def _spawn_sleeping_tree(tmp_path: Path):
    child_pid_file = tmp_path / "child.pid"
    script = tmp_path / "spawn_tree.py"
    script.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding='ascii')\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    log_path = tmp_path / "process.log"
    log = log_path.open("wb")
    proc = start_process(
        [sys.executable, str(script), str(child_pid_file)],
        cwd=tmp_path,
        stdout=log,
        env=os.environ,
    )
    assert _wait_until(
        lambda: child_pid_file.exists()
        and bool(child_pid_file.read_text(encoding="ascii").strip())
    ), "child process did not start"
    return proc, int(child_pid_file.read_text(encoding="ascii")), log


def test_terminate_process_tree_stops_parent_and_child(tmp_path):
    proc, child_pid, log = _spawn_sleeping_tree(tmp_path)
    try:
        result = terminate_process_tree(proc, grace_seconds=0.2)
        assert result["success"] is True
        assert result["pid"] == proc.pid
        assert result["tree_scope"].endswith("process_group")
        assert result["actions"]
        assert _wait_until(lambda: not _pid_is_alive(child_pid))
    finally:
        terminate_process_tree(proc, grace_seconds=0)
        log.close()


def test_termination_is_idempotent(tmp_path):
    log = (tmp_path / "process.log").open("wb")
    proc = start_process(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        cwd=tmp_path,
        stdout=log,
        env=os.environ,
    )
    try:
        first = terminate_process_tree(proc, grace_seconds=0.1)
        second = terminate_process_tree(proc, grace_seconds=0.1)
        assert first["success"] is True
        assert second["success"] is True
        assert second["already_exited"] is True
        assert second["forced"] is False
        assert second["actions"] == []
    finally:
        terminate_process_tree(proc, grace_seconds=0)
        log.close()


@pytest.mark.parametrize("grace", [-1, float("nan"), float("inf")])
def test_invalid_grace_is_rejected(grace):
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=5)
    with pytest.raises(ValueError, match="grace_seconds"):
        terminate_process_tree(proc, grace_seconds=grace)
