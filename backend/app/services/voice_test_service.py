"""语音测试子模块业务层。

语料页面、落域接口、ADB 实车播放和语音报告全部由 JDO FastAPI 进程提供，
不再依赖旧的 ``server.mjs``。大体积音频与历史证据保存在运行时目录，旧平台
目录在迁移期只读挂载，便于无损复用已经生成的神经语音。
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .. import config


class VoiceTestError(ValueError):
    """可直接返回给前端的语音测试业务错误。"""


FEMALE_PROFILE = {
    "key": "neural-female-xiaoxiao",
    "voice": "zh-CN-XiaoxiaoNeural",
    "gender": "Female",
    "kind": "神经女声",
}
MALE_PROFILE = {
    "key": "neural-male-yunxi",
    "voice": "zh-CN-YunxiNeural",
    "gender": "Male",
    "kind": "神经男声",
}

_manifest_thread_lock = threading.RLock()
_manifest_json_path = config.VOICE_TEST_AUDIO_DIR / "audio-manifest.json"
_manifest_lock_path = config.VOICE_TEST_AUDIO_DIR / ".audio-manifest.lock"
_play_audio_script = Path(__file__).with_name("voice_play_audio.ps1")


def init_runtime() -> None:
    """创建语音模块运行时目录；不复制旧平台约 500MB 的历史资产。"""
    for path in (
        config.VOICE_TEST_DATA_DIR,
        config.VOICE_TEST_AUDIO_DIR,
        config.VOICE_TEST_EVIDENCE_DIR,
        config.VOICE_TEST_REPORTS_DIR,
        config.VOICE_TEST_EVIDENCE_DIR / "wake",
    ):
        path.mkdir(parents=True, exist_ok=True)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VoiceTestError(f"JSON 文件无效：{path.name}，{exc}") from exc


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


@contextmanager
def _manifest_lock(timeout_seconds: float = 20):
    """线程锁加文件锁，避免后台批量生成与页面按需生成互相覆盖清单。"""
    init_runtime()
    started = time.monotonic()
    handle: int | None = None
    with _manifest_thread_lock:
        while handle is None:
            try:
                handle = os.open(_manifest_lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    if time.time() - _manifest_lock_path.stat().st_mtime > 300:
                        _manifest_lock_path.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass
                if time.monotonic() - started >= timeout_seconds:
                    raise VoiceTestError("等待音频清单写锁超时")
                time.sleep(0.1)
        try:
            yield
        finally:
            os.close(handle)
            _manifest_lock_path.unlink(missing_ok=True)


def _asset_key(asset: dict) -> str:
    return str(asset.get("assetId") or asset.get("file") or "")


def _runtime_manifest() -> dict:
    return _read_json(
        _manifest_json_path,
        {"generatedAt": "", "source": "JDO voice runtime", "voice": "", "assets": []},
    )


def read_audio_manifest() -> dict:
    """合并旧平台只读清单与新平台运行时清单，新平台记录优先。"""
    manifests: list[dict] = []
    legacy_path = config.VOICE_TEST_LEGACY_AUDIO_DIR / "audio-manifest.json"
    if legacy_path.is_file():
        manifests.append(_read_json(legacy_path, {"assets": []}))
    if _manifest_json_path.is_file():
        manifests.append(_runtime_manifest())

    merged: dict[str, dict] = {}
    for manifest in manifests:
        for asset in manifest.get("assets") or []:
            key = _asset_key(asset)
            if key:
                merged[key] = asset
    assets = list(merged.values())
    return {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "source": "JDO runtime + legacy voice assets",
        "voice": f"{FEMALE_PROFILE['voice']} / {MALE_PROFILE['voice']}",
        "count": len(assets),
        "assets": assets,
    }


def audio_manifest_javascript() -> str:
    payload = json.dumps(read_audio_manifest(), ensure_ascii=False, separators=(",", ":"))
    return f"window.GENERATED_AUDIO_ASSETS = {payload};\n"


def _write_runtime_manifest(manifest: dict) -> None:
    assets = list(manifest.get("assets") or [])
    output = {
        **manifest,
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "source": "JDO voice runtime",
        "voice": f"{FEMALE_PROFILE['voice']} / {MALE_PROFILE['voice']}",
        "count": len(assets),
        "assets": assets,
    }
    _atomic_write(_manifest_json_path, json.dumps(output, ensure_ascii=False, indent=2))


def _safe_file_name(value: Any, limit: int = 120) -> str:
    value = re.sub(r"[^a-zA-Z0-9_.-]+", "-", str(value or "")).strip("-")
    return (value or "voice")[:limit]


def _voice_profile(corpus_id: str) -> dict:
    match = re.search(r"\d+", corpus_id or "")
    number = int(match.group(0)) if match else 0
    return MALE_PROFILE if number % 2 == 0 else FEMALE_PROFILE


def _find_audio_path(file_value: str) -> Path | None:
    file_name = Path(str(file_value or "").replace("\\", "/")).name
    if not file_name or file_name in {".", ".."}:
        return None
    for root in (config.VOICE_TEST_AUDIO_DIR, config.VOICE_TEST_LEGACY_AUDIO_DIR):
        candidate = (root / file_name).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            continue
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def resolve_audio_file(file_value: str, corpus_id: str = "", text: str = "") -> Path:
    """解析并核对语料音频，防止选中 A 语料却播放 B 语料的旧绑定问题。"""
    requested_name = Path(str(file_value or "").replace("\\", "/")).name
    matching_asset = next(
        (
            asset
            for asset in read_audio_manifest().get("assets", [])
            if Path(str(asset.get("file") or "").replace("\\", "/")).name == requested_name
        ),
        None,
    )
    if matching_asset is None:
        raise VoiceTestError(f"音频未登记到语料库：{requested_name}")
    if corpus_id and str(matching_asset.get("id") or "") != corpus_id:
        raise VoiceTestError(f"音频与语料编号不一致：期望 {corpus_id}")
    if text and str(matching_asset.get("text") or "").strip() != text.strip():
        raise VoiceTestError(f"音频与语料文本不一致：{corpus_id or requested_name}")
    path = _find_audio_path(file_value)
    if path is None:
        raise VoiceTestError(f"音频文件不存在：{requested_name}")
    return path


def _run(command: list[str], timeout: int = 30, check: bool = True,
         max_output: int = 30 * 1024 * 1024) -> tuple[str, str]:
    try:
        proc = subprocess.run(command, capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise VoiceTestError(f"命令不存在：{command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise VoiceTestError(f"命令执行超时：{command[0]}") from exc
    stdout = proc.stdout[-max_output:].decode("utf-8", errors="replace")
    stderr = proc.stderr[-max_output:].decode("utf-8", errors="replace")
    if check and proc.returncode != 0:
        detail = (stderr or stdout or f"退出码 {proc.returncode}").strip()
        raise VoiceTestError(f"命令执行失败：{' '.join(command[:4])}；{detail}")
    return stdout, stderr


def _synthesize_mp3(text: str, output_path: Path, voice: str) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp = output_path.with_name(f"{output_path.stem}.{os.getpid()}.tmp.mp3")
    try:
        _run(
            [
                sys.executable, "-m", "edge_tts", "--text", text, "--voice", voice,
                "--rate", "+0%", "--pitch", "+0Hz", "--volume", "+0%",
                "--write-media", str(temp),
            ],
            timeout=120,
        )
        if not temp.is_file() or temp.stat().st_size == 0:
            raise VoiceTestError("神经语音生成返回了空文件")
        os.replace(temp, output_path)
    finally:
        temp.unlink(missing_ok=True)
    return output_path


def _build_audio_asset(payload: dict, file_name: str, profile: dict) -> dict:
    return {
        "id": str(payload.get("id") or ""),
        "text": str(payload.get("text") or ""),
        "group": str(payload.get("group") or ""),
        "category": str(payload.get("category") or ""),
        "scene": str(payload.get("scene") or ""),
        "itemRef": str(payload.get("itemRef") or ""),
        "env": str(payload.get("env") or ""),
        "position": str(payload.get("position") or ""),
        "intent": str(payload.get("intent") or ""),
        "slots": str(payload.get("slots") or ""),
        "difficulty": str(payload.get("difficulty") or ""),
        "blind": str(payload.get("blind") or ""),
        "voice": profile["voice"],
        "voiceGender": profile["gender"],
        "assetId": f"{payload.get('id')}-{profile['key']}",
        "kind": profile["kind"],
        "condition": (
            f"{payload.get('position') or ''} / {payload.get('env') or ''} / "
            f"{'男声' if profile['gender'] == 'Male' else '女声'} / {profile['voice']}"
        ),
        "file": f"assets/generated-audio/{file_name}",
    }


def ensure_corpus_audio(payload: dict) -> dict:
    corpus_id = str(payload.get("id") or "").strip()
    text = str(payload.get("text") or "").strip()
    if not corpus_id:
        raise VoiceTestError("id 不能为空")
    if not text:
        raise VoiceTestError("语料文本不能为空")
    profile = _voice_profile(corpus_id)

    for asset in read_audio_manifest().get("assets", []):
        if (
            str(asset.get("id") or "") == corpus_id
            and str(asset.get("text") or "").strip() == text
            and str(asset.get("voice") or "") == profile["voice"]
            and _find_audio_path(str(asset.get("file") or "")) is not None
        ):
            return asset

    init_runtime()
    file_name = f"{_safe_file_name(corpus_id)}_{profile['key']}.mp3"
    output_path = config.VOICE_TEST_AUDIO_DIR / file_name
    _synthesize_mp3(text, output_path, profile["voice"])
    asset = _build_audio_asset({**payload, "id": corpus_id, "text": text}, file_name, profile)

    with _manifest_lock():
        manifest = _runtime_manifest()
        assets = list(manifest.get("assets") or [])
        key = _asset_key(asset)
        assets = [item for item in assets if _asset_key(item) != key]
        assets.append(asset)
        _write_runtime_manifest({**manifest, "assets": assets})
    return asset


def list_adb_devices() -> list[dict]:
    stdout, _ = _run(["adb", "devices", "-l"], timeout=10)
    devices = []
    for line in stdout.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        details = dict(part.split(":", 1) for part in parts[2:] if ":" in part)
        devices.append({
            "serial": parts[0],
            "status": parts[1],
            "model": details.get("model", ""),
            "product": details.get("product", ""),
            "device": details.get("device", ""),
            "transportId": details.get("transport_id", ""),
            "raw": line,
        })
    return devices


def _validate_domain_url(target_url: str) -> str:
    parsed = urllib.parse.urlparse(target_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise VoiceTestError("落域接口地址必须是有效的 HTTP/HTTPS URL")
    host = parsed.hostname.lower()
    if config.VOICE_DOMAIN_ALLOWED_HOSTS and host not in config.VOICE_DOMAIN_ALLOWED_HOSTS:
        raise VoiceTestError(f"落域接口域名未在白名单中：{host}")
    return target_url


def build_a2a_request(payload: dict) -> dict:
    current_text = str(payload.get("current_text") or payload.get("currentText") or "").strip()
    if not current_text:
        raise VoiceTestError("语料文本不能为空")
    request_id = str(payload.get("requestId") or uuid.uuid4())
    context_id = str(payload.get("contextId") or f"ctx-{uuid.uuid4().hex[:12]}")
    user_id = str(payload.get("userId") or "1111111")
    return {
        "id": request_id,
        "jsonrpc": "2.0",
        "method": "message/send",
        "params": {
            "message": {
                "contextId": context_id,
                "kind": "message",
                "messageId": request_id,
                "metadata": {
                    "user": {"userId": user_id},
                    "location": {
                        "city": "北京",
                        "latitude": "28.2278",
                        "longitude": "112.9389",
                    },
                    "device": {},
                    "modelStrategy": str(payload.get("modelStrategy") or "NLP_FLD_V2"),
                },
                "parts": [{"kind": "text", "text": current_text}],
                "role": "user",
            }
        },
    }


def _domain_value(data: dict, *path: str) -> Any:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def normalize_domain_response(data: dict) -> dict:
    domain_obj = _domain_value(data, "result", "domain") or data.get("domain")
    if isinstance(domain_obj, str):
        domain_name, confidence = domain_obj, None
    elif isinstance(domain_obj, dict):
        domain_name, confidence = domain_obj.get("name"), domain_obj.get("confidence")
    else:
        domain_name, confidence = None, None
    domain_name = domain_name or _domain_value(data, "result", "domain_name") or data.get("domain_name")
    confidence = (
        confidence if confidence is not None
        else _domain_value(data, "result", "domain_confidence") or data.get("domain_confidence")
    )
    intent = _domain_value(data, "result", "intent") or data.get("intent")
    return {
        "intent": intent or ("VEHICLE_COMMAND" if domain_name else None),
        "intent_confidence": _domain_value(data, "result", "intent_confidence") or data.get("intent_confidence"),
        "domain": domain_name,
        "domain_confidence": confidence,
        "state": _domain_value(data, "result", "status", "state"),
        "taskId": _domain_value(data, "result", "id"),
        "request_id": data.get("id") or _domain_value(data, "result", "history", "rpcId"),
    }


def classify_domain(payload: dict) -> dict:
    target_url = _validate_domain_url(str(payload.get("targetUrl") or "").strip())
    request_payload = build_a2a_request(payload)
    raw = json.dumps(request_payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        target_url,
        data=raw,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read().decode("utf-8", errors="replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise VoiceTestError(f"落域接口返回 HTTP {exc.code}：{body[:500]}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise VoiceTestError(f"落域接口调用失败：{exc}") from exc
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise VoiceTestError(f"落域接口未返回 JSON：{body[:500]}") from exc
    return {
        "ok": 200 <= status < 300,
        "status": status,
        "request": request_payload,
        "rawResponse": data,
        "normalized": normalize_domain_response(data),
    }


def _last_match(text: str, patterns: Iterable[str], flags: int = re.I) -> str:
    found: list[str] = []
    for pattern in patterns:
        found.extend(match.group(1).strip() for match in re.finditer(pattern, text, flags) if match.group(1).strip())
    return found[-1] if found else ""


def extract_voice_evidence(log_text: str) -> dict:
    markers = re.compile(
        r"voice|asr|nlu|intent|slot|domain|wake|hotword|speech|recogn|A2aBridge|"
        r"MessageEnd|RespondingContent|CHAT_TEXT|rednote|protocolId|responseCode|"
        r"notifyData|AgentUserIntent|JdoSseClient|summary|poiList|小红书|兴趣点|"
        r"小豆|唤醒|识别|语音|意图|槽位",
        re.I,
    )
    matched_lines = [line for line in log_text.splitlines() if markers.search(line)]
    joined = "\n".join(matched_lines)

    asr = ""
    for patterns in (
        [r'Asr\.TranscriptCompleted[^\n]*text="([^"]+)"'],
        [r'"event"\s*:\s*"SpeechContent"[\s\S]*?"text"\s*:\s*"([^"]+)"'],
        [r'Asr\.TranscriptUpdate[^\n]*text="([^"]+)"'],
        [r'(?:识别结果|ASR 最终结果)[\s:=："\']+([^"\'\n]+)',
         r'(?:asr|recogn(?:ize|ition)?)[\s:=："\']+([^"\'\n]+)'],
    ):
        asr = _last_match(joined, patterns)
        if asr:
            break
    if re.search(r"recognition started|音频识别开始|识别开始|enable_aec|asr_src", asr, re.I):
        asr = ""

    intent = _last_match(joined, [
        r'(?:intent|意图)[ \t:=："\']+([a-zA-Z0-9_\u4e00-\u9fa5-]+)',
        r'"intent"\s*:\s*"([^"]+)"',
        r'protocolId"\s*:\s*"([^"]+)"',
        r'AgentUserIntent\(command=([^,\)]+)',
    ])
    if re.fullmatch(r"not|null|none|false|true|found|\d{2}-\d{2}", intent, re.I):
        intent = ""
    command = _last_match(joined, [
        r'functionName=([A-Z_]+)',
        r'"commands"\s*:\s*\[[\s\S]*?"name"\s*:\s*"([A-Z_]+)"',
        r'protocolId"\s*:\s*"([^"]+)"',
        r'AgentUserIntent\(command=([^,\)]+)',
    ])
    domain = _last_match(joined, [
        r'domain=([A-Z_]+)',
        r'processType=([A-Z_]+)',
        r'backendDomain=A2aDomain\(name=([A-Z_]+)',
        r'"domain"\s*:\s*\{[^}]*"name"\s*:\s*"([A-Z_]+)"',
        r'mapDomainRouteResult:\s*[^,\n]+,\s*([A-Z_]+)',
    ], 0)
    if not domain and re.search(r"rednote_", f"{intent} {command}", re.I):
        domain = "REDNOTE"
    response_text = _last_match(joined, [
        r'Llm\.MessageEnd[^\n]*text="([^"]+)"',
        r'"event"\s*:\s*"RespondingContent"[\s\S]*?"text"\s*:\s*"([^"]+)"',
        r'ttsText=([^\n]+?)chatEvent=',
        r'MessageEnd\(text=([^,\n]+),',
        r'"tip"\s*:\s*"([^"]+)"',
        r'兴趣点 TIP:\s*([^\n]+)',
        r'tipContent=([^,\n]+)',
    ])
    if response_text.lower() == "null":
        response_text = ""
    action_confirmed = bool(response_text or command or re.search(
        r'"responseCode"\s*:\s*0|"message"\s*:\s*"success"|'
        r'eventType"\s*:\s*"(?:TIP|FINAL)"|CommandExecutorImpl\] Executing command:',
        joined,
        re.I,
    )) and not re.search(r"无法|不能|失败|未能|没有|抱歉|不支持|请再说|error|failed|timeout", response_text, re.I)
    slots = _last_match(joined, [r'(?:slot|slots|槽位)[\s:=：]+([^\n]+)'])
    wake = bool(re.search(r"wake|hotword|唤醒|小豆", joined, re.I)) and not bool(
        re.search(r"fail|failed|失败|timeout|超时", joined, re.I)
    )
    mic_values = [int(value) for value in re.findall(r'"mic_round_bytes"\s*:\s*(\d+)', joined, re.I)]
    peak_values = [float(value) for value in re.findall(r'peak=([\d.]+)%', joined, re.I)]
    rms_values = [float(value) for value in re.findall(r'rmsDb=([-\d.]+)', joined, re.I)]
    vad_values = [value.lower() == "true" for value in re.findall(r'"vad_started"\s*:\s*(true|false)', joined, re.I)]
    return {
        "asr": asr,
        "intent": intent,
        "domain": domain,
        "command": command,
        "responseText": response_text,
        "actionConfirmed": action_confirmed,
        "slots": slots,
        "wake": wake,
        "missingAispeechHost": bool(re.search(r"AccessorBinderPoolService[\s\S]*not found", joined, re.I)),
        "vadStarted": any(vad_values),
        "maxMicBytes": max(mic_values) if mic_values else None,
        "maxPeakPercent": max(peak_values) if peak_values else None,
        "lastRmsDb": rms_values[-1] if rms_values else None,
        "lines": matched_lines[-220:],
    }


def _normalize_speech(value: str) -> str:
    return re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", value or "").lower()


def text_similarity(left: str, right: str) -> float:
    a, b = _normalize_speech(left), _normalize_speech(right)
    if not a or not b:
        return 0.0
    critical_pairs = (
        ("打开", "关闭"), ("开启", "关闭"), ("调高", "调低"), ("升高", "降低"),
        ("增加", "减少"), ("加大", "减小"), ("内循环", "外循环"), ("左侧", "右侧"),
        ("向左", "向右"), ("主驾", "副驾"), ("前排", "后排"), ("上一页", "下一页"),
    )
    if any((x in a and y in b) or (y in a and x in b) for x, y in critical_pairs):
        return 0.0
    a_numbers, b_numbers = re.findall(r"\d+(?:\.\d+)?", a), re.findall(r"\d+(?:\.\d+)?", b)
    if a_numbers and b_numbers and a_numbers != b_numbers:
        return 0.0
    previous = list(range(len(b) + 1))
    for index_a, char_a in enumerate(a, 1):
        current = [index_a]
        for index_b, char_b in enumerate(b, 1):
            current.append(min(
                current[index_b - 1] + 1,
                previous[index_b] + 1,
                previous[index_b - 1] + (char_a != char_b),
            ))
        previous = current
    return 1 - previous[-1] / max(len(a), len(b))


def _normalize_domain(value: str) -> str:
    return re.sub(r"[^A-Z0-9_]", "", (value or "").strip().upper())


def _normalize_expected_slots(value: str) -> str:
    value = (value or "").strip()
    if re.search(r"期望\s*Domain\s*=|expected\s*Domain\s*=|模块\s*=", value, re.I):
        return ""
    return value


def _slots_match(expected: str, actual: str) -> bool | None:
    if not expected:
        return None
    if not actual:
        return False
    tokens = [token for token in re.split(r"[;；,，\s]+", expected) if token]
    return all(token in actual for token in tokens) if tokens else None


def evaluate_voice_result(evidence: dict, utterance_text: str, expected_intent: str,
                          expected_domain: str, expected_slots: str,
                          asr_only_mode: bool = False) -> dict:
    similarity = text_similarity(str(evidence.get("asr") or ""), utterance_text)
    asr_pass = similarity >= 0.72
    actual_domain = _normalize_domain(str(evidence.get("domain") or ""))
    expected_domain = _normalize_domain(expected_domain)
    domain_pass = actual_domain == expected_domain if expected_domain else None
    validate_intent = bool(expected_intent) and expected_intent.upper() != "VEHICLE_COMMAND" and not asr_only_mode
    intent_pass = (
        bool(evidence.get("intent")) and expected_intent in str(evidence.get("intent"))
        if validate_intent else None
    )
    slot_pass = None if asr_only_mode else _slots_match(expected_slots, str(evidence.get("slots") or ""))
    passed = asr_pass and (asr_only_mode or not expected_domain or domain_pass is True)
    passed = passed and intent_pass is not False and slot_pass is not False

    if not evidence.get("asr"):
        if actual_domain or evidence.get("actionConfirmed"):
            reason = f"已采集业务响应{f'，domain={actual_domain}' if actual_domain else ''}，但未采集到可核对的 ASR 文本，按严格规则失败"
        elif not evidence.get("vadStarted") and (
            evidence.get("maxMicBytes") == 0
            or (evidence.get("maxMicBytes") is None and float(evidence.get("maxPeakPercent") or 0) < 1)
        ):
            reason = (
                "车机录音链路未收到有效语音：vad_started=false，mic_round_bytes=0，"
                f"峰值={evidence.get('maxPeakPercent') if evidence.get('maxPeakPercent') is not None else '--'}%"
            )
        else:
            suffix = "；日志包含 AccessorBinderPoolService not found，但该告警不单独作为失败根因" if evidence.get("missingAispeechHost") else ""
            reason = f"未采集到 ASR 识别结果，请检查音频输入、麦克风、唤醒状态{suffix}"
    elif not asr_pass:
        reason = f"ASR 不匹配：识别为「{evidence['asr']}」，相似度 {round(similarity * 100)}%"
    elif asr_only_mode:
        reason = f"ASR 通过：识别为「{evidence['asr']}」"
    elif expected_domain and not actual_domain:
        reason = f"ASR 已识别「{evidence['asr']}」，但未采集到落域 domain，期望「{expected_domain}」"
    elif domain_pass is False:
        reason = f"落域不匹配：期望「{expected_domain}」，实际「{actual_domain or 'null'}」"
    elif intent_pass is False:
        reason = f"意图不匹配：期望「{expected_intent}」，实际「{evidence.get('intent') or 'null'}」"
    elif slot_pass is False:
        reason = "槽位不匹配或未采集到槽位"
    else:
        response = f"，响应：{evidence.get('responseText')}" if evidence.get("responseText") else ""
        reason = f"ASR 通过，落域匹配：domain={actual_domain}{response}" if expected_domain else f"ASR 通过{response}"
    return {
        "pass": bool(passed),
        "reason": reason,
        "asrPass": asr_pass,
        "similarity": similarity,
        "intentPass": intent_pass,
        "slotPass": slot_pass,
        "actualDomain": actual_domain,
        "domainPass": domain_pass,
    }


def _ensure_wake_audio(wake_text: str) -> Path:
    text = (wake_text or "你好小豆").strip() or "你好小豆"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    path = config.VOICE_TEST_EVIDENCE_DIR / "wake" / f"wake-{digest}_{FEMALE_PROFILE['key']}-single.mp3"
    if not path.is_file() or path.stat().st_size == 0:
        _synthesize_mp3(text, path, FEMALE_PROFILE["voice"])
    return path


def _play_audio(path: Path) -> None:
    if not _play_audio_script.is_file():
        raise VoiceTestError("语音播放脚本缺失")
    _run([
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        str(_play_audio_script), "-AudioPath", str(path),
    ], timeout=120)


def _boost_windows_volume(steps: int = 16) -> None:
    steps = min(50, max(1, int(steps or 16)))
    script = (
        "$w=New-Object -ComObject WScript.Shell;"
        f"1..{steps}|ForEach-Object{{$w.SendKeys([char]175);Start-Sleep -Milliseconds 20}}"
    )
    _run(["powershell.exe", "-NoProfile", "-Command", script], timeout=10, check=False)


def _start_voice_activity(serial: str, package_name: str, force_restart: bool,
                          restart_gap_ms: int) -> str:
    if force_restart:
        _run(["adb", "-s", serial, "shell", "am", "force-stop", package_name], timeout=10, check=False)
        time.sleep(max(0, restart_gap_ms) / 1000)
    stdout, _ = _run(
        ["adb", "-s", serial, "shell", "cmd", "package", "resolve-activity", "--brief", package_name],
        timeout=10,
        check=False,
    )
    activity = next((line.strip() for line in stdout.splitlines() if "/" in line and not line.startswith("priority=")), "")
    if activity:
        _run(["adb", "-s", serial, "shell", "am", "start", "-n", activity], timeout=10, check=False)
    return activity


def _public_audio_path(path: Path) -> str:
    return f"/voice-test/assets/generated-audio/{urllib.parse.quote(path.name)}"


def run_real_voice_test(payload: dict) -> dict:
    serial = str(payload.get("serial") or "").strip()
    utterance_text = str(payload.get("utteranceText") or payload.get("text") or "").strip()
    utterance_id = str(payload.get("utteranceId") or payload.get("id") or f"REAL-{int(time.time())}").strip()
    if not serial:
        raise VoiceTestError("ADB serial 不能为空")
    if not utterance_text:
        raise VoiceTestError("语料文本不能为空")

    package_name = str(payload.get("packageName") or "com.jidouauto.voiceassistant").strip()
    wake_text = str(payload.get("wakeText") or "你好小豆").strip() or "你好小豆"
    expected_intent = str(payload.get("expectedIntent") or "").strip()
    expected_domain = _normalize_domain(str(payload.get("expectedDomain") or payload.get("category") or ""))
    expected_slots = _normalize_expected_slots(str(payload.get("expectedSlots") or ""))
    wake_gap_ms = max(0, int(payload.get("wakeGapMs") or 2200))
    listen_ms = max(1000, int(payload.get("listenMs") or 14000))
    force_restart = payload.get("forceRestart") is True
    restart_gap_ms = max(0, int(payload.get("restartGapMs") or 1000))
    pre_play_ms = max(0, int(payload.get("prePlayMs") or 1200))
    asr_only_mode = payload.get("asrOnlyMode") is True
    started = datetime.now()

    requested_audio = str(payload.get("audioFile") or "")
    if requested_audio:
        command_audio = resolve_audio_file(requested_audio, utterance_id, utterance_text)
    else:
        asset = ensure_corpus_audio({
            "id": utterance_id,
            "text": utterance_text,
            "category": expected_domain,
            "intent": expected_intent,
            "slots": expected_slots,
        })
        requested_audio = str(asset["file"])
        command_audio = resolve_audio_file(requested_audio, utterance_id, utterance_text)
    wake_audio = _ensure_wake_audio(wake_text)
    run_id = f"real-{started.strftime('%Y%m%d%H%M%S%f')[:-3]}-{_safe_file_name(utterance_id)}"
    log_path = config.VOICE_TEST_EVIDENCE_DIR / f"{run_id}.logcat.txt"

    activity = ""
    if payload.get("startActivity") is not False:
        activity = _start_voice_activity(serial, package_name, force_restart, restart_gap_ms)
        time.sleep(pre_play_ms / 1000)
    _run(["adb", "-s", serial, "logcat", "-c"], timeout=10)
    if payload.get("boostVolume") is not False:
        _boost_windows_volume(int(payload.get("volumeSteps") or 16))

    # 每条用例严格播放一次唤醒词和一次语料音频，不做隐式重复。
    _play_audio(wake_audio)
    time.sleep(wake_gap_ms / 1000)
    _play_audio(command_audio)
    time.sleep(listen_ms / 1000)

    full_log, _ = _run(["adb", "-s", serial, "logcat", "-d"], timeout=20)
    log_path.write_text(full_log, encoding="utf-8")
    evidence = extract_voice_evidence(full_log)
    evaluation = evaluate_voice_result(
        evidence, utterance_text, expected_intent, expected_domain, expected_slots, asr_only_mode,
    )
    latency = int((datetime.now() - started).total_seconds() * 1000)
    result = {
        "runId": run_id,
        "serial": serial,
        "packageName": package_name,
        "activity": activity,
        "id": utterance_id,
        "text": utterance_text,
        "wakeText": wake_text,
        "wakeAudioFile": f"/voice-test/evidence/wake/{urllib.parse.quote(wake_audio.name)}",
        "requestedAudioFile": requested_audio,
        "commandAudioFile": _public_audio_path(command_audio),
        "combinedAudioFile": "",
        "playedText": utterance_text,
        "mode": "bench",
        "forceRestart": force_restart,
        "combinedMode": False,
        "repeatWake": 1,
        "repeatCommand": 1,
        "asrOnlyMode": asr_only_mode,
        "realDevice": True,
        "latency": latency,
        "asr": evidence["asr"],
        "intent": evidence["intent"],
        "expectedIntent": expected_intent,
        "expectedDomain": expected_domain,
        "responseText": evidence["responseText"],
        "actionConfirmed": evidence["actionConfirmed"],
        "domain": evaluation["actualDomain"] or evidence["domain"],
        "command": evidence["command"],
        "slots": evidence["slots"],
        "expectedSlots": expected_slots,
        "wakeDetected": evidence["wake"],
        "vadStarted": evidence["vadStarted"],
        "maxMicBytes": evidence["maxMicBytes"],
        "maxPeakPercent": evidence["maxPeakPercent"],
        "lastRmsDb": evidence["lastRmsDb"],
        "logPath": f"/voice-test/evidence/{urllib.parse.quote(log_path.name)}",
        "evidenceLines": evidence["lines"],
        "timestamp": started.isoformat(timespec="seconds"),
        **evaluation,
    }
    return result


def _summary(report: dict) -> dict:
    results = list(report.get("results") or [])
    current = dict(report.get("summary") or {})
    total = int(current.get("total") if current.get("total") is not None else len(results))
    passed = int(current.get("pass") if current.get("pass") is not None else sum(bool(row.get("pass")) for row in results))
    failed = int(current.get("fail") if current.get("fail") is not None else max(0, total - passed))
    latencies = [int(row.get("latency") or 0) for row in results if row.get("latency") is not None]
    return {
        **current,
        "total": total,
        "pass": passed,
        "fail": failed,
        "passRateText": current.get("passRateText") or (f"{round(passed / total * 100)}%" if total else "--"),
        "avgLatency": current.get("avgLatency") or (round(sum(latencies) / len(latencies)) if latencies else 0),
    }


def _csv_text(results: list[dict]) -> str:
    if not results:
        return ""
    preferred = [
        "id", "text", "category", "expectedDomain", "actualDomain", "mode", "env",
        "priority", "pass", "latency", "reason", "asr", "intent", "slots", "timestamp",
    ]
    keys = preferred + sorted({key for row in results for key in row if key not in preferred})
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=keys, extrasaction="ignore")
    writer.writeheader()
    for row in results:
        writer.writerow({
            key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
            for key, value in row.items()
        })
    return stream.getvalue()


def _report_html(report: dict) -> str:
    summary = _summary(report)
    results = list(report.get("results") or [])
    title = html.escape(str(report.get("title") or "语音测试报告"))
    rows = []
    for index, row in enumerate(results, 1):
        raw = row.get("rawResponse") or row.get("evidenceLines") or {}
        rows.append(
            "<tr>"
            f"<td>{index}</td><td>{html.escape(str(row.get('id') or ''))}</td>"
            f"<td>{html.escape(str(row.get('text') or ''))}</td>"
            f"<td>{html.escape(str(row.get('expectedDomain') or row.get('category') or ''))}</td>"
            f"<td>{html.escape(str(row.get('actualDomain') or row.get('domain') or ''))}</td>"
            f"<td class=\"{'ok' if row.get('pass') else 'bad'}\">{'通过' if row.get('pass') else '失败'}</td>"
            f"<td>{html.escape(str(row.get('latency') or 0))}ms</td>"
            f"<td>{html.escape(str(row.get('reason') or row.get('error') or ''))}</td>"
            f"<td>{html.escape(str(row.get('asr') or ''))}</td>"
            f"<td>{html.escape(str(row.get('intent') or ''))}</td>"
            f"<td><details><summary>查看</summary><pre>{html.escape(json.dumps(raw, ensure_ascii=False, indent=2))}</pre></details></td>"
            "</tr>"
        )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
body{{margin:0;background:#f4f6f3;color:#17201c;font-family:"Microsoft YaHei",Arial,sans-serif}}
header{{background:#17201c;color:#fff;padding:24px 30px}}header h1{{margin:0 0 8px;font-size:24px}}header p{{margin:4px 0;color:#c6d1ca}}
main{{padding:22px 30px}}.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}}
.kpi,.panel{{background:#fff;border:1px solid #dce4de;border-radius:8px;padding:16px}}.kpi span{{color:#68756f;font-size:13px}}.kpi b{{display:block;font-size:27px;margin-top:7px}}
.table{{overflow:auto;max-height:70vh;border:1px solid #dce4de;border-radius:8px}}table{{width:100%;border-collapse:collapse;background:#fff}}th,td{{padding:9px;border-bottom:1px solid #e7ece8;text-align:left;font-size:12px;vertical-align:top}}th{{position:sticky;top:0;background:#eef4ee}}.ok{{color:#0b7a49}}.bad{{color:#b43d4a}}pre{{max-width:560px;white-space:pre-wrap;word-break:break-word}}a{{color:#65d6c8;margin-right:12px}}
@media(max-width:900px){{.kpis{{grid-template-columns:1fr 1fr}}main{{padding:14px}}}}
</style></head><body><header><h1>{title}</h1>
<p>生成时间：{html.escape(str(report.get('generatedAt') or ''))} · 类型：{'落域测试' if report.get('reportType') == 'domain' else '实车语音测试'}</p>
<p><a href="./index.html" download>下载 HTML</a><a href="./results.csv">下载 CSV</a><a href="./report.json">下载 JSON</a><a href="./summary.md">下载 Markdown</a></p></header>
<main><section class="kpis"><div class="kpi"><span>执行数</span><b>{summary['total']}</b></div><div class="kpi"><span>通过数</span><b>{summary['pass']}</b></div><div class="kpi"><span>失败数</span><b>{summary['fail']}</b></div><div class="kpi"><span>通过率</span><b>{summary['passRateText']}</b></div></section>
<section class="panel"><h2>完整测试明细</h2><div class="table"><table><thead><tr><th>#</th><th>编号</th><th>语料</th><th>期望域/类别</th><th>实际域</th><th>结果</th><th>耗时</th><th>原因</th><th>ASR</th><th>意图</th><th>证据/响应</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></section></main></body></html>"""


