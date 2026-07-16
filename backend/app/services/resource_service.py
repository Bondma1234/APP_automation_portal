"""资源与系统模块业务逻辑：设备 / 应用 / 定时调度 / 系统设置 / 成员。"""
import json
import re
import subprocess
from contextlib import closing
from datetime import datetime
from typing import Callable

from .. import db


# ---------------- 设备 ----------------
_SYSTEM_RUNTIME_FIELDS = (
    "platform", "android_version", "api_level", "os", "model", "manufacturer",
    "device_brand", "resolution", "automotive", "system_checked_at",
)


def _adb_read(serial: str, *args: str, timeout: int = 10) -> tuple[int, str]:
    """执行只读 ADB 查询并统一解码；设备探测不会修改 Android 系统状态。"""
    try:
        proc = subprocess.run(
            ["adb", "-s", serial, *args], capture_output=True, timeout=timeout)
        output = (proc.stdout + proc.stderr).decode("utf-8", errors="replace").strip()
        return proc.returncode, output
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, f"{type(exc).__name__}: {exc}"


def collect_device_runtime(
        serial: str,
        adb_runner: Callable[..., tuple[int, str]] | None = None) -> dict:
    """采集设备只读系统画像，供轻量探活和执行前预检复用。

    ``adb_runner`` 允许预检注入支持取消的 ADB 调用，也让契约测试无需连接真机。
    返回字段与 ``/api/devices[].runtime`` 保持一致。
    """
    run = adb_runner or (lambda *args, timeout=10: _adb_read(
        serial, *args, timeout=timeout))

    def prop(name: str) -> str | None:
        rc, value = run("shell", "getprop", name, timeout=10)
        value = value.strip()
        return value if rc == 0 and value else None

    android_version = prop("ro.build.version.release")
    api_raw = prop("ro.build.version.sdk")
    manufacturer = prop("ro.product.manufacturer")
    device_brand = prop("ro.product.brand")
    model = prop("ro.product.model")

    rc, feature_text = run("shell", "pm", "list", "features", timeout=15)
    automotive = ("feature:android.hardware.type.automotive" in feature_text
                  if rc == 0 else None)
    platform = "AAOS" if automotive is True else ("Android" if automotive is False else None)

    rc, size_text = run("shell", "wm", "size", timeout=10)
    sizes = re.findall(r"\b(\d+)x(\d+)\b", size_text) if rc == 0 else []
    resolution = f"{sizes[-1][0]}×{sizes[-1][1]}" if sizes else None
    api_level = int(api_raw) if api_raw and api_raw.isdigit() else None
    os_name = f"{platform or 'Android'} {android_version}" if android_version else platform
    return {
        "platform": platform,
        "android_version": android_version,
        "api_level": api_level,
        "os": os_name,
        "model": model,
        "manufacturer": manufacturer,
        "device_brand": device_brand,
        "resolution": resolution,
        "automotive": automotive,
        "system_checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def _json_object(raw: str | None) -> dict:
    try:
        value = json.loads(raw) if raw else {}
        return value if isinstance(value, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _newest_system_runtime(*runtimes: dict) -> dict:
    """选择最近一次预检或探活采集的设备画像。ISO 秒级时间可直接排序。"""
    return max(runtimes, key=lambda item: item.get("system_checked_at") or "", default={})


def list_devices() -> list:
    """台架列表；静态资产和最近一次只读设备画像分层返回。"""
    with closing(db.get_conn()) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY id")]
    # 延迟导入避免 run_service -> resource_service 的循环依赖。
    try:
        from . import run_service
        runtime = run_service.device_runtime_states()
    except Exception:
        runtime = {}
    for row in rows:
        preflight = _json_object(row.pop("last_preflight_json", None))
        probe = _json_object(row.pop("last_probe_json", None))
        row["last_preflight"] = preflight or None
        row["last_probe"] = probe or None
        preflight_runtime = (row["last_preflight"] or {}).get("runtime") or {}
        preflight_device = (row["last_preflight"] or {}).get("device") or {}
        probe_runtime = (row["last_probe"] or {}).get("runtime") or {}
        system_runtime = _newest_system_runtime(preflight_runtime, probe_runtime)
        row["runtime"] = {
            # devices.udid 是当前资产真值；历史预检中的 serial 仅为旧快照。
            "serial": row.get("udid") or preflight_device.get("serial"),
            "locale": preflight_runtime.get("locale"),
            "app_version": preflight_runtime.get("version"),
            "package": preflight_runtime.get("package"),
            "preflight_status": (row["last_preflight"] or {}).get("status"),
            "checked_at": (system_runtime.get("system_checked_at") or
                           (row["last_preflight"] or {}).get("checked_at")),
            "probe_status": (row["last_probe"] or {}).get("status"),
        }
        row["runtime"].update({key: system_runtime.get(key) for key in _SYSTEM_RUNTIME_FIELDS})
        row["configured"] = is_configured_serial(row.get("udid"))
        row["runtime_state"] = runtime.get(row.get("udid"), "idle")
    return rows


_PLACEHOLDER_SERIAL = re.compile(r"^(AUDI|PORSCHE|VW|BMW|BENZ)-", re.I)


def is_configured_serial(serial: str | None) -> bool:
    """拒绝原型种子里的资产编号；真实 adb serial 可为 IP:port、USB id 或 emulator-*。"""
    value = (serial or "").strip()
    return bool(value and not _PLACEHOLDER_SERIAL.match(value) and not any(c.isspace() for c in value))


def get_devices(device_ids: list[int]) -> list[dict]:
    """按请求顺序解析设备；新执行流只信任 devices.udid，不读取品牌硬编码。"""
    if not device_ids:
        return []
    unique_ids = list(dict.fromkeys(int(i) for i in device_ids))
    placeholders = ",".join("?" for _ in unique_ids)
    with closing(db.get_conn()) as conn:
        found = {r["id"]: dict(r) for r in conn.execute(
            f"SELECT * FROM devices WHERE id IN ({placeholders})", unique_ids)}
    missing = [i for i in unique_ids if i not in found]
    if missing:
        raise ValueError(f"设备不存在：{', '.join(map(str, missing))}")
    rows = [found[i] for i in unique_ids]
    invalid = [r["name"] for r in rows if not is_configured_serial(r.get("udid"))]
    if invalid:
        raise ValueError(f"设备尚未配置真实 adb serial：{'、'.join(invalid)}")
    return rows


def create_device(name: str, brand: str, udid: str, expected_locale: str | None = None) -> dict:
    if not is_configured_serial(udid):
        raise ValueError("udid 必须填写真实 adb serial，不能使用台架资产占位编号")
    with closing(db.get_conn()) as conn:
        if conn.execute("SELECT 1 FROM devices WHERE udid = ?", (udid.strip(),)).fetchone():
            raise ValueError("该 adb serial 已登记")
        cur = conn.execute(
            "INSERT INTO devices(name,brand,udid,resolution,os,online,agent_ready,expected_locale)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (name.strip(), brand.strip(), udid.strip(), "—", "—", 0, 0,
             (expected_locale or "").strip() or None))
        conn.commit()
        return {"id": cur.lastrowid}


def update_device(device_id: int, *, name: str | None, brand: str | None,
                  udid: str, expected_locale: str | None) -> None:
    if not is_configured_serial(udid):
        raise ValueError("udid 必须填写真实 adb serial，不能使用台架资产占位编号")
    with closing(db.get_conn()) as conn:
        current = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
        if not current:
            raise ValueError("设备不存在")
        new_serial = udid.strip()
        duplicate = conn.execute("SELECT id FROM devices WHERE udid = ? AND id != ?",
                                 (new_serial, device_id)).fetchone()
        if duplicate:
            raise ValueError("该 adb serial 已被其他设备使用")
        serial_changed = new_serial != (current["udid"] or "").strip()
        values = (
            (name or current["name"]).strip(),
            (brand or current["brand"]).strip(),
            new_serial,
            (expected_locale.strip() if expected_locale is not None else
             current["expected_locale"]) or None,
            device_id,
        )
        if serial_changed:
            # 设备身份变化后，旧设备的探活/预检画像不能泄漏到新 serial。
            conn.execute(
                "UPDATE devices SET name=?, brand=?, udid=?, expected_locale=?, "
                "online=0, agent_ready=0, last_preflight_json=NULL, last_probe_json=NULL "
                "WHERE id=?",
                values,
            )
        else:
            # 仅重命名或调整语言时保留仍属于同一台设备的历史画像。
            conn.execute(
                "UPDATE devices SET name=?, brand=?, udid=?, expected_locale=?, "
                "online=0, agent_ready=0 WHERE id=?",
                values,
            )
        conn.commit()


def save_device_preflight(device_id: int, payload: dict, online: bool, agent_ready: bool) -> None:
    with closing(db.get_conn()) as conn:
        conn.execute("UPDATE devices SET last_preflight_json=?, online=?, agent_ready=? WHERE id=?",
                     (json.dumps(payload, ensure_ascii=False), int(online), int(agent_ready), device_id))
        conn.commit()


def probe_device(device_id: int) -> dict:
    """轻量探活，并只读采集 Android/AAOS 系统画像。"""
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
        if not row:
            raise ValueError("设备不存在")
        device = dict(row)
        serial = device["udid"]
    if not is_configured_serial(serial):
        raise ValueError("请先配置真实 adb serial")
    try:
        if ":" in serial:
            subprocess.run(["adb", "connect", serial], capture_output=True, timeout=10)
        proc = subprocess.run(["adb", "-s", serial, "get-state"], capture_output=True, timeout=10)
        state = proc.stdout.decode("utf-8", errors="replace").strip()
        online = proc.returncode == 0 and state == "device"
        detail = state or proc.stderr.decode("utf-8", errors="replace").strip() or "无响应"
    except (OSError, subprocess.SubprocessError) as exc:
        online, detail = False, f"{type(exc).__name__}: {exc}"
    previous_probe = _json_object(device.get("last_probe_json"))
    previous_runtime = previous_probe.get("runtime") or {}
    current_runtime = collect_device_runtime(serial) if online else {}
    # 某个 getprop 短暂失败时保留上次已知值，但总是刷新探测时间和在线状态。
    merged_runtime = dict(previous_runtime)
    merged_runtime.update({key: value for key, value in current_runtime.items()
                           if value is not None})
    checked_at = datetime.now().isoformat(timespec="seconds")
    merged_runtime["system_checked_at"] = checked_at
    merged_runtime["system_online"] = online
    probe = {
        "status": "passed" if online else "failed",
        "checked_at": checked_at,
        "state": detail,
        "device": {"id": device_id, "name": device.get("name"),
                   "brand": device.get("brand"), "serial": serial},
        "runtime": merged_runtime,
    }
    with closing(db.get_conn()) as conn:
        conn.execute("UPDATE devices SET online=?, agent_ready=?, last_probe_json=? WHERE id=?",
                     (int(online), int(online), json.dumps(probe, ensure_ascii=False), device_id))
        conn.commit()
    return {"online": online, "agent_ready": online, "state": detail, "serial": serial,
            "runtime": merged_runtime, "checked_at": checked_at}


# ---------------- 应用 ----------------
def list_apps() -> list:
    """被测 App 登记表；「用例」列实时统计 cases 表，不落库。"""
    with closing(db.get_conn()) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM apps ORDER BY id")]
        for r in rows:
            r["case_count"] = conn.execute(
                "SELECT COUNT(*) FROM cases WHERE app = ?", (r["name"],)).fetchone()[0]
    return rows


def create_app(name: str, package: str, activity: str, version: str, account: str):
    """接入新被测 App；App 名重复时抛 ValueError（前端 toast）。"""
    with closing(db.get_conn()) as conn:
        if conn.execute("SELECT 1 FROM apps WHERE name = ?", (name,)).fetchone():
            raise ValueError("App 名称已存在")
        conn.execute(
            "INSERT INTO apps(name,package,activity,version,account) VALUES(?,?,?,?,?)",
            (name, package, activity or "—", version or "—", account or "—"))
        conn.commit()


# ---------------- 定时调度 ----------------
def list_schedules() -> list:
    with closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM schedules ORDER BY id")]


def toggle_schedule(sid: int) -> bool:
    """启停开关：翻转 enabled 并持久化，返回新状态。真正的 cron 触发接 APScheduler 时实现。"""
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT enabled FROM schedules WHERE id = ?", (sid,)).fetchone()
        if not row:
            raise ValueError("计划不存在")
        new = 0 if row["enabled"] else 1
        conn.execute("UPDATE schedules SET enabled = ? WHERE id = ?", (new, sid))
        conn.commit()
        return bool(new)


# ---------------- 系统设置 ----------------
def get_settings() -> dict:
    with closing(db.get_conn()) as conn:
        kv = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM settings")}
    return {"webhook": kv.get("webhook", ""),
            "notify_fail": kv.get("notify_fail") == "1",
            "notify_daily": kv.get("notify_daily") == "1"}


def save_settings(webhook: str, notify_fail: bool, notify_daily: bool):
    with closing(db.get_conn()) as conn:
        for k, v in (("webhook", webhook),
                     ("notify_fail", "1" if notify_fail else "0"),
                     ("notify_daily", "1" if notify_daily else "0")):
            conn.execute("INSERT INTO settings(key,value) VALUES(?,?)"
                         " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, v))
        conn.commit()


def list_members() -> list:
    with closing(db.get_conn()) as conn:
        return [{"name": r["name"], "role": r["role"]}
                for r in conn.execute("SELECT * FROM users ORDER BY id")]


def check_login(username: str, password: str):
    """最简登录校验（原型阶段）；返回用户信息或 None。正式接 JWT 时替换此处。"""
    with closing(db.get_conn()) as conn:
        row = conn.execute("SELECT name, role FROM users WHERE username=? AND password=?",
                           (username, password)).fetchone()
        return dict(row) if row else None
