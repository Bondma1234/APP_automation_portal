"""Media_automation 框架的执行适配器（ADB-XML 驱动 · docs CSV 映射）。

框架专属部分：CSV 映射解析 + 环境变量注入台架（MEDIA_DEVICE_SERIAL）。
解压 / 进度插件 / 跑 pytest 并点亮矩阵等通用逻辑复用 runner_common。
"""
import csv
import io
import os
import re
import zipfile
from pathlib import Path

from .. import config
from . import runner_common

def _enable_unique_remote_xml(bundle_dir: Path) -> None:
    """仅修改平台隔离工作副本，让旧版 Media 包也能读取唯一远端 XML 环境变量。"""
    helper = bundle_dir / "helpers" / "adb_helper.py"
    if not helper.exists():
        return
    text = helper.read_text(encoding="utf-8", errors="replace")
    old = 'remote_path = "/sdcard/media_auto_window.xml"'
    if old not in text or "MEDIA_REMOTE_XML_PATH" in text:
        return
    # 用 __import__ 避免把 import 插到 ``from __future__`` 之前破坏上传包语法。
    text = text.replace(old, 'remote_path = __import__("os").getenv("MEDIA_REMOTE_XML_PATH", '
                                    '"/sdcard/media_auto_window.xml")')
    helper.write_text(text, encoding="utf-8")


def prepare_bundle(script_id: int, file_path: str, run_key: str | None = None) -> Path:
    bundle = runner_common.prepare_bundle(script_id, file_path, run_key=run_key)
    _enable_unique_remote_xml(bundle)
    return bundle


def runtime_metadata(bundle_dir: Path, nodeids: list[str] | None = None) -> dict:
    """不导入上传代码，只从 profile 源码提取 OneInfo 包/Activity/启动 action。"""
    profile = bundle_dir / "config" / "media_profiles.py"
    text = profile.read_text(encoding="utf-8", errors="replace") if profile.exists() else ""
    block_match = re.search(r'"oneinfo_kuwo"\s*:\s*MediaProfile\((.*?)\n\s*\)',
                            text, re.S)
    block = block_match.group(1) if block_match else text
    def value(name: str) -> str:
        m = re.search(rf"\b{name}\s*=\s*[\"']([^\"']+)[\"']", block)
        return m.group(1) if m else ""
    package, activity = value("package"), value("activity")
    component = f"{package}/{activity}" if package and activity else ""
    return {
        "package": package or "com.jidouauto.media",
        "component": component or "com.jidouauto.media/.ui.kuwo.main.KuwoMainActivity",
        "launch_action": value("launch_action") or "com.jidouauto.media.kuwo.LAUNCH_INTENT",
        # locale 由设备登记的 expected_locale 决定；框架本身支持中英文时不强制语言。
        "expected_locale": "",
        "home_tokens": ["tabLayout", "recyclerView", "actionButtons", "menuActionContainer",
                        "推荐", "热门", "My", "Popular"],
        # Media 初始化页已经渲染 tabLayout，但尚无内容列表；首页必须同时具备
        # Tab 与 recyclerView，并且不能仍显示初始化进度条。
        "home_token_groups": [["tabLayout"], ["recyclerView"]],
        "home_forbidden_tokens": ["initScreenProgressBar"],
        "account_required": any(re.search(r"logged_in|vip_status", n, re.I)
                                for n in (nodeids or [])),
    }


def _find_mapping_csv(bundle_dir: Path):
    for p in sorted(bundle_dir.rglob("*.csv")):
        if "mapping" in p.name.lower():
            return p
    return None


