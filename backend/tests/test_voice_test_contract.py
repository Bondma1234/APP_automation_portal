"""语音子模块的迁移、判定和运行时边界契约。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.app import config
from backend.app.services import voice_test_service as service


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_voice_frontend_is_registered_in_main_platform_and_uses_same_origin_api():
    router = (PROJECT_ROOT / "frontend/js/router.js").read_text(encoding="utf-8")
    view = (PROJECT_ROOT / "frontend/js/views/voice.js").read_text(encoding="utf-8")
    app = (PROJECT_ROOT / "frontend/voice-test/app.js").read_text(encoding="utf-8")

    assert "['voice', '语音测试', 'ti-microphone']" in router
    assert "/voice-test/index.html?embedded=1" in view
    for endpoint in (
        "generate-corpus-audio",
        "domain-classification",
        "adb-devices",
        "real-voice-test",
        "reports",
    ):
        assert f'"/api/voice-test/{endpoint}' in app
    assert "localhost:8080" not in app
    assert "127.0.0.1:8080" not in app


def test_a2a_request_puts_selected_corpus_in_text_field():
    request = service.build_a2a_request({
        "currentText": "附件美食推荐",
        "requestId": "rpc-1",
        "contextId": "ctx-1",
        "userId": "user-1",
    })

    message = request["params"]["message"]
    assert request["method"] == "message/send"
    assert message["parts"] == [{"kind": "text", "text": "附件美食推荐"}]
    assert message["metadata"]["modelStrategy"] == "NLP_FLD_V2"
    assert message["metadata"]["user"]["userId"] == "user-1"


def test_domain_url_is_restricted_to_configured_hosts(monkeypatch):
    monkeypatch.setattr(config, "VOICE_DOMAIN_ALLOWED_HOSTS", ("plugin-approval.jdocloud.com",))
    assert service._validate_domain_url(
        "https://plugin-approval.jdocloud.com/diver/bailian/a2a"
    ).startswith("https://")
    with pytest.raises(service.VoiceTestError, match="白名单"):
        service._validate_domain_url("http://127.0.0.1:9999/internal")


def test_voice_result_requires_both_asr_and_expected_domain():
    evidence = {
        "asr": "推荐附近适合打发时间的地方",
        "intent": "rednote_interest_nearby",
        "domain": "REDNOTE",
        "slots": "",
        "responseText": "已为你推荐附近地点",
        "actionConfirmed": True,
        "vadStarted": True,
        "maxMicBytes": 4096,
        "maxPeakPercent": 18.0,
        "missingAispeechHost": False,
    }
    passed = service.evaluate_voice_result(
        evidence,
        "推荐附近适合打发时间的地方",
        "VEHICLE_COMMAND",
        "REDNOTE",
        "",
    )
    assert passed["pass"] is True
    assert passed["domainPass"] is True

    wrong_domain = service.evaluate_voice_result(
        {**evidence, "domain": "NAVIGATION"},
        "推荐附近适合打发时间的地方",
        "VEHICLE_COMMAND",
        "REDNOTE",
        "",
    )
    assert wrong_domain["pass"] is False
    assert "落域不匹配" in wrong_domain["reason"]

    missing_asr = service.evaluate_voice_result(
        {**evidence, "asr": ""},
        "推荐附近适合打发时间的地方",
        "VEHICLE_COMMAND",
        "REDNOTE",
        "",
    )
    assert missing_asr["pass"] is False
    assert "未采集到可核对的 ASR" in missing_asr["reason"]


def test_real_vehicle_run_plays_one_wake_and_one_selected_corpus(monkeypatch, tmp_path):
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    wake = tmp_path / "wake.mp3"
    command = tmp_path / "DOM-00001.mp3"
    wake.write_bytes(b"wake")
    command.write_bytes(b"command")
    played: list[Path] = []

    monkeypatch.setattr(config, "VOICE_TEST_EVIDENCE_DIR", evidence_dir)
    monkeypatch.setattr(service, "resolve_audio_file", lambda *_args: command)
    monkeypatch.setattr(service, "_ensure_wake_audio", lambda _text: wake)
    monkeypatch.setattr(service, "_play_audio", lambda path: played.append(path))
    monkeypatch.setattr(service.time, "sleep", lambda _seconds: None)

    log = (
        'Asr.TranscriptCompleted text="推荐附近适合打发时间的地方"\n'
        "backendDomain=A2aDomain(name=REDNOTE\n"
        'LlM.MessageEnd text="已为你推荐附近地点"\n'
    )

    def fake_run(command_args, **_kwargs):
        if "logcat" in command_args and "-d" in command_args:
            return log, ""
        return "", ""

    monkeypatch.setattr(service, "_run", fake_run)
    result = service.run_real_voice_test({
        "serial": "SERIAL-1",
        "utteranceId": "DOM-00001",
        "utteranceText": "推荐附近适合打发时间的地方",
        "audioFile": "assets/generated-audio/DOM-00001.mp3",
        "expectedDomain": "REDNOTE",
        "expectedIntent": "VEHICLE_COMMAND",
        "startActivity": False,
        "boostVolume": False,
        "wakeGapMs": 0,
        "listenMs": 1000,
    })

    assert played == [wake, command]
    assert result["repeatWake"] == 1
    assert result["repeatCommand"] == 1
    assert result["playedText"] == "推荐附近适合打发时间的地方"
    assert result["pass"] is True


def test_voice_reports_are_saved_under_main_platform_runtime_data(monkeypatch, tmp_path):
    data_dir = tmp_path / "voice-test"
    reports_dir = data_dir / "reports"
    legacy_reports = tmp_path / "legacy-reports"
    monkeypatch.setattr(config, "VOICE_TEST_DATA_DIR", data_dir)
    monkeypatch.setattr(config, "VOICE_TEST_AUDIO_DIR", data_dir / "generated-audio")
    monkeypatch.setattr(config, "VOICE_TEST_EVIDENCE_DIR", data_dir / "evidence")
    monkeypatch.setattr(config, "VOICE_TEST_REPORTS_DIR", reports_dir)
    monkeypatch.setattr(config, "VOICE_TEST_LEGACY_REPORTS_DIR", legacy_reports)

    manifest = service.save_report({
        "id": "voice-contract-report",
        "title": "实车语音回归",
        "reportType": "voice",
        "results": [{
            "id": "DOM-00001",
            "text": "推荐附近适合打发时间的地方",
            "pass": True,
            "latency": 123,
            "expectedDomain": "REDNOTE",
            "actualDomain": "REDNOTE",
        }],
    })

    report_dir = reports_dir / "voice-contract-report"
    assert manifest["summary"]["total"] == 1
    assert manifest["summary"]["pass"] == 1
    assert {path.name for path in report_dir.iterdir()} == {
        "index.html", "results.csv", "report.json", "summary.md", "manifest.json",
    }
    saved = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    assert saved["results"][0]["text"] == "推荐附近适合打发时间的地方"
    assert service.report_file("voice-contract-report", "index.html") == report_dir / "index.html"
