"""真机执行前的只读/低风险环境预检。

预检不会把环境问题伪装成测试失败：任一必需项失败，调用方将整列标记为
``blocked``。XML 使用 job 唯一路径，避免并发任务争抢固定远端文件。
"""
from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime

from .. import config
from . import resource_service


class PreflightCancelled(RuntimeError):
    """环境预检收到 job 取消信号。"""


def _raise_if_cancelled(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise PreflightCancelled("用户终止执行")


def _wait(seconds: float, cancel_event=None) -> None:
    if cancel_event is not None:
        if cancel_event.wait(seconds):
            raise PreflightCancelled("用户终止执行")
    else:
        time.sleep(seconds)


def _run(args: list[str], timeout: int = 20, cancel_event=None) -> tuple[int, str]:
    _raise_if_cancelled(cancel_event)
    try:
        proc = subprocess.run(args, capture_output=True, timeout=timeout)
        text = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
        _raise_if_cancelled(cancel_event)
        return proc.returncode, text
    except (OSError, subprocess.SubprocessError) as exc:
        _raise_if_cancelled(cancel_event)
        return -1, f"{type(exc).__name__}: {exc}"


def _adb(serial: str, *args: str, timeout: int = 20, cancel_event=None) -> tuple[int, str]:
    return _run(["adb", "-s", serial, *args], timeout=timeout,
                cancel_event=cancel_event)


def _check(name: str, status: str, detail: str, *, required: bool = True,
           actual: str | None = None, expected: str | None = None) -> dict:
    return {"name": name, "status": status, "required": required, "detail": detail,
            "actual": actual, "expected": expected}


def _locale_matches(actual: str, expected: str) -> bool:
    norm_actual = actual.lower().replace("_", "-")
    norm_expected = expected.lower().replace("_", "-")
    return norm_actual == norm_expected or norm_actual.startswith(norm_expected + "-") \
        or norm_expected.startswith(norm_actual + "-")


def _home_markers_match(xml_text: str, runtime: dict) -> tuple[bool, str]:
    """验证首页必需标志组，并排除初始化/阻塞页标志。

    ``home_token_groups`` 中每一组至少命中一个 token；组与组之间是 AND。
    未声明分组的旧适配器继续沿用 ``home_tokens`` 的 OR 语义。
    """
    groups = runtime.get("home_token_groups") or []
    legacy_tokens = runtime.get("home_tokens") or []
    forbidden = runtime.get("home_forbidden_tokens") or []
    missing: list[str] = []
    if groups:
        missing = ["/".join(group) for group in groups
                   if not any(token in xml_text for token in group)]
        required_ok = not missing
    else:
        required_ok = not legacy_tokens or any(token in xml_text for token in legacy_tokens)
    forbidden_hits = [token for token in forbidden if token in xml_text]
    detail_parts = []
    if missing:
        detail_parts.append(f"缺少 {'、'.join(missing)}")
    if forbidden_hits:
        detail_parts.append(f"仍处于 {'、'.join(forbidden_hits)}")
    return required_ok and not forbidden_hits, "；".join(detail_parts) or "关键控件完整"


def run_preflight(target: dict, runtime: dict, job_id: str, column: int,
                  cancel_event=None) -> dict:
    """检查 adb/package/version/locale/license/account/XML/home 并返回可持久化快照。"""
    serial = resource_service.normalize_adb_serial(target["serial"])
    checks: list[dict] = []
    package = runtime.get("package") or ""
    expected_locale = target.get("expected_locale") or runtime.get("expected_locale") or ""
    expected_version = runtime.get("expected_version") or ""
    remote_xml = f"/sdcard/jdo_{job_id}_{column}_preflight.xml"

    if ":" in serial:
        _run(["adb", "connect", serial], timeout=10, cancel_event=cancel_event)
    rc, state = _adb(serial, "get-state", timeout=10, cancel_event=cancel_event)
    online = rc == 0 and state.strip().endswith("device")
    checks.append(_check("adb", "passed" if online else "failed",
                         "设备在线" if online else f"adb 不可用：{state or '无响应'}",
                         actual=state or None, expected="device"))

    xml_text = ""
    actual_version = ""
    actual_locale = ""
    foreground = ""
    device_runtime: dict = {}
    if online:
        device_runtime = resource_service.collect_device_runtime(
            serial,
            adb_runner=lambda *args, timeout=10: _adb(
                serial, *args, timeout=timeout, cancel_event=cancel_event),
        )
        if package:
            rc, output = _adb(serial, "shell", "pm", "path", package,
                              cancel_event=cancel_event)
            installed = rc == 0 and "package:" in output
            checks.append(_check("package", "passed" if installed else "failed",
                                 f"已安装 {package}" if installed else f"未安装 {package}",
                                 actual=package if installed else None, expected=package))
        else:
            installed = False
            checks.append(_check("package", "failed", "未能从资产或应用登记中解析包名"))

        if installed:
            _, dump = _adb(serial, "shell", "dumpsys", "package", package, timeout=30,
                           cancel_event=cancel_event)
            match = re.search(r"\bversionName=([^\s]+)", dump)
            actual_version = match.group(1) if match else "unknown"
            mismatch = bool(expected_version and expected_version not in ("—", actual_version))
            checks.append(_check(
                "app_version", "failed" if mismatch else "passed",
                (f"版本不匹配：{actual_version}" if mismatch else f"当前版本 {actual_version}"),
                actual=actual_version, expected=expected_version or None))
        else:
            checks.append(_check("app_version", "not_run", "包不存在，无法读取版本"))

        _, actual_locale = _adb(serial, "shell", "getprop", "persist.sys.locale",
                                cancel_event=cancel_event)
        if not actual_locale:
            _, actual_locale = _adb(serial, "shell", "getprop", "ro.product.locale",
                                    cancel_event=cancel_event)
        locale_ok = bool(actual_locale) and (not expected_locale or
                                              _locale_matches(actual_locale, expected_locale))
        checks.append(_check(
            "locale", "passed" if locale_ok else "failed",
            (f"locale={actual_locale}" if locale_ok else
             f"locale={actual_locale or 'unknown'}，脚本期望 {expected_locale or '可识别 locale'}"),
            actual=actual_locale or None, expected=expected_locale or None))

        if installed:
            launch_action = runtime.get("launch_action")
            component = runtime.get("component")
            if launch_action:
                launch_cmd = ("shell", "am", "start", "-W", "-a", launch_action)
            elif component:
                launch_cmd = ("shell", "am", "start", "-W", "-n", component)
            else:
                launch_cmd = ("shell", "monkey", "-p", package, "-c",
                              "android.intent.category.LAUNCHER", "1")
            _adb(serial, *launch_cmd, timeout=30, cancel_event=cancel_event)
            # ``am start -W`` 返回时 Activity 已创建，但车机首页的数据绑定和
            # accessibility 树常常仍在切换；立即 dump 会高概率得到 null root。
            # 给首帧一个很短的稳定窗口，比连续启动三个 uiautomator 进程更可靠。
            _wait(3, cancel_event)

        # 唯一远端 XML：预检完成即删除，任何任务之间都不会共享。
        dump_result, rc = "", -1
        for attempt in range(3):
            xml_text = ""
            _adb(serial, "shell", "rm", "-f", remote_xml, cancel_event=cancel_event)
            dump_args = ["shell", "uiautomator", "dump"]
            if attempt < 2:
                dump_args.append("--compressed")
            dump_args.append(remote_xml)
            rc, dump_result = _adb(serial, *dump_args, timeout=30,
                                   cancel_event=cancel_event)
            if rc == 0:
                rc, xml_text = _adb(serial, "shell", "cat", remote_xml, timeout=15,
                                    cancel_event=cancel_event)
            marker_ok, _ = _home_markers_match(xml_text, runtime)
            if rc == 0 and "<hierarchy" in xml_text and marker_ok:
                break
            if attempt < 2:
                _wait(2 + attempt, cancel_event)
        _adb(serial, "shell", "rm", "-f", remote_xml, cancel_event=cancel_event)
        xml_ok = rc == 0 and "<hierarchy" in xml_text and "</hierarchy>" in xml_text
        checks.append(_check("xml", "passed" if xml_ok else "failed",
                             "UI XML 可读取" if xml_ok else
                             f"UI XML 不可读取：{dump_result[-200:] if dump_result else '无输出'}"))

        _, foreground = _adb(serial, "shell", "dumpsys", "window", "windows", timeout=20,
                             cancel_event=cancel_event)
        foreground_ok = bool(package and package in foreground)
        token_ok, marker_detail = _home_markers_match(xml_text, runtime)
        home_ok = xml_ok and foreground_ok and token_ok
        checks.append(_check(
            "home", "passed" if home_ok else "failed",
            "首页前台状态与关键控件正常" if home_ok else
            f"首页未就绪（前台包={'是' if foreground_ok else '否'}，{marker_detail}）",
            actual=package if foreground_ok else None, expected=package or None))

        expired = re.search(r"license\s*expired|licen[cs]e\s*invalid|许可证.{0,8}过期|授权.{0,8}过期",
                            xml_text, re.I)
        checks.append(_check("license", "failed" if expired else "passed",
                             "发现许可证失效提示" if expired else "未发现许可证失效提示",
                             required=True))

        login_prompt = re.search(r"扫码登录|立即登录|请登录|sign\s*in|log\s*in", xml_text, re.I)
        account_required = bool(runtime.get("account_required"))
        if account_required and login_prompt:
            account_status, detail = "failed", "当前为未登录态，但所选节点要求登录账号"
        elif login_prompt:
            account_status, detail = "warning", "当前可能未登录；账号型节点应由 pytest 跳过"
        else:
            account_status, detail = "passed", "未发现未登录阻断提示"
        checks.append(_check("account", account_status, detail, required=account_required))
    else:
        for name in ("package", "app_version", "locale", "xml", "home", "license", "account"):
            checks.append(_check(name, "not_run", "设备不在线，未执行该项"))

    blocked = any(c["required"] and c["status"] == "failed" for c in checks)
    failed_required = [f"{c['name']}: {c['detail']}" for c in checks
                       if c["required"] and c["status"] == "failed"]
    reason = "；".join(failed_required)
    checked_at = datetime.now().isoformat(timespec="seconds")
    runtime_snapshot = {"package": package, "version": actual_version or None,
                        "locale": actual_locale or None, **device_runtime}
    result = {
        "status": "blocked" if blocked else "passed",
        "summary": (f"环境预检未通过：{reason}" if blocked else
                    f"环境预检通过（{sum(c['status'] == 'passed' for c in checks)}/{len(checks)} 项）"),
        "reason": reason or None,
        "checked_at": checked_at,
        "device": {"id": target.get("id"), "name": target.get("name"),
                   "brand": target.get("brand"), "serial": serial},
        "runtime": runtime_snapshot,
        "checks": checks,
        "remote_xml": remote_xml,
    }
    if target.get("id") is not None:
        resource_service.save_device_preflight(target["id"], result, online=online,
                                                agent_ready=not blocked)
    return result
