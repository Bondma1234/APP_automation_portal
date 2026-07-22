"""设备资产迁移与只读 Android/AAOS 画像契约测试。"""
from __future__ import annotations

import json
from contextlib import closing

import pytest
from fastapi import HTTPException

from backend.app import config, db
from backend.app.api import resources as resource_api
from backend.app.services import preflight_service, resource_service
from backend.app.services import run_service


@pytest.fixture()
def isolated_paths(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "jdo.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", data / "uploads")
    monkeypatch.setattr(config, "PROGRESS_DIR", data / "progress")
    monkeypatch.setattr(config, "RUN_WORK_DIR", data / "runs")
    return data


def test_collect_device_runtime_reads_aaos_properties_and_normalizes_resolution():
    responses = {
        ("shell", "getprop", "ro.build.version.release"): (0, "14\n"),
        ("shell", "getprop", "ro.build.version.sdk"): (0, "34\n"),
        ("shell", "getprop", "ro.product.manufacturer"): (0, "Harman\n"),
        ("shell", "getprop", "ro.product.brand"): (0, "AUDI\n"),
        ("shell", "getprop", "ro.product.model"): (0, "MMI\n"),
        ("shell", "pm", "list", "features"): (
            0,
            "feature:android.hardware.bluetooth\n"
            "feature:android.hardware.type.automotive\n",
        ),
        ("shell", "wm", "size"): (
            0, "Physical size: 1920x1080\nOverride size: 1920x816\n"),
    }
    calls: list[tuple[str, ...]] = []

    def fake_adb(*args, timeout=10):
        calls.append(tuple(args))
        return responses[tuple(args)]

    runtime = resource_service.collect_device_runtime("serial-1", adb_runner=fake_adb)

    assert runtime == {
        "platform": "AAOS",
        "android_version": "14",
        "api_level": 34,
        "os": "AAOS 14",
        "model": "MMI",
        "manufacturer": "Harman",
        "device_brand": "AUDI",
        "resolution": "1920×816",
        "automotive": True,
        "system_checked_at": runtime["system_checked_at"],
    }
    assert runtime["system_checked_at"]
    assert set(calls) == set(responses)


def test_new_database_does_not_seed_any_device(isolated_paths):
    db.init_db()

    with closing(db.get_conn()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0] == 0


@pytest.mark.parametrize(("raw", "normalized"), [
    ("198.51.100.110", "198.51.100.110:5555"),
    ("198.51.100.110:5566", "198.51.100.110:5566"),
    ("R58M1234ABC", "R58M1234ABC"),
    ("emulator-5554", "emulator-5554"),
])
def test_normalize_adb_serial(raw, normalized):
    assert resource_service.normalize_adb_serial(raw) == normalized


@pytest.mark.parametrize("raw", [
    "198.51.100.1110:5555",
    "198.51.100.110:0",
    "198.51.100.110:65536",
    "198.51.100.110:not-a-port",
    "198.51.100.110:5555:extra",
])
def test_normalize_adb_serial_rejects_invalid_ipv4_endpoint(raw):
    with pytest.raises(ValueError):
        resource_service.normalize_adb_serial(raw)


def test_create_device_normalizes_bare_ipv4_and_prevents_equivalent_duplicate(
        isolated_paths):
    db.init_db()
    device_id = resource_service.create_device(
        "奥迪 MMI 台架", "奥迪", "198.51.100.110")['id']

    with closing(db.get_conn()) as conn:
        stored = conn.execute("SELECT udid FROM devices WHERE id=?", (device_id,)).fetchone()
    assert stored["udid"] == "198.51.100.110:5555"

    with pytest.raises(ValueError, match="已登记"):
        resource_service.create_device(
            "重复台架", "奥迪", "198.51.100.110:5555")