def _report_markdown(report: dict) -> str:
    summary = _summary(report)
    lines = [
        f"# {report.get('title') or '语音测试报告'}", "",
        f"- 生成时间：{report.get('generatedAt') or ''}",
        f"- 报告类型：{'落域测试' if report.get('reportType') == 'domain' else '实车语音测试'}",
        f"- 执行数：{summary['total']}", f"- 通过数：{summary['pass']}",
        f"- 失败数：{summary['fail']}", f"- 通过率：{summary['passRateText']}", "",
        "| # | 编号 | 语料 | 期望域 | 实际域 | 结果 | 耗时 | 原因 |", "|---:|---|---|---|---|---|---:|---|",
    ]
    for index, row in enumerate(report.get("results") or [], 1):
        values = [
            index, row.get("id", ""), row.get("text", ""),
            row.get("expectedDomain") or row.get("category") or "",
            row.get("actualDomain") or row.get("domain") or "",
            "通过" if row.get("pass") else "失败", f"{row.get('latency') or 0}ms",
            row.get("reason") or row.get("error") or "",
        ]
        lines.append("| " + " | ".join(str(value).replace("|", "\\|").replace("\n", " ") for value in values) + " |")
    return "\n".join(lines) + "\n"


def _normalize_manifest(manifest: dict, report_id: str) -> dict:
    summary = dict(manifest.get("summary") or {})
    if not summary:
        summary = {
            "total": int(manifest.get("total") or 0),
            "pass": int(manifest.get("pass") or 0),
            "fail": int(manifest.get("fail") or 0),
            "passRateText": manifest.get("passRateText") or "--",
        }
    return {
        **manifest,
        "id": report_id,
        "summary": summary,
        "generatedAtText": manifest.get("generatedAtText") or manifest.get("generatedAt") or "",
        "htmlPath": f"/voice-test/reports/{report_id}/index.html",
        "csvPath": f"/voice-test/reports/{report_id}/results.csv",
        "jsonPath": f"/voice-test/reports/{report_id}/report.json",
        "markdownPath": f"/voice-test/reports/{report_id}/summary.md",
    }


