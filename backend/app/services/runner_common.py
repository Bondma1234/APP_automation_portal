"""外部框架执行适配器的共用内核 —— 解压包 / 进度插件 / 跑 pytest 并实时点亮矩阵。

Media_automation 与 Zcode 两套适配器都调这里，差异只在各自的：
- 用例编号 ↔ nodeid 映射来源（CSV / markdown）；
- 设备注入方式（环境变量 / 改写 config.yaml）。
执行、进度回填、超时兜底等通用逻辑收口在本模块，避免重复那段易错的 tail 循环。
"""
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from contextlib import closing

from .. import config, db
from . import process_supervisor

BUNDLE_ROOT = config.DATA_DIR / "frameworks"     # 解压后的可运行副本根目录

# 非侵入进度插件：pytest 每条用例结束写一行 jsonl 到 JDO_PROGRESS 指向的文件。
# 放进解压目录、用 -p 激活，不改包源码。
PROGRESS_PLUGIN = '''# 平台注入的进度插件（勿改）：把每条用例结果实时写到 JDO_PROGRESS 指向的 jsonl
import json, os
_P = os.environ.get("JDO_PROGRESS", "")


def pytest_runtest_logreport(report):
    if not _P:
        return
    # call 是正常终态；setup/teardown 失败也必须形成基础设施错误，不能悬空。
    if not (report.when == "call" or
            (report.when == "setup" and (report.skipped or report.failed)) or
            (report.when == "teardown" and report.failed)):
        return
    if report.skipped and getattr(report, "wasxfail", None):
        outcome = "xfailed"
    elif report.skipped:
        outcome = "skipped"
    elif report.failed and report.when != "call":
        outcome = "infrastructure_error"
    elif report.failed:
        outcome = "failed"
    else:
        outcome = "passed"
    err = ""
    if report.failed:
        crash = getattr(report.longrepr, "reprcrash", None)
        if crash:
            err = f"{crash.path}:{crash.lineno}: {crash.message}"[:500]
        else:
            err = str(report.longrepr).splitlines()[-1][:500] if report.longrepr else ""
    try:
        with open(_P, "a", encoding="utf-8") as f:
            f.write(json.dumps({"nodeid": report.nodeid, "outcome": outcome, "error": err,
                                "phase": report.when},
                               ensure_ascii=False) + "\\n")
    except OSError:
        pass
'''

PLUGIN_FILENAME = "jdo_progress.py"    # 解压目录内的插件文件名（-p jdo_progress 激活）


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for info in zf.infolist():
        if any(x in info.filename for x in ("__pycache__", ".git/", ".pytest_cache")):
            continue
        target = (dest / info.filename).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"压缩包包含越界路径：{info.filename}")
        zf.extract(info, dest)


def prepare_bundle(script_id: int, file_path: str, run_key: str | None = None) -> Path:
    """把上传包解压到可运行目录（按 脚本id+文件指纹 缓存），放入进度插件，返回目录。

    缓存 key 含文件路径指纹：版本覆盖/激活切换后 file_path 变化 → 自动落到新目录，
    保证跑的永远是当前激活版本的包；同脚本的旧缓存目录顺手清掉，不堆磁盘垃圾。
    """
    path = Path(file_path)
    if not path.exists():
        raise ValueError(f"脚本原件不存在：{path}")
    tag = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    if run_key:
        safe_key = "".join(c if c.isalnum() or c in "-_" else "_" for c in run_key)
        dest = config.RUN_WORK_DIR / safe_key / "work"
    else:
        dest = BUNDLE_ROOT / f"fw_{script_id}_{tag}"
    if not run_key and BUNDLE_ROOT.exists():
        for p in BUNDLE_ROOT.glob(f"fw_{script_id}_*"):
            if p != dest:
                shutil.rmtree(p, ignore_errors=True)
        legacy = BUNDLE_ROOT / f"fw_{script_id}"          # 多版本之前的旧命名
        if legacy.exists():
            shutil.rmtree(legacy, ignore_errors=True)
    marker = dest / ".jdo_ready"
    if marker.exists() and not run_key:
        return dest
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as zf:
        _safe_extract(zf, dest)
    # 若包内是「单层顶层目录」结构，解压后 dest 下只有一个文件夹 → 上提为根
    entries = [p for p in dest.iterdir() if p.name != ".jdo_ready"]
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        for p in inner.iterdir():
            shutil.move(str(p), str(dest / p.name))
        inner.rmdir()
    (dest / PLUGIN_FILENAME).write_text(PROGRESS_PLUGIN, encoding="utf-8")
    marker.write_text("ok", encoding="utf-8")
    return dest


def _duration_seconds(value: str) -> float | None:
    match = re.fullmatch(r"\s*([\d.]+)\s*([smh])\s*", value or "")
    if not match:
        return None
    return float(match.group(1)) * {"s": 1, "m": 60, "h": 3600}[match.group(2)]