def test_probe_connects_normalized_bare_ipv4_device(isolated_paths, monkeypatch):
    db.init_db()
    device_id = resource_service.create_device(
        "奥迪 MMI 台架", "奥迪", "198.51.100.110")['id']
    calls = []

    class Proc:
        returncode = 0
        stderr = b""

        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(command, **_kwargs):
        calls.append(command)
        return Proc(b"already connected\n" if command[1] == "connect" else b"device\n")

    monkeypatch.setattr(resource_service.subprocess, "run", fake_run)
    monkeypatch.setattr(resource_service, "collect_device_runtime", lambda _serial: {})

    result = resource_service.probe_device(device_id)

    assert result["online"] is True
    assert calls[0] == ["adb", "connect", "198.51.100.110:5555"]
    assert calls[1] == ["adb", "-s", "198.51.100.110:5555", "get-state"]


def test_existing_database_removes_placeholders_but_keeps_real_devices_and_reports(
        isolated_paths):
    """启动迁移只清展示资产；真实设备和已生成报告必须保留。"""
    isolated_paths.mkdir(parents=True, exist_ok=True)
    with closing(db.get_conn()) as conn:
        conn.executescript(db.SCHEMA)
        conn.execute(
            "INSERT INTO users(username,password,name,role) VALUES(?,?,?,?)",
            ("old-admin", "x", "旧管理员", "管理员"),
        )
        conn.execute(
            "INSERT INTO devices(name,brand,udid,resolution,os,online,agent_ready)"
            " VALUES(?,?,?,?,?,?,?)",
            ("网络设备 fixture", "奥迪", "198.51.100.32:5555", "1920×816", "AAOS 14", 1, 1),
        )
        real_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            "INSERT INTO devices(name,brand,udid,resolution,os,online,agent_ready)"
            " VALUES(?,?,?,?,?,?,?)",
            ("真实 USB 设备", "大众", "R58M1234ABC", "1280×720", "Android 12", 0, 0),
        )
        placeholder_rows = [
            ("奥迪占位", "奥迪", "AUDI-A8-IVI-001"),
            ("保时捷占位", "保时捷", "PORSCHE-CAYENNE-002"),
            ("大众占位", "大众", "VW-ID6-IVI-003"),
            ("旧前缀占位", "保时捷", "PORSCHE-LEGACY-001"),
            ("文档地址", "奥迪", "192.0.2.32:5555"),
        ]
        conn.executemany(
            "INSERT INTO devices(name,brand,udid,resolution,os,online,agent_ready,expected_locale)"
            " VALUES(?,?,?,?,?,?,?,?)",
            [(name, brand, serial, "—", "—", 1, 1, None)
             for name, brand, serial in placeholder_rows],
        )
        placeholder_id = conn.execute(
            "SELECT id FROM devices WHERE udid='192.0.2.32:5555'"
        ).fetchone()[0]
        report_id = conn.execute(
            "INSERT INTO reports(task,device_id,device_name,device_serial) VALUES(?,?,?,?)",
            ("历史执行", placeholder_id, "文档地址", "192.0.2.32:5555"),
        ).lastrowid
        conn.execute(
            "INSERT INTO report_cases(report_id,case_id,name,result) VALUES(?,?,?,?)",
            (report_id, "CASE-1", "历史用例", "passed"),
        )
        conn.commit()

    db.init_db()
    db.init_db()  # 再跑一次验证清理幂等。

    with closing(db.get_conn()) as conn:
        rows = conn.execute("SELECT id,name,udid FROM devices ORDER BY id").fetchall()
        report = conn.execute(
            "SELECT device_id,device_name,device_serial FROM reports WHERE id=?", (report_id,)
        ).fetchone()
        case_count = conn.execute(
            "SELECT COUNT(*) FROM report_cases WHERE report_id=?", (report_id,)
        ).fetchone()[0]
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(devices)")}

    assert len(rows) == 2
    assert {row["udid"] for row in rows} == {"198.51.100.32:5555", "R58M1234ABC"}
    assert next(row for row in rows if row["id"] == real_id)["name"] == "网络设备 fixture"
    assert report["device_id"] == placeholder_id
    assert report["device_name"] == "文档地址"
    assert report["device_serial"] == "192.0.2.32:5555"
    assert case_count == 1
    assert "last_probe_json" in columns


