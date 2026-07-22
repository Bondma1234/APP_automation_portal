"""Cross-platform subprocess lifecycle helpers for test runners.

The runner owns the returned :class:`subprocess.Popen` object.  This module
only makes two guarantees:

* processes started by :func:`start_process` have an isolated process group;
* :func:`terminate_process_tree` never targets a group shared with the portal.

On Windows a CTRL_BREAK_EVENT is attempted first and ``taskkill /T /F`` is
used as the forceful fallback.  On POSIX the equivalent sequence is SIGTERM
followed by SIGKILL against the isolated process group.
"""
from __future__ import annotations

import math
import os
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from typing import IO, Any, TypedDict


class TerminationResult(TypedDict):
    """Stable, JSON-serialisable result returned by process termination."""

    pid: int
    platform: str
    success: bool
    root_exited: bool
    already_exited: bool
    graceful_signal_sent: bool
    forced: bool
    tree_scope: str
    tree_exit_confirmed: bool
    returncode: int | None
    actions: list[str]
    errors: list[str]
    duration_seconds: float


_META_ATTR = "_jdo_process_supervisor_meta"
_LOCK_ATTR = "_jdo_process_supervisor_lock"
_ATTR_GUARD = threading.Lock()


def start_process(
    cmd: Sequence[str | bytes | os.PathLike[str] | os.PathLike[bytes]],
    cwd: str | bytes | os.PathLike[str] | os.PathLike[bytes] | None,
    stdout: int | IO[Any] | None,
    env: Mapping[str, str] | None,
) -> subprocess.Popen:
    """Start *cmd* in a process group owned solely by this subprocess tree.

    ``shell=True`` is intentionally unsupported: keeping the returned PID as
    the process-group leader is what makes later tree termination precise.
    Standard error is redirected to ``stdout`` to match the existing runners.
    The caller remains responsible for closing a file object passed as stdout.
    """

    if not cmd:
        raise ValueError("cmd must not be empty")

    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdout": stdout,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
        "env": dict(env) if env is not None else None,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        tree_scope = "windows_process_group"
    else:
        kwargs["start_new_session"] = True
        tree_scope = "posix_process_group"

    proc = subprocess.Popen(list(cmd), **kwargs)
    setattr(proc, _META_ATTR, {"tree_scope": tree_scope, "group_id": proc.pid})
    setattr(proc, _LOCK_ATTR, threading.Lock())
    return proc


def terminate_process_tree(
    proc: subprocess.Popen,
    grace_seconds: float = 5,
) -> TerminationResult:
    """Stop ``proc`` and its descendants, safely and idempotently.

    Concurrent calls for the same ``Popen`` object are serialised.  A second
    call after successful termination returns ``already_exited=True`` without
    sending another signal.  ``success`` means the requested termination is
    safe to regard as complete: the root exited and the tree-directed action
    was confirmed (or the process had already exited before this call).
    Windows exposes no stdlib process-group query, so ``tree_exit_confirmed``
    records whether a group-directed action completed successfully.
    """

    grace = _normalise_grace(grace_seconds)
    lock = _termination_lock(proc)
    with lock:
        if os.name == "nt":
            return _terminate_windows(proc, grace)
        return _terminate_posix(proc, grace)


def _normalise_grace(value: float) -> float:
    try:
        grace = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("grace_seconds must be a finite non-negative number") from exc
    if not math.isfinite(grace) or grace < 0:
        raise ValueError("grace_seconds must be a finite non-negative number")
    return grace


def _termination_lock(proc: subprocess.Popen) -> threading.Lock:
    lock = getattr(proc, _LOCK_ATTR, None)
    if lock is not None:
        return lock
    # Also support a Popen created outside start_process.  The guard prevents
    # two cancellation requests from attaching different locks concurrently.
    with _ATTR_GUARD:
        lock = getattr(proc, _LOCK_ATTR, None)
        if lock is None:
            lock = threading.Lock()
            setattr(proc, _LOCK_ATTR, lock)
        return lock


def _base_result(proc: subprocess.Popen, platform: str, tree_scope: str) -> TerminationResult:
    return {
        "pid": int(proc.pid),
        "platform": platform,
        "success": False,
        "root_exited": False,
        "already_exited": False,
        "graceful_signal_sent": False,
        "forced": False,
        "tree_scope": tree_scope,
        "tree_exit_confirmed": False,
        "returncode": proc.poll(),
        "actions": [],
        "errors": [],
        "duration_seconds": 0.0,
    }


def _finish(result: TerminationResult, proc: subprocess.Popen, started: float) -> TerminationResult:
    result["returncode"] = proc.poll()
    result["root_exited"] = result["returncode"] is not None
    tree_required = result["tree_scope"] != "process_only"
    result["success"] = result["already_exited"] or (
        result["root_exited"] and (not tree_required or result["tree_exit_confirmed"])
    )
    result["duration_seconds"] = round(time.monotonic() - started, 3)
    return result