def case_to_nodeid(bundle_dir: Path, case_ids: list) -> dict:
    """建 {case_id(KW-000x): nodeid}。case_id 由 CSV 的 excel_id 换算（KW-{excel_id:04d}）。"""
    csv_path = _find_mapping_csv(bundle_dir)
    if not csv_path:
        return {}
    want = set(case_ids)
    mapping = {}
    with open(csv_path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            node = (r.get("automation_case") or "").strip()
            if not node:
                continue
            try:
                cid = f"KW-{int(str(r['excel_id']).strip()):04d}"
            except (ValueError, KeyError):
                continue
            if cid in want:
                mapping[cid] = node
    return mapping


def collectable(bundle_dir: Path, case_ids: list) -> set:
    """预收集：返回这批 case_id 中 nodeid 在包内真实可被 pytest 收集的集合。"""
    c2n = case_to_nodeid(bundle_dir, case_ids)
    collected = set(runner_common.collect_nodeids(bundle_dir, "tests"))
    return {cid for cid, nid in c2n.items() if nid in collected}


def _execution_phase(nodeid: str) -> int:
    """Media 稳定执行顺序：基础冒烟 → 常规 → 会改变全局页面/车辆状态的用例。"""
    lowered = nodeid.lower()
    if "test_device_online" in lowered or "test_launch_kuwo_home" in lowered:
        return 0
    if "smoke" in lowered:
        return 1
    if any(token in lowered for token in ("driving_mode", "stateful_pages", "_stateful")):
        return 3
    return 2


def _order_node_rows(node_rows: dict) -> dict:
    """按执行阶段稳定排序；同阶段保留 pytest 自然收集顺序。"""
    indexed = list(enumerate(node_rows.items()))
    indexed.sort(key=lambda item: (_execution_phase(item[1][0]), item[0]))
    return dict(item for _, item in indexed)


def _baseline_circuit_breaker(nodeid: str, outcome: str, error: str,
                              node_outcomes: dict) -> str:
    """首页公共前置无法恢复时停止整批，避免把剩余节点全部误报为业务失败。"""
    del node_outcomes
    if outcome not in {"failed", "infrastructure_error"}:
        return ""
    if any(message in error for message in (
            "酷我首页恢复失败", "酷我初始化页持续未完成")):
        return f"{nodeid} 无法恢复酷我首页，剩余节点标记为 BLOCKED"
    return ""


def build_node_rows(bundle_dir: Path, rows: list) -> dict:
    """返回真实 pytest nodeid → 功能用例行号，保持框架自然收集顺序。"""
    c2n = case_to_nodeid(bundle_dir, [cid for _, cid in rows])
    nid_to_rows = {}
    for ci, (_, cid) in enumerate(rows):
        nid = c2n.get(cid)
        if nid:
            nid_to_rows.setdefault(nid, []).append(ci)
    order = runner_common.collect_nodeids(bundle_dir, "tests")
    node_rows = {n: nid_to_rows[n] for n in order if n in nid_to_rows}
    for n, mapped_rows in nid_to_rows.items():
        node_rows.setdefault(n, mapped_rows)
    return _order_node_rows(node_rows)


def run_brand(job: dict, rows: list, brand: str, bi: int, serial: str,
              bundle_dir: Path, mark, add_log):
    """真机跑该品牌整列：组装 pytest 命令与环境，委托 runner_common 执行 + 点亮矩阵。"""
    import sys

    # {nodeid: [行号]}，按包内自然收集顺序（尊重框架文件序，别打乱状态）
    # 启动 job 时已经完成收集；运行阶段复用同一映射，避免取消后仍额外启动 collect。
    node_rows = _order_node_rows(dict(job.get("_node_rows") or build_node_rows(bundle_dir, rows)))

    run_dir = config.RUN_WORK_DIR / job["id"] / str(bi)
    progress_file = run_dir / "media-progress.jsonl"
    allure_dir = run_dir / "allure"
    output_dir = run_dir / "media-output"
    run_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ,
           "MEDIA_DEVICE_SERIAL": serial,          # 包 config.settings 读它选台架
           "MEDIA_PROFILE": "oneinfo_kuwo",        # One Info 聚合包里的酷我
           "MEDIA_OUTPUT_DIR": str(output_dir),
           "MEDIA_REMOTE_XML_PATH": f"/sdcard/jdo_{job['id']}_{bi}_media.xml",
           "MEDIA_REMOTE_ARTIFACT_PREFIX": f"jdo_{job['id']}_{bi}_media",
           "JDO_PROGRESS": str(progress_file)}
    cmd = [sys.executable, "-m", "pytest", *node_rows, "-q", "--color=no",
           "-p", "no:cacheprovider", "-p", runner_common.PLUGIN_FILENAME[:-3],
           "--alluredir", str(allure_dir)]

    add_log(f"› {brand}台架 真机执行 Media_automation · {len(node_rows)} 个测试覆盖 {len(rows)} 条用例"
            "（基础冒烟 → 常规 → stateful）")
    result = runner_common.track_pytest(job, rows, brand, bi, bundle_dir, node_rows, cmd, env,
                                        mark, add_log, "media",
                                        cancel_event=job.get("_cancel_event"),
                                        circuit_breaker=_baseline_circuit_breaker)
    result.update({"allure_dir": str(allure_dir), "output_dir": str(output_dir),
                   "remote_xml": env["MEDIA_REMOTE_XML_PATH"],
                   "remote_prefix": env["MEDIA_REMOTE_ARTIFACT_PREFIX"]})
    return result