def test_list_devices_prefers_current_serial_over_stale_preflight(isolated_paths):
    db.init_db()
    device_id = resource_service.create_device(
        "测试台架", "奥迪", "198.51.100.32:5555", "zh-CN")["id"]
    with closing(db.get_conn()) as conn:
        conn.execute(
            "UPDATE devices SET last_preflight_json=? WHERE id=?",
            (json.dumps({
                "status": "passed",
                "device": {"serial": "stale-serial"},
                "runtime": {"system_checked_at": "2026-07-13T10:00:00"},
            }), device_id),
        )
        conn.commit()

    primary = next(item for item in resource_service.list_devices()
                   if item["id"] == device_id)

    assert primary["udid"] == "198.51.100.32:5555"
    assert primary["runtime"]["serial"] == "198.51.100.32:5555"


def test_update_device_only_clears_snapshots_when_serial_changes(isolated_paths):
    db.init_db()
    device_id = resource_service.create_device(
        "测试台架", "奥迪", "198.51.100.32:5555", "zh-CN")["id"]
    preflight = json.dumps({"status": "passed", "device": {"serial": "198.51.100.32:5555"}})
    probe = json.dumps({"status": "passed", "runtime": {"model": "MMI"}})
    with closing(db.get_conn()) as conn:
        conn.execute(
            "UPDATE devices SET last_preflight_json=?,last_probe_json=? WHERE id=?",
            (preflight, probe, device_id),
        )
        conn.commit()

    resource_service.update_device(
        device_id, name="同设备新名称", brand=None,
        udid="198.51.100.32:5555", expected_locale=None,
    )
    with closing(db.get_conn()) as conn:
        same_device = conn.execute(
            "SELECT last_preflight_json,last_probe_json FROM devices WHERE id=?", (device_id,)
        ).fetchone()
    assert same_device["last_preflight_json"] == preflight
    assert same_device["last_probe_json"] == probe

    resource_service.update_device(
        device_id, name=None, brand=None, udid="198.51.100.90:5555", expected_locale=None,
    )
    with closing(db.get_conn()) as conn:
        changed_device = conn.execute(
            "SELECT udid,last_preflight_json,last_probe_json FROM devices WHERE id=?", (device_id,)
        ).fetchone()
    assert changed_device["udid"] == "198.51.100.90:5555"
    assert changed_device["last_preflight_json"] is None
    assert changed_device["last_probe_json"] is None


def test_create_and_update_device_persist_manual_resolution_and_os(isolated_paths):
    db.init_db()
    device_id = resource_service.create_device(
        "奥迪 MMI 台架", "奥迪", "R58M-PROFILE-001", "zh-CN",
        resolution="1920×816", os_name="Android 14 (AAOS)",
    )["id"]

    # 编辑时没有提交这两个字段，必须保留接入时的静态画像。
    resource_service.update_device(
        device_id, name="奥迪 MMI 台架 #1", brand=None,
        udid="R58M-PROFILE-001", expected_locale=None,
    )
    with closing(db.get_conn()) as conn:
        preserved = conn.execute(
            "SELECT name,resolution,os FROM devices WHERE id=?", (device_id,)
        ).fetchone()
    assert dict(preserved) == {
        "name": "奥迪 MMI 台架 #1",
        "resolution": "1920×816",
        "os": "Android 14 (AAOS)",
    }

    resource_service.update_device(
        device_id, name=None, brand=None, udid="R58M-PROFILE-001",
        expected_locale=None, resolution="2560×980", os_name="AAOS 15",
    )
    with closing(db.get_conn()) as conn:
        updated = conn.execute(
            "SELECT resolution,os FROM devices WHERE id=?", (device_id,)
        ).fetchone()
    assert dict(updated) == {"resolution": "2560×980", "os": "AAOS 15"}


