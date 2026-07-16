"""设备资产迁移与只读 Android/AAOS 画像契约测试。"""
from __future__ import annotations

import json
from contextlib import closing

import pytest

from backend.app import config, db
from backend.app.services import preflight_service, resource_service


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


def test_new_database_seeds_real_32_as_primary_device(isolated_paths):
    db.init_db()

    with closing(db.get_conn()) as conn:
        primary = conn.execute("SELECT * FROM devices WHERE id=1").fetchone()
        managed = conn.execute(
            "SELECT udid,COUNT(*) AS amount FROM devices "
            "WHERE udid IN ('192.0.2.32:5555','192.0.2.89:5555') GROUP BY udid"
        ).fetchall()
        placeholders = conn.execute(
            "SELECT online,agent_ready FROM devices "
            "WHERE udid IN ('PORSCHE-CAYENNE-002','VW-ID6-IVI-003')"
        ).fetchall()

    assert primary["name"] == "OneInfo 奥迪台架 (.32)"
    assert primary["udid"] == "192.0.2.32:5555"
    assert primary["resolution"] == "1920×816"
    assert primary["os"] == "AAOS 14"
    assert primary["expected_locale"] == "zh-CN"
    assert {row["udid"]: row["amount"] for row in managed} == {
        "192.0.2.32:5555": 1,
        "192.0.2.89:5555": 1,
    }
    assert placeholders and all(row["online"] == 0 and row["agent_ready"] == 0
                                for row in placeholders)


def test_existing_database_gets_managed_assets_once_and_preserves_user_fields(isolated_paths):
    """旧库补齐资产时只刷新兜底画像，不覆盖用户维护的名称和品牌。"""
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
            ("已有设备", "大众", "existing-usb", "1280×720", "Android 12", 0, 0),
        )
        conn.execute(
            "INSERT INTO devices(name,brand,udid,resolution,os,online,agent_ready)"
            " VALUES(?,?,?,?,?,?,?)",
            ("旧占位设备", "保时捷", "PORSCHE-LEGACY-001",
             "2560×980", "Android 11", 1, 1),
        )
        conn.execute(
            "INSERT INTO devices(name,brand,udid,resolution,os,online,agent_ready,expected_locale)"
            " VALUES(?,?,?,?,?,?,?,?)",
            ("用户命名的 .32", "自定义品牌", "192.0.2.32:5555",
             "旧分辨率", "旧系统", 1, 1, ""),
        )
        conn.commit()

    db.init_db()
    db.init_db()  # 再跑一次验证幂等。

    with closing(db.get_conn()) as conn:
        original = conn.execute("SELECT * FROM devices WHERE udid='existing-usb'").fetchone()
        placeholder = conn.execute(
            "SELECT online,agent_ready FROM devices WHERE udid='PORSCHE-LEGACY-001'"
        ).fetchone()
        rows = conn.execute(
            "SELECT * FROM devices WHERE udid IN "
            "('192.0.2.32:5555','192.0.2.89:5555') ORDER BY udid"
        ).fetchall()
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(devices)")}
    assert original and original["name"] == "已有设备"
    assert placeholder["online"] == 0 and placeholder["agent_ready"] == 0
    assert len(rows) == 2
    by_serial = {row["udid"]: row for row in rows}
    row32 = by_serial["192.0.2.32:5555"]
    assert row32["name"] == "用户命名的 .32"
    assert row32["brand"] == "自定义品牌"
    assert row32["resolution"] == "1920×816"
    assert row32["os"] == "AAOS 14"
    assert row32["expected_locale"] == "zh-CN"
    row89 = by_serial["192.0.2.89:5555"]
    assert row89["name"] == "OneInfo 奥迪台架 (.89)"
    assert row89["brand"] == "奥迪"
    assert row89["resolution"] == "1920×816"
    assert row89["os"] == "AAOS 14"
    assert row89["expected_locale"] == "zh-CN"
    assert "last_probe_json" in columns


def test_list_devices_prefers_current_serial_over_stale_preflight(isolated_paths):
    db.init_db()
    with closing(db.get_conn()) as conn:
        conn.execute(
            "UPDATE devices SET last_preflight_json=? WHERE id=1",
            (json.dumps({
                "status": "passed",
                "device": {"serial": "stale-serial"},
                "runtime": {"system_checked_at": "2026-07-13T10:00:00"},
            }),),
        )
        conn.commit()

    primary = next(item for item in resource_service.list_devices() if item["id"] == 1)

    assert primary["udid"] == "192.0.2.32:5555"
    assert primary["runtime"]["serial"] == "192.0.2.32:5555"


def test_update_device_only_clears_snapshots_when_serial_changes(isolated_paths):
    db.init_db()
    preflight = json.dumps({"status": "passed", "device": {"serial": "192.0.2.32:5555"}})
    probe = json.dumps({"status": "passed", "runtime": {"model": "MMI"}})
    with closing(db.get_conn()) as conn:
        conn.execute(
            "UPDATE devices SET last_preflight_json=?,last_probe_json=? WHERE id=1",
            (preflight, probe),
        )
        conn.commit()

    resource_service.update_device(
        1, name="同设备新名称", brand=None,
        udid="192.0.2.32:5555", expected_locale=None,
    )
    with closing(db.get_conn()) as conn:
        same_device = conn.execute(
            "SELECT last_preflight_json,last_probe_json FROM devices WHERE id=1"
        ).fetchone()
    assert same_device["last_preflight_json"] == preflight
    assert same_device["last_probe_json"] == probe

    resource_service.update_device(
        1, name=None, brand=None, udid="192.0.2.90:5555", expected_locale=None,
    )
    with closing(db.get_conn()) as conn:
        changed_device = conn.execute(
            "SELECT udid,last_preflight_json,last_probe_json FROM devices WHERE id=1"
        ).fetchone()
    assert changed_device["udid"] == "192.0.2.90:5555"
    assert changed_device["last_preflight_json"] is None
    assert changed_device["last_probe_json"] is None


def test_probe_persists_system_runtime_separately_and_list_devices_uses_it(
        isolated_paths, monkeypatch):
    db.init_db()
    with closing(db.get_conn()) as conn:
        row = conn.execute(
            "SELECT id FROM devices WHERE udid='192.0.2.89:5555'").fetchone()
        device_id = row["id"]
        preflight = {
            "status": "passed",
            "checked_at": "2026-07-13T10:00:00",
            "device": {"id": device_id, "serial": "192.0.2.89:5555"},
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