def timeout_policy(node_count: int, script_id: int | None = None,
                   framework: str | None = None) -> dict:
    """按同脚本/框架历史节点耗时 P95 估算；无样本时使用 45min + 90s/节点兜底。"""
    samples: list[float] = []
    try:
        with closing(db.get_conn()) as conn:
            conditions, args = ["pytest_nodes_completed > 0"], []
            if script_id is not None:
                conditions.append("script_id = ?"); args.append(script_id)
            elif framework:
                conditions.append("framework = ?"); args.append(framework)
            rows = conn.execute(
                "SELECT dur,pytest_nodes_completed FROM reports WHERE "
                + " AND ".join(conditions) + " ORDER BY id DESC LIMIT 30", args).fetchall()
        for row in rows:
            duration = _duration_seconds(row["dur"])
            if duration and row["pytest_nodes_completed"]:
                samples.append(duration / row["pytest_nodes_completed"])
    except Exception:
        samples = []
    fallback = max(2700, config.REAL_RUN_TIMEOUT,
                   max(1, node_count) * config.REAL_RUN_TIMEOUT_PER_NODE)
    if not samples:
        return {"seconds": min(fallback, 14400), "source": "fallback_45m_or_90s_per_node",
                "sample_count": 0, "p95_seconds_per_node": None}
    samples.sort()
    p95 = samples[max(0, math.ceil(len(samples) * 0.95) - 1)]
    # 25% 缓冲；至少 45 分钟、最多 4 小时，防止单个异常样本无限放大。
    estimate = int(math.ceil(p95 * max(1, node_count) * 1.25))
    seconds = min(14400, max(2700, config.REAL_RUN_TIMEOUT, estimate))
    return {"seconds": seconds, "source": "historical_p95_per_node",
            "sample_count": len(samples), "p95_seconds_per_node": round(p95, 2)}


def timeout_for_nodes(node_count: int) -> int:
    """旧调用兼容。"""
    return timeout_policy(node_count)["seconds"]


def collect_nodeids(bundle_dir: Path, testpath: str = "") -> list:
    """pytest --collect-only 收集包内真实 nodeid（覆盖 pytest.ini 的 addopts 干扰）。"""
    cmd = [sys.executable, "-m", "pytest", "--collect-only", "-q", "--color=no",
           "-o", "addopts=", "-p", "no:cacheprovider"]
    if testpath:
        cmd.append(testpath)
    try:
        proc = subprocess.run(cmd, cwd=str(bundle_dir), capture_output=True,
                              timeout=config.COLLECT_TIMEOUT)
        out = proc.stdout.decode("utf-8", errors="replace")
        return [ln.strip() for ln in out.splitlines() if "::" in ln]
    except Exception:
        return []