def test_delete_device_preserves_historical_report_and_cases(isolated_paths, monkeypatch):
    db.init_db()
    device_id = resource_service.create_device(
        "待删除台架", "奥迪", "R58M-DELETE-001")["id"]
    with closing(db.get_conn()) as conn:
        report_id = conn.execute(
            "INSERT INTO reports(task,device_id,device_name,device_serial) VALUES(?,?,?,?)",
            ("历史回归", device_id, "待删除台架", "R58M-DELETE-001"),
        ).lastrowid
        conn.execute(
            "INSERT INTO report_cases(report_id,case_id,name,result) VALUES(?,?,?,?)",
            (report_id, "CASE-DELETE-1", "历史用例", "passed"),
        )
        conn.commit()
    monkeypatch.setattr(run_service, "device_runtime_states", lambda: {})

    result = resource_service.delete_device(device_id)

    assert result == {
        "ok": True, "id": device_id, "name": "待删除台架",
        "brand": "奥迪", "udid": "R58M-DELETE-001",
    }
    with closing(db.get_conn()) as conn:
        assert conn.execute(
            "SELECT 1 FROM devices WHERE id=?", (device_id,)).fetchone() is None
        report = conn.execute(
            "SELECT device_id,device_name,device_serial FROM reports WHERE id=?", (report_id,)
        ).fetchone()
        case_count = conn.execute(
            "SELECT COUNT(*) FROM report_cases WHERE report_id=?", (report_id,)
        ).fetchone()[0]
    assert dict(report) == {
        "device_id": device_id,
        "device_name": "待删除台架",
        "device_serial": "R58M-DELETE-001",
    }
    assert case_count == 1


@pytest.mark.parametrize("state,label", [
    ("queued", "排队中"), ("running", "执行中"), ("quarantined", "已隔离"),
])
def test_delete_device_rejects_active_or_quarantined_device(
        isolated_paths, monkeypatch, state, label):
    db.init_db()
    device_id = resource_service.create_device(
        "忙碌台架", "奥迪", "R58M-BUSY-001")["id"]
    monkeypatch.setattr(
        run_service, "device_runtime_states", lambda: {"R58M-BUSY-001": state})

    with pytest.raises(resource_service.DeviceBusyError, match=label):
        resource_service.delete_device(device_id)

    with closing(db.get_conn()) as conn:
        assert conn.execute(
            "SELECT 1 FROM devices WHERE id=?", (device_id,)).fetchone() is not None


def test_delete_device_api_maps_not_found_and_conflict(monkeypatch):
    def not_found(_device_id):
        raise resource_service.DeviceNotFoundError("设备不存在或已被删除")

    monkeypatch.setattr(resource_service, "delete_device", not_found)
    with pytest.raises(HTTPException) as not_found_exc:
        resource_api.delete_device(404)
    assert not_found_exc.value.status_code == 404

    def busy(_device_id):
        raise resource_service.DeviceBusyError("设备执行中，暂不能删除")

    monkeypatch.setattr(resource_service, "delete_device", busy)
    with pytest.raises(HTTPException) as conflict_exc:
        resource_api.delete_device(1)
    assert conflict_exc.value.status_code == 409


def test_probe_persists_system_runtime_separately_and_list_devices_uses_it(
        isolated_paths, monkeypatch):
    db.init_db()
    device_id = resource_service.create_device(
        "测试台架", "奥迪", "198.51.100.89:5555", "zh-CN")["id"]
    with closing(db.get_conn()) as conn:
        preflight = {
            "status": "passed",
            "checked_at": "2026-07-13T10:00:00",
            "device": {"id": device_id, "serial": "198.51.100.89:5555"},
            "runtime": {
                "package": "com.jidouauto.media",
                "version": "CL54.26.225",
                "locale": "zh-CN",
                "os": "AAOS 13",
                "system_checked_at": "2026-07-13T10:00:00",
            },
        }
        original_preflight_json = json.dumps(preflight, ensure_ascii=False)
        conn.execute(
            "UPDATE devices SET last_preflight_json=? WHERE id=?",
            (original_preflight_json, device_id),
        )
        conn.commit()

    class Proc:
        returncode = 0
        stdout = b"device\n"
        stderr = b""

    monkeypatch.setattr(resource_service.subprocess, "run", lambda *args, **kwargs: Proc())
    system_runtime = {
        "platform": "AAOS", "android_version": "14", "api_level": 34,
        "os": "AAOS 14", "model": "MMI", "manufacturer": "Harman",
        "device_brand": "AUDI", "resolution": "1920×816", "automotive": True,
        "system_checked_at": "2026-07-13T11:00:00",
    }
    monkeypatch.setattr(
        resource_service, "collect_device_runtime", lambda _serial: dict(system_runtime))

    response = resource_service.probe_device(device_id)

    assert response["online"] is True
    assert response["runtime"]["os"] == "AAOS 14"
    with closing(db.get_conn()) as conn:
        stored = conn.execute(
            "SELECT last_preflight_json,last_probe_json FROM devices WHERE id=?", (device_id,)
        ).fetchone()
    assert stored["last_preflight_json"] == original_preflight_json
    assert json.loads(stored["last_probe_json"])["runtime"]["resolution"] == "1920×816"

    listed = next(item for item in resource_service.list_devices() if item["id"] == device_id)
    assert listed["runtime"]["platform"] == "AAOS"
    assert listed["runtime"]["android_version"] == "14"
    assert listed["runtime"]["api_level"] == 34
    assert listed["runtime"]["model"] == "MMI"
    assert listed["runtime"]["manufacturer"] == "Harman"
    assert listed["runtime"]["device_brand"] == "AUDI"
    assert listed["runtime"]["resolution"] == "1920×816"
    assert listed["runtime"]["os"] == "AAOS 14"
    # 系统画像来自较新的 probe，应用上下文仍来自完整 preflight。
    assert listed["runtime"]["app_version"] == "CL54.26.225"
    assert listed["runtime"]["locale"] == "zh-CN"
    assert listed["last_probe"]["status"] == "passed"


