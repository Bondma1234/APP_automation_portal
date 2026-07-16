"""测试报告业务逻辑：筛选查询 / 详情 / 导出。"""
import io
import json
from contextlib import closing

from openpyxl import Workbook

from .. import db
from . import allure_service


def list_reports(date_from: str = "", date_to: str = "", app: str = "",
                 brand: str = "", status: str = "") -> list:
    """按 日期范围 / App / 品牌 / 状态 筛选，附带用例明细（行展开用）。

    App 筛选口径与原型一致：「多 App」的汇总报告在任何 App 筛选下都保留。
    """
    sql, args = "SELECT * FROM reports", []
    cond = []
    if date_from:
        cond.append("substr(time, 1, 10) >= ?"); args.append(date_from)
    if date_to:
        cond.append("substr(time, 1, 10) <= ?"); args.append(date_to)
    if app and app != "全部 App":
        cond.append("(app = ? OR app = '多 App')"); args.append(app)
    if brand and brand != "全部品牌":
        cond.append("brand = ?"); args.append(brand)
    if status and status != "全部状态":
        cond.append("status = ?"); args.append(status)
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY id DESC"

    with closing(db.get_conn()) as conn:
        rows = [dict(r) for r in conn.execute(sql, args)]
        for r in rows:
            try:
                r["preflight"] = json.loads(r.get("preflight_json") or "null")
            except json.JSONDecodeError:
                r["preflight"] = None
            r.pop("preflight_json", None)
            runtime = (r.get("preflight") or {}).get("runtime") or {}
            r["locale"] = runtime.get("locale")
            r["app_version"] = runtime.get("version")
            r["package"] = runtime.get("package")
            r["cases"] = [dict(c) for c in conn.execute(
                "SELECT case_id,name,result,nodeid,error FROM report_cases "
                "WHERE report_id = ? ORDER BY rowid",
                (r["id"],))]
            normalized = [{"ok": "passed", "fail": "failed", "skip": "skipped"}.get(
                c["result"], c["result"]) for c in r["cases"]]
            r["functional_case_counts"] = {
                state: normalized.count(state) for state in
                ("passed", "failed", "skipped", "xfailed", "timeout", "blocked",
                 "not_run", "infrastructure_error", "cancelled")}
            for state, count in r["functional_case_counts"].items():
                r[f"functional_cases_{state}"] = count
    return rows


def delete_report(report_id: int) -> dict | None:
    """永久删除单条报告、用例明细和独占的 Allure 文件。

    数据库事务与 Allure 文件清理共用报告级锁：若后台正在生成则等待其结束后再清理；
    若删除先完成，队列里的旧任务会因数据库记录不存在而自然失败，不会把文件生成回来。
    """
    with allure_service.report_guard(report_id):
        with closing(db.get_conn()) as conn:
            report = conn.execute(
                "SELECT id, task FROM reports WHERE id = ?", (report_id,)).fetchone()
            if not report:
                return None
            conn.execute("DELETE FROM report_cases WHERE report_id = ?", (report_id,))
            conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
            conn.commit()
        cleanup = allure_service.remove_artifacts(report_id)
    return {"ok": True, "id": report_id, "task": report["task"], **cleanup}


def export_excel(**filters) -> bytes:
    """导出当前筛选的报告列表为 .xlsx。"""
    rows = list_reports(**filters)
    wb = Workbook()
    ws = wb.active
    ws.title = "测试报告"
    ws.append(["编号", "任务", "App", "品牌", "设备", "Serial", "pytest节点(完成/总数)",
               "功能用例(完成/总数)", "pytest通过", "pytest失败", "pytest跳过", "pytest XFail",
               "pytest超时", "pytest阻塞", "pytest未执行", "pytest基础设施错误",
               "pytest取消",
               "耗时", "结果", "时间", "触发"])
    for r in rows:
        ws.append([f"#{r['id']}", r["task"], r["app"], r["brand"], r.get("device_name"),
                   r.get("device_serial"),
                   f"{r.get('pytest_nodes_completed', 0)}/{r.get('pytest_nodes_total', 0)}",
                   f"{r.get('functional_cases_completed', 0)}/{r.get('functional_cases_total', r['total'])}",
                   r.get("passed_count", r["pass"]), r.get("failed_count", 0),
                   r.get("skipped_count", 0), r.get("xfailed_count", 0),
                   r.get("timeout_count", 0), r.get("blocked_count", 0),
                   r.get("not_run_count", 0), r.get("infrastructure_error_count", 0),
                   r.get("cancelled_count", 0),
                   r["dur"], r["status"], r["time"], r["trigger_type"]])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