def track_pytest(job: dict, rows: list, brand: str, bi: int, bundle_dir: Path,
                 node_rows: dict, cmd: list, env: dict, mark, add_log, fw_label: str,
                 cancel_event=None, circuit_breaker=None):
    """跑一个 pytest 会话并实时点亮矩阵（Media/Zcode 共用）。

    node_rows: {nodeid: [矩阵行号...]} —— 一个测试可覆盖多条官方用例（多行）。
      ★ 必须按包内「自然收集顺序」插入（调用方保证），不能排序：很多框架按
      test_01→02→03 的文件序设计、用例间有状态依赖，乱序会破坏其假设。
    cmd/env:   调用方组装好的 pytest 命令与环境（含 --alluredir、-p jdo_progress、JDO_PROGRESS）。
    mark/add_log: run_service 提供的格子标记 / 日志回调。
    """
    nodeids = list(node_rows)          # 保持插入(=收集)顺序，勿排序
    progress_file = Path(env["JDO_PROGRESS"])
    run_dir = config.RUN_WORK_DIR / job["id"] / str(bi)
    run_dir.mkdir(parents=True, exist_ok=True)
    log_file = run_dir / f"{fw_label}.log"
    progress_file.parent.mkdir(parents=True, exist_ok=True)
    progress_file.unlink(missing_ok=True)

    cancel_event = cancel_event or job.get("_cancel_event")
    if nodeids and not (cancel_event is not None and cancel_event.is_set()):
        mark(node_rows[nodeids[0]][0], bi, "run")   # 第一批行先亮「执行中」

    finished_nodes = set()
    node_outcomes = {}
    proc = None
    timed_out = False
    cancelled = False
    termination = None
    termination_failed = False
    infrastructure_error = ""
    circuit_broken = False
    circuit_reason = ""
    policy = timeout_policy(len(nodeids), job.get("script_id"), job.get("framework"))
    timeout_seconds = policy["seconds"]
    pos = 0

    def drain_progress() -> None:
        nonlocal pos, circuit_reason
        if not progress_file.exists():
            return
        with open(progress_file, "r", encoding="utf-8") as pf:
            pf.seek(pos)
            while True:
                line = pf.readline()
                if not line or not line.endswith("\n"):
                    break
                pos = pf.tell()
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                nid = rec.get("nodeid")
                if nid not in node_rows or nid in finished_nodes:
                    continue
                finished_nodes.add(nid)
                outcome = rec.get("outcome") or "infrastructure_error"
                if outcome not in {"passed", "failed", "skipped", "xfailed",
                                   "infrastructure_error"}:
                    outcome = "infrastructure_error"
                node_outcomes[nid] = {"state": outcome, "error": rec.get("error") or ""}
                for ci in node_rows[nid]:       # 点亮该测试覆盖的所有行
                    mark(ci, bi, outcome, count_done=True, nodeid=nid,
                         error=rec.get("error") or "")
                if outcome not in {"passed", "skipped", "xfailed"}:
                    add_log(f"✗ {rows[node_rows[nid][0]][0]} @ {brand} "
                            f"{outcome}"
                            + (f"（{rec.get('error')}）" if rec.get("error") else ""))
                if circuit_breaker is not None and not circuit_reason:
                    reason = circuit_breaker(
                        nid, outcome, rec.get("error") or "", dict(node_outcomes))
                    if reason:
                        circuit_reason = str(reason)
                for nnid in nodeids:            # 下一个未完成测试的首行亮「执行中」
                    if nnid not in finished_nodes:
                        mark(node_rows[nnid][0], bi, "run")
                        break

    try:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
        else:
            with open(log_file, "w", encoding="utf-8") as lf:
                proc = process_supervisor.start_process(
                    cmd, cwd=str(bundle_dir), stdout=lf, env=env)
                deadline = time.time() + timeout_seconds
                while True:
                    drain_progress()
                    if circuit_reason:
                        if proc.poll() is None:
                            termination = process_supervisor.terminate_process_tree(proc)
                            termination_failed = not termination.get("success", False)
                        drain_progress()
                        if termination_failed:
                            infrastructure_error = "执行熔断后进程树终止未确认，设备必须隔离"
                            add_log(f"⚠ {brand}台架 {infrastructure_error}")
                        else:
                            circuit_broken = True
                            add_log(f"⊘ {brand}台架 触发公共基线熔断：{circuit_reason}")
                        break
                    if proc.poll() is not None:
                        # 进程退出即已刷新文件；再读取一次后，把残缺尾行视为未产出。
                        drain_progress()
                        break
                    if cancel_event is not None and cancel_event.is_set():
                        termination = process_supervisor.terminate_process_tree(proc)
                        termination_failed = not termination.get("success", False)
                        cancelled = not termination_failed
                        drain_progress()
                        if cancelled:
                            add_log(f"■ {brand}台架 pytest 进程树已终止")
                        else:
                            infrastructure_error = "pytest 进程树终止未确认，设备必须隔离"
                            add_log(f"⚠ {brand}台架 {infrastructure_error}")
                        break
                    if time.time() > deadline:
                        termination = process_supervisor.terminate_process_tree(proc)
                        termination_failed = not termination.get("success", False)
                        timed_out = not termination_failed
                        drain_progress()
                        if timed_out:
                            add_log(f"⚠ {brand}台架 执行超时（{timeout_seconds}s），已终止")
                        else:
                            infrastructure_error = "超时后进程树终止未确认，设备必须隔离"
                            add_log(f"⚠ {brand}台架 {infrastructure_error}")
                        break
                    if cancel_event is not None:
                        cancel_event.wait(0.2)
                    else:
                        time.sleep(0.2)
    except Exception as e:
        if proc and proc.poll() is None:
            termination = process_supervisor.terminate_process_tree(proc)
            termination_failed = not termination.get("success", False)
        infrastructure_error = f"{type(e).__name__}: {e}"
        add_log(f"⚠ {brand}台架 执行线程异常：{infrastructure_error}")
    finally:
        returncode = proc.returncode if proc and proc.poll() is not None else None
        # 未产出结果保留真实语义，绝不再统一伪造成 failed。
        if cancelled:
            missing_state, missing_error = "cancelled", "用户终止执行"
        elif timed_out:
            missing_state, missing_error = "timeout", f"pytest 超过 {timeout_seconds}s"
        elif infrastructure_error or (returncode not in (None, 0, 1) and not finished_nodes):
            missing_state = "infrastructure_error"
            missing_error = infrastructure_error or f"pytest 进程退出码 {returncode}"
        elif circuit_broken:
            missing_state, missing_error = "blocked", f"执行熔断：{circuit_reason}"
        else:
            missing_state, missing_error = "not_run", "pytest 未产出该节点结果"
        for nid in nodeids:
            if nid not in finished_nodes:
                node_outcomes[nid] = {"state": missing_state, "error": missing_error}
                for ci in node_rows[nid]:
                    mark(ci, bi, missing_state, count_done=True, nodeid=nid,
                         error=missing_error)
        verb = "终止未确认" if termination_failed else ("执行已取消" if cancelled else "执行结束")
        add_log(f"✓ {brand}台架 {fw_label} {verb} · {len(finished_nodes)}/{len(nodeids)} 测试完成")
    return {"node_outcomes": node_outcomes, "nodes_total": len(nodeids),
            "nodes_completed": len(finished_nodes), "timeout_seconds": timeout_seconds,
            "timeout_source": policy["source"], "timeout_policy": policy,
            "cancelled": cancelled, "termination": termination,
            "termination_failed": termination_failed,
            "circuit_broken": circuit_broken, "circuit_reason": circuit_reason,
            "returncode": proc.returncode if proc and proc.poll() is not None else None,
            "log_file": str(log_file)}