def test_preflight_collects_and_persists_system_runtime(monkeypatch):
    profile = {
        "platform": "AAOS", "android_version": "14", "api_level": 34,
        "os": "AAOS 14", "model": "MMI", "manufacturer": "Harman",
        "device_brand": "AUDI", "resolution": "1920×816", "automotive": True,
        "system_checked_at": "2026-07-13T12:00:00",
    }
    collector_calls = []

    def fake_collector(serial, adb_runner=None):
        collector_calls.append((serial, adb_runner))
        return dict(profile)

    xml = (
        '<hierarchy><node resource-id="com.jidouauto.media:id/tabLayout" />'
        '<node resource-id="com.jidouauto.media:id/recyclerView" /></hierarchy>'
    )

    def fake_adb(_serial, *args, timeout=20, cancel_event=None):
        if args == ("get-state",):
            return 0, "device"
        if args[:3] == ("shell", "pm", "path"):
            return 0, "package:/system/app/Media.apk"
        if args[:3] == ("shell", "dumpsys", "package"):
            return 0, "versionName=CL54.26.225"
        if args == ("shell", "getprop", "persist.sys.locale"):
            return 0, "zh-CN"
        if args[:3] == ("shell", "uiautomator", "dump"):
            return 0, "UI hierchary dumped"
        if args[:2] == ("shell", "cat"):
            return 0, xml
        if args == ("shell", "dumpsys", "window", "windows"):
            return 0, "mCurrentFocus com.jidouauto.media/.Main"
        return 0, ""

    saved = {}
    monkeypatch.setattr(resource_service, "collect_device_runtime", fake_collector)
    monkeypatch.setattr(preflight_service, "_adb", fake_adb)
    monkeypatch.setattr(preflight_service, "_wait", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        resource_service,
        "save_device_preflight",
        lambda device_id, payload, online, agent_ready: saved.update(
            device_id=device_id, payload=payload, online=online, agent_ready=agent_ready),
    )

    result = preflight_service.run_preflight(
        {"id": 89, "name": "OneInfo 奥迪台架 (.89)", "brand": "奥迪",
         "serial": "USB-TEST", "expected_locale": "zh-CN"},
        {"package": "com.jidouauto.media",
         "launch_action": "com.jidouauto.media.kuwo.LAUNCH_INTENT",
         "home_token_groups": [["tabLayout"], ["recyclerView"]]},
        "job-profile", 0,
    )

    assert result["status"] == "passed"
    assert collector_calls and collector_calls[0][0] == "USB-TEST"
    assert callable(collector_calls[0][1])
    for key, value in profile.items():
        assert result["runtime"][key] == value
    assert result["runtime"]["version"] == "CL54.26.225"
    assert result["runtime"]["locale"] == "zh-CN"
    assert saved["device_id"] == 89
    assert saved["payload"] is result
    assert saved["online"] is True and saved["agent_ready"] is True
