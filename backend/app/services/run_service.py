"""执行引擎：真实设备选择、预检、设备互斥、隔离运行与可追溯报告。"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .. import config, db
from . import (device_queue, media_runner, preflight_service, process_supervisor,
               resource_service, runner_common, task_service, zcode_runner)

_ADAPTERS = {config.FRAMEWORK_MEDIA: media_runner, config.FRAMEWORK_ZCODE: zcode_runner}
_FW_NAME = {config.FRAMEWORK_MEDIA: "Media_automation", config.FRAMEWORK_ZCODE: "Zcode(u2)",
            config.FRAMEWORK_JDO: "framework"}
_TERMINAL = {"passed", "failed", "skipped", "xfailed", "timeout", "blocked",
             "not_run", "infrastructure_error", "cancelled"}
_SUCCESS = {"passed", "skipped", "xfailed"}
_OUTCOMES = ("passed", "failed", "skipped", "xfailed", "timeout", "blocked",
             "not_run", "infrastructure_error", "cancelled")
_JOB_TERMINAL = {"done", "completed", "failed", "blocked", "timeout",
                 "infrastructure_error", "cancelled"}
_jobs: dict[str, dict] = {}
_lock = threading.RLock()
_STEP_SECONDS = 0.23
_FALLBACK_ROWS = [
    ("酷我·播放", "KW-PLAY-001"), ("酷我·搜索", "KW-SRCH-002"),
    ("喜马·播放", "XM-PLAY-001"), ("爱奇艺·播放", "IQ-PLAY-001"),
    ("会议·入会", "MEET-JOIN-001"),
]


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _touch(job: dict) -> None:
    job["updated_at"] = _now_iso()


def _public_snapshot(job: dict) -> dict:
    return copy.deepcopy({k: v for k, v in job.items() if not k.startswith("_")})


def device_runtime_states() -> dict[str, str]:
    return device_queue.snapshot()


def plan_rows(task_name: str) -> list:
    task = task_service.get_task(task_name)
    rows = []
    if task:
        apps = json.loads(task["apps_json"])
        scope = task.get("scope") or "全部用例"
        with closing(db.get_conn()) as conn:
            for app in apps:
                query = ("SELECT DISTINCT c.id,c.module,c.priority FROM cases c "
                         "JOIN script_case sc ON sc.case_id=c.id WHERE c.app=? ORDER BY c.rowid")
                for row in conn.execute(query, (app,)):
                    if scope == "仅 P0" and row["priority"] != "P0":
                        continue
                    if scope == "仅 P1" and row["priority"] != "P1":
                        continue
                    rows.append((f"{config.APP_SHORT.get(app, app)}·{row['module']}", row["id"]))
    return rows or list(_FALLBACK_ROWS)


def _collect_available(case_ids: list[str]) -> set[str]:
    config.PROGRESS_DIR.mkdir(parents=True, exist_ok=True)
    output = config.PROGRESS_DIR / f"collect_{uuid.uuid4().hex[:8]}.jsonl"
    try:
        subprocess.run(
            [sys.executable, "-m", "pytest", "testcases", "-q", "--collect-only", "--color=no",
             "--jdo-cases", ",".join(case_ids), "--jdo-progress", str(output),
             "-p", "no:cacheprovider"], cwd=str(config.FRAMEWORK_DIR), capture_output=True,
            timeout=config.COLLECT_TIMEOUT)
        return set(json.loads(output.read_text(encoding="utf-8").strip()).get("collected", []))
    except Exception:
        return set()
    finally:
        output.unlink(missing_ok=True)


def _resolve_execution(rows: list):
    case_ids = [cid for _, cid in rows]
    if not case_ids:
        return config.FRAMEWORK_JDO, None
    placeholders = ",".join("?" for _ in case_ids)
    with closing(db.get_conn()) as conn:
        row = conn.execute(
            f"SELECT s.id,s.name,s.app,s.version,s.framework,s.file_path,COUNT(*) n "
            f"FROM script_case sc JOIN scripts s ON s.id=sc.script_id "
            f"WHERE sc.case_id IN ({placeholders}) GROUP BY s.id ORDER BY n DESC LIMIT 1",
            case_ids).fetchone()
    if row and row["framework"] in _ADAPTERS:
        return row["framework"], dict(row)
    return config.FRAMEWORK_JDO, dict(row) if row else None


def plan_rows_for_script(script_id: int):
    with closing(db.get_conn()) as conn:
        script_row = conn.execute(
            "SELECT id,name,app,version,framework,file_path,active_version_id FROM scripts WHERE id=?",
            (script_id,)).fetchone()
        if not script_row:
            raise ValueError("脚本不存在")
        script = dict(script_row)
        rows = []
        for row in conn.execute(
                "SELECT sc.case_id,c.module FROM script_case sc LEFT JOIN cases c ON c.id=sc.case_id "
                "WHERE sc.script_id=? ORDER BY sc.rowid", (script_id,)):
            short = config.APP_SHORT.get(script["app"], script["app"])
            rows.append((f"{short}·{row['module'] or row['case_id']}", row["case_id"]))
    framework = script["framework"] if script["framework"] in _ADAPTERS else config.FRAMEWORK_JDO
    return rows, framework, script


def _columns(targets: list[dict]) -> None:
    used: set[str] = set()
    for target in targets:
        base = target.get("name") or target.get("brand") or target.get("serial") or "设备"
        column, suffix = base, 2
        while column in used:
            column, suffix = f"{base} #{suffix}", suffix + 1
        target["column"] = column
        used.add(column)


def _device_targets(device_ids: list[int]) -> list[dict]:
    targets = []
    for row in resource_service.get_devices(device_ids):
        targets.append({"id": row["id"], "name": row["name"], "brand": row["brand"],
                        "serial": row["udid"], "expected_locale": row.get("expected_locale"),
                        "mode": "real", "legacy": False})
    _columns(targets)
    return targets


def _legacy_targets(brands: list[str]) -> list[dict]:
    """旧 brands 客户端兼容：仅在该品牌恰有一台已配置设备时解析，绝不硬编码地址。"""
    devices = resource_service.list_devices()
    targets = []
    for brand in brands:
        matches = [d for d in devices if d["brand"] == brand and d["configured"]]
        if len(matches) != 1:
            reason = "没有已配置设备" if not matches else "存在多台设备"
            raise ValueError(f"{brand}{reason}，请使用 device_ids 明确选择真实台架")
        row = matches[0]
        targets.append({"id": row["id"], "name": row["name"], "brand": brand,
                        "serial": row["udid"], "expected_locale": row.get("expected_locale"),
                        "mode": "real", "legacy": True})
    _columns(targets)
    return targets


def _generic_runtime(script: dict | None) -> dict:
    if not script or not script.get("app"):
        return {"package": "", "home_tokens": []}
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM apps WHERE name=?", (script["app"],)).fetchone()
    if not row:
        return {"package": "", "home_tokens": []}
    app = dict(row)
    activity = app.get("activity") or ""
    component = f"{app['package']}/{activity}" if activity and activity != "—" else ""
    return {"package": app["package"], "component": component,
            "expected_version": app.get("version") if app.get("version") != "—" else "",
            "home_tokens": [], "account_required": False}


def _launch(rows: list, framework: str, script: dict | None, brands: list[str],
            device_ids: list[int], source: dict) -> str:
    if not device_ids and not brands:
        raise ValueError("请至少选择一台设备")
    targets = _device_targets(device_ids) if device_ids else _legacy_targets(brands)
    job_id = uuid.uuid4().hex[:12]
    adapter = _ADAPTERS.get(framework)
    collect_bundle = None
    if adapter:
        if not script or not script.get("file_path"):
            raise ValueError("当前自动化资产没有可执行原件")
        collect_bundle = adapter.prepare_bundle(script["id"], script["file_path"],
                                                run_key=f"{job_id}_collect")
        node_rows = adapter.build_node_rows(collect_bundle, rows)
        runtime = adapter.runtime_metadata(collect_bundle, list(node_rows))
    else:
        available = _collect_available([cid for _, cid in rows]) if any(
            t["mode"] == "real" for t in targets) else {cid for _, cid in rows}
        node_rows = {cid: [i] for i, (_, cid) in enumerate(rows) if cid in available}
        runtime = _generic_runtime(script)

    logs = [f"› 预收集完成 · {_FW_NAME.get(framework, framework)}："
            f"{len(node_rows)} 个 pytest 节点映射 {sum(len(v) for v in node_rows.values())} 条功能用例"]
    for target in targets:
        if target["mode"] == "real":
            logs.append(f"› 已选择 {target['name']} ({target['serial']})，等待环境预检")
        else:
            logs.append(f"› {target['brand']} 未登记真机（旧客户端兼容演示模式）")
    now = _now_iso()
    job = {
        "id": job_id, "task": source.get("task") or source.get("script", ""),
        "created_at": now, "updated_at": now,
        "brands": [t["column"] for t in targets], "devices": [
            {"id": t["id"], "name": t["name"], "brand": t["brand"],
             "serial": t["serial"], "column": t["column"], "mode": t["mode"]}
            for t in targets],
        "rows": [r[0] for r in rows], "case_ids": [r[1] for r in rows],
        "cells": {}, "cell_meta": {}, "done": 0, "total": len(rows) * len(targets),
        "status": "queued" if any(t["mode"] == "real" for t in targets) else "running",
        "logs": logs, "summary": "", "framework": framework,
        "script_id": script.get("id") if script else None,
        "script_version": script.get("version") if script else None,
        "pytest_nodes_per_device": len(node_rows),
        "functional_cases_per_device": len(rows),
        "pytest_nodes_total": len(node_rows) * len(targets),
        "functional_cases_total": len(rows) * len(targets),
        "pytest_nodes_completed": 0, "functional_cases_completed": 0,
        "counts": {state: 0 for state in _OUTCOMES},
        "case_counts": {state: 0 for state in _OUTCOMES},
        "device_states": {t["column"]: {"status": "queued" if t["mode"] == "real" else "running"}
                          for t in targets},
        "preflight": {},
        "cancel_requested_at": None, "cancelled_at": None,
        "cancel_reason": None,
        "_targets": targets, "_script": script, "_runtime": runtime,
        "_node_rows": node_rows, "_collect_bundle": collect_bundle,
        "_executions": {}, "_node_states": {}, "_source": source,
        "_cancel_event": threading.Event(), "_threads": [],
    }
    with _lock:
        _jobs[job_id] = job
    threading.Thread(target=_run_job, args=(job, rows), daemon=True,
                     name=f"jdo-job-{job_id}").start()
    return job_id


def start(task_name: str, brands: list[str] | None = None,
          device_ids: list[int] | None = None) -> str:
    rows = plan_rows(task_name)
    framework, script = _resolve_execution(rows)
    return _launch(rows, framework, script, brands or [], device_ids or [], {"task": task_name})


def start_script(script_id: int, brands: list[str] | None = None,
                 device_ids: list[int] | None = None) -> str:
    rows, framework, script = plan_rows_for_script(script_id)
    return _launch(rows, framework, script, brands or [], device_ids or [], {"script": script["name"]})


def get_progress(job_id: str):
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        return _public_snapshot(job)


def list_active_jobs(include_terminal: bool = False) -> list[dict]:
    """返回可恢复的公开 job 快照；默认不包含已经结束的任务。"""
    with _lock:
        snapshots = [
            _public_snapshot(job)
            for job in _jobs.values()
            if include_terminal or job.get("status") not in _JOB_TERMINAL
        ]
    return sorted(
        snapshots,
        key=lambda job: (
            job.get("updated_at") or "",
            job.get("created_at") or "",
            job.get("id") or "",
        ),
        reverse=True,
    )


def cancel(job_id: str):
    """请求终止整个 job；幂等且不改写已经结束的 job。"""
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        if job.get("status") in _JOB_TERMINAL:
            return {"accepted": False, "status": job["status"]}
        event = job.get("_cancel_event")
        if event is None:
            event = job["_cancel_event"] = threading.Event()
        if event.is_set():
            return {"accepted": False, "status": job.get("status", "cancelling")}

        requested_at = datetime.now().isoformat(timespec="seconds")
        job["cancel_requested_at"] = requested_at
        job["cancel_reason"] = "用户终止执行"
        job["status"] = "cancelling"
        job["logs"].append("⚠ 已收到终止请求，正在停止执行进程并保留已完成结果")
        for column, state in job.get("device_states", {}).items():
            if state.get("status") not in _JOB_TERMINAL | {"completed"}:
                job["device_states"][column] = {**state, "status": "cancelling"}
        _touch(job)
        event.set()
        return {"accepted": True, "status": "cancelling"}


def _set_device_state(job: dict, target: dict, status: str, **extra) -> None:
    with _lock:
        if (job.get("_cancel_event") is not None and job["_cancel_event"].is_set()
                and status not in _JOB_TERMINAL | {"completed", "cancelling"}):
            status = "cancelling"
        job["device_states"][target["column"]] = {"status": status, **extra}
        active = [v["status"] for v in job["device_states"].values()]
        if job.get("_cancel_event") is not None and job["_cancel_event"].is_set():
            if job.get("status") not in _JOB_TERMINAL:
                job["status"] = "cancelling"
        elif status in {"preflight", "running"}:
            job["status"] = status
        elif status == "queued" and not any(s in {"preflight", "running"} for s in active):
            job["status"] = "queued"
        _touch(job)


def _mark(job: dict, ci: int, bi: int, state: str, count_done: bool = False,
          nodeid: str | None = None, error: str = "") -> None:
    key = f"{ci}-{bi}"
    with _lock:
        old = job["cells"].get(key)
        if old in _TERMINAL and state in _TERMINAL:
            return
        job["cells"][key] = state
        if nodeid or error:
            job["cell_meta"][key] = {"nodeid": nodeid, "error": error}
        if nodeid and state in _TERMINAL:
            node_key = f"{bi}:{nodeid}"
            if node_key not in job["_node_states"]:
                job["_node_states"][node_key] = state
                job["counts"][state] += 1
                if state in {"passed", "failed", "skipped", "xfailed"}:
                    job["pytest_nodes_completed"] += 1
        if count_done and state in _TERMINAL and old not in _TERMINAL:
            job["done"] += 1
            job["case_counts"][state] += 1
            job["functional_cases_completed"] = sum(job["case_counts"][s]
                                                     for s in ("passed", "failed", "skipped", "xfailed"))
        _touch(job)


def _record_execution(job: dict, bi: int, result: dict) -> None:
    """一次设备执行只按唯一 nodeid 聚合 pytest 口径；功能行口径由 _mark 单独维护。"""
    with _lock:
        if bi in job["_executions"]:
            return
        job["_executions"][bi] = result
        for nodeid, outcome in (result.get("node_outcomes") or {}).items():
            state = outcome.get("state", "infrastructure_error")
            if state not in job["counts"]:
                state = "infrastructure_error"
            node_key = f"{bi}:{nodeid}"
            if node_key not in job["_node_states"]:
                job["_node_states"][node_key] = state
                job["counts"][state] += 1
                if state in {"passed", "failed", "skipped", "xfailed"}:
                    job["pytest_nodes_completed"] += 1
        _touch(job)


def _mark_for(job: dict):
    return lambda ci, bi, state, count_done=False, nodeid=None, error="": _mark(
        job, ci, bi, state, count_done, nodeid, error)


def _log_for(job: dict):
    def add_log(text: str):
        with _lock:
            job["logs"].append(text)
            _touch(job)
    return add_log


def _run_job(job: dict, rows: list) -> None:
    started = time.time()
    threads = []
    for bi, target in enumerate(job["_targets"]):
        thread = threading.Thread(target=_run_target, args=(job, rows, target, bi), daemon=True,
                                  name=f"{job['id']}-{bi}")
        threads.append(thread)
        with _lock:
            job["_threads"] = list(threads)
        thread.start()
    for thread in threads:
        thread.join()

    elapsed = time.time() - started
    with _lock:
        states = [v["status"] for v in job["device_states"].values()]
        if "infrastructure_error" in states:
            job["status"] = "infrastructure_error"
            if "cancelled" in states:
                job["cancelled_at"] = datetime.now().isoformat(timespec="seconds")
        elif "cancelled" in states:
            job["status"] = "cancelled"
            job["cancelled_at"] = datetime.now().isoformat(timespec="seconds")
        elif states and all(s == "blocked" for s in states):
            job["status"] = "blocked"
        else:
            # 若终止请求恰好晚于最后一个节点自然结束，保留真实完成状态。
            job["status"] = "done"
        job["pytest_nodes_completed"] = sum(
            int(v.get("nodes_completed", 0)) for v in job["_executions"].values())
        counts, case_counts = job["counts"], job["case_counts"]
        prefix = ("执行已取消" if job["status"] == "cancelled" else
                  "执行终止异常" if job["status"] == "infrastructure_error" else "执行完成")
        job["summary"] = (f"{prefix} · pytest {job['pytest_nodes_completed']}/"
                          f"{job['pytest_nodes_total']} 节点（{counts['passed']} 通过 / "
                          f"{counts['failed']} 失败 / {counts['blocked']} 阻塞 / "
                          f"{counts['cancelled']} 取消） · "
                          f"功能用例 {case_counts['passed']} 通过 / {case_counts['failed']} 失败 / "
                          f"{case_counts['blocked']} 阻塞 / {case_counts['timeout']} 超时 / "
                          f"{case_counts['cancelled']} 取消 / {case_counts['not_run']} 未执行")
        _touch(job)
    _persist_reports(job, rows, elapsed)


def _cleanup_remote_artifacts(job: dict, target: dict, bi: int, add_log) -> None:
    """在仍持有设备锁时清理本 job 的远端临时文件，不影响 App/ADB 全局状态。"""
    serial = target.get("serial")
    if not serial:
        return
    prefix = f"jdo_{job['id']}_{bi}_media"
    paths = [
        f"/sdcard/jdo_{job['id']}_{bi}_preflight.xml",
        f"/sdcard/{prefix}.xml",
        f"/sdcard/{prefix}_window.xml",
        f"/sdcard/{prefix}_screen.png",
    ]
    try:
        proc = subprocess.run(["adb", "-s", serial, "shell", "rm", "-f", *paths],
                              capture_output=True, timeout=10)
        if proc.returncode != 0:
            detail = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
            add_log(f"⚠ {target['name']} 取消清理未完全成功：{detail[-200:] or proc.returncode}")
    except (OSError, subprocess.SubprocessError) as exc:
        add_log(f"⚠ {target['name']} 取消清理异常：{type(exc).__name__}: {exc}")


def _cancel_target(job: dict, rows: list, target: dict, bi: int, stage: str,
                   *, cleanup_remote: bool = False) -> None:
    """保留已完成结果，仅把本设备尚未完成的节点/用例收口为 cancelled。"""
    reason = f"用户在{stage}终止执行"
    add_log = _log_for(job)
    nodeid_by_row = {
        ci: nodeid
        for nodeid, indices in job.get("_node_rows", {}).items()
        for ci in indices
    }
    for ci in range(len(rows)):
        if job["cells"].get(f"{ci}-{bi}") not in _TERMINAL:
            _mark(job, ci, bi, "cancelled", True,
                  nodeid=nodeid_by_row.get(ci), error=reason)

    node_outcomes = {}
    for nodeid in job.get("_node_rows", {}):
        state = job["_node_states"].get(f"{bi}:{nodeid}", "cancelled")
        node_outcomes[nodeid] = {
            "state": state,
            "error": "" if state != "cancelled" else reason,
        }
    _record_execution(job, bi, {
        "node_outcomes": node_outcomes,
        "nodes_total": len(node_outcomes),
        "nodes_completed": sum(v["state"] in {"passed", "failed", "skipped", "xfailed"}
                               for v in node_outcomes.values()),
        "cancelled": True,
    })
    if cleanup_remote:
        _cleanup_remote_artifacts(job, target, bi, add_log)
    _set_device_state(job, target, "cancelled", reason=reason)
    add_log(f"■ {target['name']} 已取消（{stage}），已完成结果保留")


def _run_target(job: dict, rows: list, target: dict, bi: int) -> None:
    if target["mode"] == "demo":
        _run_target_simulated(job, rows, target, bi)
        return

    def waiting(position: int):
        _set_device_state(job, target, "queued", queue_position=position)

    token = f"{job['id']}:{bi}"
    add_log = _log_for(job)
    try:
        with device_queue.acquire(target["serial"], token, on_wait=waiting,
                                  cancel_event=job["_cancel_event"]):
            if job["_cancel_event"].is_set():
                _cancel_target(job, rows, target, bi, "排队阶段")
                return
            _set_device_state(job, target, "preflight")
            add_log(f"› {target['name']} ({target['serial']}) 开始环境预检")
            try:
                preflight = preflight_service.run_preflight(
                    target, job["_runtime"], job["id"], bi,
                    cancel_event=job["_cancel_event"])
            except preflight_service.PreflightCancelled:
                _cancel_target(job, rows, target, bi, "环境预检阶段", cleanup_remote=True)
                return
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"
                preflight = {"status": "blocked", "checks": [], "reason": reason,
                             "summary": f"环境预检异常：{reason}", "error": reason}
            with _lock:
                job["preflight"][target["column"]] = preflight
                _touch(job)
            if job["_cancel_event"].is_set():
                _cancel_target(job, rows, target, bi, "环境预检阶段", cleanup_remote=True)
                return
            if preflight.get("status") != "passed":
                _set_device_state(job, target, "blocked")
                blocked_error = (preflight.get("reason") or preflight.get("summary")
                                 or "环境预检未通过")
                nodeid_by_row = {
                    ci: nodeid
                    for nodeid, indices in job["_node_rows"].items()
                    for ci in indices
                }
                for ci in range(len(rows)):
                    _mark(job, ci, bi, "blocked", True,
                          nodeid=nodeid_by_row.get(ci), error=blocked_error)
                _record_execution(job, bi, {
                    "node_outcomes": {nid: {"state": "blocked", "error": blocked_error}
                                      for nid in job["_node_rows"]},
                    "nodes_total": len(job["_node_rows"]), "nodes_completed": 0,
                })
                add_log(f"⚠ {target['name']} 环境预检未通过，本列标记 BLOCKED")
                return

            _set_device_state(job, target, "running")
            adapter = _ADAPTERS.get(job["framework"])
            # 收集不到映射的功能用例是 not_run，不计失败。
            mapped_rows = {ci for indices in job["_node_rows"].values() for ci in indices}
            for ci in range(len(rows)):
                if ci not in mapped_rows:
                    _mark(job, ci, bi, "not_run", True, error="没有可收集的 pytest nodeid")
            if not job["_node_rows"]:
                _record_execution(job, bi, {"node_outcomes": {}, "nodes_total": 0,
                                            "nodes_completed": 0})
                _set_device_state(job, target, "completed")
                add_log(f"⚠ {target['name']} 未收集到 pytest 节点，本列标记 NOT_RUN，未启动 pytest")
                return
            try:
                if adapter and job["_script"]:
                    bundle = adapter.prepare_bundle(
                        job["_script"]["id"], job["_script"]["file_path"],
                        run_key=f"{job['id']}_{bi}")
                    result = adapter.run_brand(
                        job, rows, target["brand"], bi, target["serial"], bundle,
                        _mark_for(job), add_log)
                else:
                    result = _run_brand_real(job, rows, target, bi)
                _record_execution(job, bi, result or {})
                if (result or {}).get("termination_failed"):
                    reason = "pytest 进程树终止未确认；设备已隔离，服务重启前禁止新任务"
                    device_queue.quarantine(target["serial"], reason)
                    _set_device_state(job, target, "infrastructure_error", reason=reason)
                    add_log(f"⚠ {target['name']} {reason}")
                elif (result or {}).get("cancelled"):
                    _cleanup_remote_artifacts(job, target, bi, add_log)
                    _set_device_state(job, target, "cancelled", reason="用户在执行阶段终止执行")
                else:
                    _set_device_state(job, target, "completed")
            except Exception as exc:
                if job["_cancel_event"].is_set():
                    _cancel_target(job, rows, target, bi, "执行阶段", cleanup_remote=True)
                    return
                error = f"{type(exc).__name__}: {exc}"
                add_log(f"⚠ {target['name']} 执行基础设施异常：{error}")
                for ci in range(len(rows)):
                    if job["cells"].get(f"{ci}-{bi}") not in _TERMINAL:
                        _mark(job, ci, bi, "infrastructure_error", True, error=error)
                _record_execution(job, bi, {"nodes_total": len(job["_node_rows"]),
                                            "nodes_completed": 0, "error": error,
                                            "node_outcomes": {
                                                nid: {"state": "infrastructure_error", "error": error}
                                                for nid in job["_node_rows"]}})
                _set_device_state(job, target, "infrastructure_error")
    except device_queue.QueueCancelled:
        _cancel_target(job, rows, target, bi, "设备排队阶段")
    except device_queue.DeviceQuarantined as exc:
        error = f"设备已隔离：{exc}"
        nodeid_by_row = {
            ci: nodeid for nodeid, indices in job["_node_rows"].items() for ci in indices
        }
        for ci in range(len(rows)):
            _mark(job, ci, bi, "infrastructure_error", True,
                  nodeid=nodeid_by_row.get(ci), error=error)
        _record_execution(job, bi, {
            "node_outcomes": {nid: {"state": "infrastructure_error", "error": error}
                              for nid in job["_node_rows"]},
            "nodes_total": len(job["_node_rows"]), "nodes_completed": 0,
            "termination_failed": True,
        })
        _set_device_state(job, target, "infrastructure_error", reason=error)
        add_log(f"⚠ {target['name']} {error}")


def _sim_result(case_id: str, brand: str) -> bool:
    return not (case_id == "IQ-PLAY-001" and brand == "保时捷")


def _run_target_simulated(job: dict, rows: list, target: dict, bi: int) -> None:
    for ci, (label, case_id) in enumerate(rows):
        if job["_cancel_event"].is_set():
            _cancel_target(job, rows, target, bi, "演示执行阶段")
            return
        _mark(job, ci, bi, "running")
        if job["_cancel_event"].wait(_STEP_SECONDS):
            _cancel_target(job, rows, target, bi, "演示执行阶段")
            return
        state = "passed" if _sim_result(case_id, target["brand"]) else "failed"
        _mark(job, ci, bi, state, True, nodeid=case_id)
        if state == "failed":
            _log_for(job)(f"✗ {label} @ {target['brand']} 失败（演示模式）")
    _record_execution(job, bi, {"nodes_total": len(rows), "nodes_completed": len(rows),
                                "node_outcomes": {
                                    cid: {"state": job["cells"].get(f"{ci}-{bi}", "not_run"),
                                          "error": ""}
                                    for ci, (_, cid) in enumerate(rows)}})
    _set_device_state(job, target, "completed")


def _run_brand_real(job: dict, rows: list, target: dict, bi: int) -> dict:
    run_dir = config.RUN_WORK_DIR / job["id"] / str(bi)
    run_dir.mkdir(parents=True, exist_ok=True)
    progress_file, log_file = run_dir / "jdo-progress.jsonl", run_dir / "jdo.log"
    allure_dir = run_dir / "allure"
    row_of = {cid: ci for ci, (_, cid) in enumerate(rows)}
    cmd = [sys.executable, "-m", "pytest", "testcases", "-q", "--color=no",
           "--jdo-cases", ",".join(row_of), "--jdo-progress", str(progress_file),
           "--alluredir", str(allure_dir), "-p", "no:cacheprovider"]
    env = {**os.environ, "JDO_DEVICE": target["serial"]}
    timeout_policy = runner_common.timeout_policy(len(row_of), job.get("script_id"), job["framework"])
    deadline = time.time() + timeout_policy["seconds"]
    finished, outcomes, proc, timed_out, cancelled = set(), {}, None, False, False
    termination = None
    termination_failed = False
    pos = 0

    def drain_progress() -> None:
        nonlocal pos
        if not progress_file.exists():
            return
        with open(progress_file, encoding="utf-8") as progress:
            progress.seek(pos)
            while True:
                line = progress.readline()
                if not line or not line.endswith("\n"):
                    break
                pos = progress.tell()
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                cid = rec.get("case_id")
                if cid not in row_of or cid in finished:
                    continue
                finished.add(cid)
                state = {"ok": "passed", "fail": "failed", "skip": "skipped"}.get(
                    rec.get("outcome"), rec.get("outcome"))
                state = state if state in _TERMINAL else "infrastructure_error"
                outcomes[cid] = {"state": state, "error": rec.get("error") or ""}
                _mark(job, row_of[cid], bi, state, True, nodeid=cid,
                      error=rec.get("error") or "")

    try:
        with open(log_file, "w", encoding="utf-8") as stream:
            proc = process_supervisor.start_process(
                cmd, cwd=str(config.FRAMEWORK_DIR), stdout=stream, env=env)
            while True:
                drain_progress()
                if proc.poll() is not None:
                    drain_progress()
                    break
                if job["_cancel_event"].is_set() and proc.poll() is None:
                    termination = process_supervisor.terminate_process_tree(proc)
                    termination_failed = not termination.get("success", False)
                    cancelled = not termination_failed
                    if cancelled:
                        _log_for(job)(f"■ {target['name']} pytest 进程树已终止")
                    else:
                        _log_for(job)(f"⚠ {target['name']} pytest 进程树终止未确认，设备必须隔离")
                    drain_progress()
                    break
                if time.time() > deadline:
                    termination = process_supervisor.terminate_process_tree(proc)
                    termination_failed = not termination.get("success", False)
                    timed_out = not termination_failed
                    drain_progress()
                    break
                time.sleep(0.2)
    except Exception as exc:
        if proc and proc.poll() is None:
            termination = process_supervisor.terminate_process_tree(proc)
            termination_failed = not termination.get("success", False)
        missing_state, error = "infrastructure_error", f"{type(exc).__name__}: {exc}"
    else:
        if cancelled:
            missing_state, error = "cancelled", "用户终止执行"
        elif timed_out:
            missing_state, error = "timeout", f"pytest 超过 {timeout_policy['seconds']}s"
        elif termination_failed:
            missing_state, error = "infrastructure_error", "pytest 进程树终止未确认，设备已隔离"
        else:
            missing_state, error = "not_run", "pytest 未产出该用例结果"
    for cid, ci in row_of.items():
        if cid not in finished:
            outcomes[cid] = {"state": missing_state, "error": error}
            _mark(job, ci, bi, missing_state, True, nodeid=cid, error=error)
    return {"node_outcomes": outcomes, "nodes_total": len(row_of),
            "nodes_completed": len(finished), "allure_dir": str(allure_dir),
            "cancelled": cancelled, "termination": termination,
            "termination_failed": termination_failed,
            "timeout_seconds": timeout_policy["seconds"],
            "timeout_source": timeout_policy["source"], "log_file": str(log_file)}


def _fmt_dur(seconds: float) -> str:
    return f"{seconds:.1f}s" if seconds < 60 else f"{round(seconds / 60)}m"


def _report_status(counts: dict) -> str:
    if counts.get("cancelled"):
        return "已取消"
    if counts["blocked"] and counts["blocked"] == sum(counts.values()):
        return "阻塞"
    if counts["timeout"]:
        return "超时"
    if counts["infrastructure_error"]:
        return "环境异常"
    if counts["failed"]:
        return "失败"
    if counts["not_run"]:
        return "未完成"
    return "通过"


def _persist_reports(job: dict, rows: list, elapsed: float) -> None:
    task = task_service.get_task(job["task"])
    if job["_script"]:
        app_label = job["_script"].get("app") or "多 App"
    else:
        apps = json.loads(task["apps_json"]) if task else []
        app_label = apps[0] if len(apps) == 1 else "多 App"
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    report_ids = []
    script_state = "ok"
    with closing(db.get_conn()) as conn:
        for bi, target in enumerate(job["_targets"]):
            outcomes = [job["cells"].get(f"{ci}-{bi}", "not_run") for ci in range(len(rows))]
            case_counts = {state: outcomes.count(state) for state in _OUTCOMES}
            completed = sum(case_counts[s] for s in ("passed", "failed", "skipped", "xfailed"))
            execution = job["_executions"].get(bi, {})
            node_states = [v.get("state", "infrastructure_error")
                           for v in (execution.get("node_outcomes") or {}).values()]
            node_counts = {state: node_states.count(state) for state in _OUTCOMES}
            status_counts = node_counts if node_states else case_counts
            preflight = job["preflight"].get(target["column"])
            device_cancelled = bool(execution.get("cancelled") or node_counts["cancelled"]
                                    or case_counts["cancelled"] or
                                    job.get("device_states", {}).get(
                                        target["column"], {}).get("status")
                                    == "cancelled")
            report_values = (
                job["task"], app_label, target["brand"], case_counts["passed"], len(rows),
                _fmt_dur(elapsed), "已取消" if device_cancelled else _report_status(status_counts),
                now, "手动", job.get("script_id"),
                job.get("script_version"), job["framework"], target.get("id"), target["name"],
                target.get("serial"), target["mode"],
                json.dumps(preflight, ensure_ascii=False) if preflight else None,
                execution.get("nodes_total", job["pytest_nodes_per_device"]),
                execution.get("nodes_completed", 0), len(rows), completed,
                node_counts["passed"], node_counts["failed"], node_counts["skipped"],
                node_counts["xfailed"], node_counts["timeout"], node_counts["blocked"],
                node_counts["not_run"], node_counts["infrastructure_error"],
                node_counts["cancelled"], job.get("cancelled_at") if device_cancelled else None,
                job.get("cancel_reason") if device_cancelled else None,
                execution.get("timeout_seconds"), execution.get("timeout_source"),
            )
            report_columns = (
                "task,app,brand,pass,total,dur,status,time,trigger_type,"
                "script_id,script_version,framework,device_id,device_name,device_serial,execution_mode,"
                "preflight_json,pytest_nodes_total,pytest_nodes_completed,functional_cases_total,"
                "functional_cases_completed,passed_count,failed_count,skipped_count,xfailed_count,"
                "timeout_count,blocked_count,not_run_count,infrastructure_error_count,cancelled_count,"
                "cancelled_at,cancel_reason,timeout_seconds,timeout_source"
            )
            cur = conn.execute(
                f"INSERT INTO reports({report_columns}) VALUES("
                + ",".join("?" for _ in report_values) + ")",
                report_values)
            report_id = cur.lastrowid
            report_ids.append(report_id)
            allure_src = Path(execution["allure_dir"]) if execution.get("allure_dir") else None
            if allure_src and allure_src.exists() and any(allure_src.iterdir()):
                destination = config.ALLURE_RESULTS_DIR / str(report_id)
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    shutil.rmtree(destination)
                shutil.move(str(allure_src), str(destination))
            for ci, (label, case_id) in enumerate(rows):
                meta = job["cell_meta"].get(f"{ci}-{bi}", {})
                conn.execute(
                    "INSERT INTO report_cases(report_id,case_id,name,result,nodeid,error) VALUES(?,?,?,?,?,?)",
                    (report_id, case_id, label.split("·", 1)[-1], outcomes[ci],
                     meta.get("nodeid"), meta.get("error")))
            if device_cancelled or node_counts["cancelled"] or case_counts["cancelled"]:
                script_state = "cancelled"
            elif (node_counts["failed"] or case_counts["failed"]) and script_state != "cancelled":
                script_state = "fail"
            elif (node_counts["blocked"] or node_counts["timeout"] or
                  node_counts["infrastructure_error"] or case_counts["blocked"] or
                  case_counts["timeout"] or case_counts["infrastructure_error"]):
                if script_state not in {"fail", "cancelled"}:
                    script_state = "blocked"
            elif ((node_counts["not_run"] or case_counts["not_run"])
                  and script_state == "ok"):
                script_state = "pending"
        if job.get("script_id"):
            conn.execute("UPDATE scripts SET last_result=? WHERE id=?",
                         (script_state, job["script_id"]))
        conn.commit()

    from . import allure_service
    for report_id in report_ids:
        allure_service.enqueue(report_id)