def _terminate_windows(proc: subprocess.Popen, grace: float) -> TerminationResult:
    started = time.monotonic()
    meta = getattr(proc, _META_ATTR, {})
    scope = meta.get("tree_scope", "windows_process_tree")
    result = _base_result(proc, "windows", scope)

    if proc.poll() is not None:
        result["already_exited"] = True
        return _finish(result, proc, started)
    if proc.pid == os.getpid():
        result["errors"].append("refusing to terminate the current portal process")
        return _finish(result, proc, started)

    ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
    if ctrl_break is not None:
        try:
            proc.send_signal(ctrl_break)
            result["graceful_signal_sent"] = True
            result["actions"].append("CTRL_BREAK_EVENT")
        except (OSError, ValueError) as exc:
            result["errors"].append(f"CTRL_BREAK_EVENT failed: {type(exc).__name__}: {exc}")
    else:
        result["errors"].append("CTRL_BREAK_EVENT is unavailable")

    if result["graceful_signal_sent"] and _wait_for_root(proc, grace):
        # CREATE_NEW_PROCESS_GROUP directs CTRL_BREAK_EVENT to the subprocess
        # group.  The stdlib cannot enumerate that group after the leader exits.
        result["tree_exit_confirmed"] = scope == "windows_process_group"
        return _finish(result, proc, started)

    # Do not call proc.terminate() first: killing only the leader can orphan its
    # children and make taskkill /T unable to discover the original tree.
    result["forced"] = True
    result["actions"].append("taskkill /T /F")
    taskkill_returncode: int | None = None
    try:
        completed = subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        taskkill_returncode = completed.returncode
        if completed.returncode != 0 and proc.poll() is None:
            detail = (completed.stdout + completed.stderr).decode(errors="replace").strip()
            result["errors"].append(
                f"taskkill exited with {completed.returncode}: {detail[-300:] or 'no output'}"
            )
    except (OSError, subprocess.SubprocessError) as exc:
        result["errors"].append(f"taskkill failed: {type(exc).__name__}: {exc}")

    exited = _wait_for_root(proc, 5)
    # CTRL_BREAK 与 taskkill 之间存在一个很窄的竞态：进程组刚好响应
    # CTRL_BREAK 全部退出时，taskkill 会因 PID 已不存在返回非 0。此时组定向信号
    # 已成功发送且根进程已退出，语义与在 grace 窗口最后一刻退出一致。
    result["tree_exit_confirmed"] = exited and (
        taskkill_returncode == 0 or result["graceful_signal_sent"]
    )
    return _finish(result, proc, started)


def _terminate_posix(proc: subprocess.Popen, grace: float) -> TerminationResult:
    started = time.monotonic()
    meta = getattr(proc, _META_ATTR, {})
    pgid, isolated = _safe_posix_group(proc, meta)
    scope = "posix_process_group" if isolated else "process_only"
    result = _base_result(proc, "posix", scope)

    # If the leader exited before this call, its old PGID may already have been
    # reused.  Treat it as idempotently complete instead of signalling a stale
    # numeric group identifier.
    if proc.poll() is not None:
        result["already_exited"] = True
        return _finish(result, proc, started)
    if proc.pid == os.getpid():
        result["errors"].append("refusing to terminate the current portal process")
        return _finish(result, proc, started)

    if isolated and pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
            result["graceful_signal_sent"] = True
            result["actions"].append("SIGTERM process group")
        except ProcessLookupError:
            result["already_exited"] = True
            result["tree_exit_confirmed"] = True
            return _finish(result, proc, started)
        except (OSError, ValueError) as exc:
            result["errors"].append(f"SIGTERM killpg failed: {type(exc).__name__}: {exc}")

        if result["graceful_signal_sent"] and _wait_for_group_exit(pgid, grace, proc):
            _reap_root(proc)
            result["tree_exit_confirmed"] = True
            return _finish(result, proc, started)

        result["forced"] = True
        result["actions"].append("SIGKILL process group")
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except (OSError, ValueError) as exc:
            result["errors"].append(f"SIGKILL killpg failed: {type(exc).__name__}: {exc}")
        result["tree_exit_confirmed"] = _wait_for_group_exit(pgid, 5, proc)
        _reap_root(proc)
        return _finish(result, proc, started)

    # An externally-created Popen may share the portal's process group.  A
    # killpg in that situation could terminate uvicorn itself, so degrade to
    # root-only termination and say so explicitly in the result.
    result["errors"].append("process does not own an isolated group; terminating root only")
    try:
        proc.terminate()
        result["graceful_signal_sent"] = True
        result["actions"].append("SIGTERM root process")
    except (OSError, ValueError) as exc:
        result["errors"].append(f"terminate failed: {type(exc).__name__}: {exc}")
    if not _wait_for_root(proc, grace):
        result["forced"] = True
        result["actions"].append("SIGKILL root process")
        try:
            proc.kill()
        except (OSError, ValueError) as exc:
            result["errors"].append(f"kill failed: {type(exc).__name__}: {exc}")
        _wait_for_root(proc, 5)
    return _finish(result, proc, started)


def _safe_posix_group(proc: subprocess.Popen, meta: Mapping[str, Any]) -> tuple[int | None, bool]:
    if meta.get("tree_scope") == "posix_process_group" and meta.get("group_id") == proc.pid:
        return int(proc.pid), True
    try:
        pgid = os.getpgid(proc.pid)
    except (OSError, ProcessLookupError):
        return None, False
    # A session/group leader has PGID == PID.  Never target our own group.
    return (pgid, pgid == proc.pid and pgid != os.getpgrp())


def _wait_for_root(proc: subprocess.Popen, timeout: float) -> bool:
    try:
        proc.wait(timeout=max(0.0, timeout))
        return True
    except subprocess.TimeoutExpired:
        return proc.poll() is not None


def _reap_root(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def _wait_for_group_exit(
    pgid: int,
    timeout: float,
    proc: subprocess.Popen | None = None,
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        # poll() also reaps the supervised leader.  Without this, an exited
        # leader can remain a zombie and make killpg(..., 0) look alive until
        # the full grace period expires.
        if proc is not None:
            proc.poll()
        if not _process_group_exists(pgid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def _process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # It exists even though the current user cannot signal it.
        return True


__all__ = ["TerminationResult", "start_process", "terminate_process_tree"]