def list_reports() -> list[dict]:
    merged: dict[str, dict] = {}
    for root in (config.VOICE_TEST_LEGACY_REPORTS_DIR, config.VOICE_TEST_REPORTS_DIR):
        if not root.is_dir():
            continue
        for directory in root.iterdir():
            manifest_path = directory / "manifest.json"
            if not directory.is_dir() or not manifest_path.is_file():
                continue
            try:
                manifest = _read_json(manifest_path, {})
            except VoiceTestError:
                continue
            merged[directory.name] = _normalize_manifest(manifest, directory.name)
    return sorted(merged.values(), key=lambda item: str(item.get("generatedAt") or ""), reverse=True)


def save_report(payload: dict) -> dict:
    init_runtime()
    now = datetime.now()
    report_id = _safe_file_name(payload.get("id") or f"voice-{now.strftime('%Y%m%d%H%M%S%f')[:-3]}", 80)
    report_dir = config.VOICE_TEST_REPORTS_DIR / report_id
    report_dir.mkdir(parents=True, exist_ok=True)
    report = {
        **payload,
        "id": report_id,
        "generatedAt": payload.get("generatedAt") or now.isoformat(timespec="milliseconds"),
    }
    report["summary"] = _summary(report)
    manifest = _normalize_manifest({
        "id": report_id,
        "title": report.get("title") or "语音测试报告",
        "reportType": report.get("reportType") or "voice",
        "generatedAt": report["generatedAt"],
        "generatedAtText": payload.get("generatedAtText") or now.strftime("%Y/%m/%d %H:%M:%S"),
        "summary": report["summary"],
        "total": report["summary"]["total"],
        "pass": report["summary"]["pass"],
        "fail": report["summary"]["fail"],
        "passRateText": report["summary"]["passRateText"],
    }, report_id)
    _atomic_write(report_dir / "index.html", _report_html(report))
    _atomic_write(report_dir / "results.csv", "\ufeff" + _csv_text(list(report.get("results") or [])))
    _atomic_write(report_dir / "report.json", json.dumps(report, ensure_ascii=False, indent=2))
    _atomic_write(report_dir / "summary.md", _report_markdown(report))
    _atomic_write(report_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def _safe_runtime_file(root: Path, relative_path: str) -> Path | None:
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def report_file(report_id: str, file_name: str) -> Path | None:
    if _safe_file_name(report_id, 80) != report_id or file_name not in {
        "index.html", "results.csv", "report.json", "summary.md", "manifest.json",
    }:
        return None
    for root in (config.VOICE_TEST_REPORTS_DIR, config.VOICE_TEST_LEGACY_REPORTS_DIR):
        path = _safe_runtime_file(root, f"{report_id}/{file_name}")
        if path:
            return path
    return None


def evidence_file(relative_path: str) -> Path | None:
    for root in (config.VOICE_TEST_EVIDENCE_DIR, config.VOICE_TEST_LEGACY_EVIDENCE_DIR):
        path = _safe_runtime_file(root, relative_path)
        if path:
            return path
    return None


def audio_file(relative_path: str) -> Path | None:
    file_name = Path(relative_path.replace("\\", "/")).name
    return _find_audio_path(file_name)
