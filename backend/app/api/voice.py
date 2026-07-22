"""语音测试 API：同源注册到 JDO 平台，不再启动独立 Node 服务。"""
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse, Response

from ..services import voice_test_service as service

router = APIRouter(tags=["voice-test"])


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/api/voice-test/audio-manifest.js")
def audio_manifest():
    try:
        return Response(
            content=service.audio_manifest_javascript(),
            media_type="application/javascript; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )
    except service.VoiceTestError as exc:
        raise _bad_request(exc)


@router.get("/api/voice-test/adb-devices")
def adb_devices():
    try:
        return {"devices": service.list_adb_devices()}
    except service.VoiceTestError as exc:
        raise _bad_request(exc)


@router.post("/api/voice-test/generate-corpus-audio")
def generate_corpus_audio(body: dict = Body(...)):
    try:
        return {"ok": True, "asset": service.ensure_corpus_audio(body)}
    except service.VoiceTestError as exc:
        raise _bad_request(exc)


@router.post("/api/voice-test/domain-classification")
def domain_classification(body: dict = Body(...)):
    try:
        return service.classify_domain(body)
    except service.VoiceTestError as exc:
        raise _bad_request(exc)


@router.post("/api/voice-test/real-voice-test")
def real_voice_test(body: dict = Body(...)):
    try:
        return {"ok": True, "result": service.run_real_voice_test(body)}
    except service.VoiceTestError as exc:
        raise _bad_request(exc)


@router.get("/api/voice-test/reports")
def reports():
    return {"reports": service.list_reports()}


@router.post("/api/voice-test/reports", status_code=201)
def save_report(body: dict = Body(...)):
    try:
        return {"report": service.save_report(body)}
    except service.VoiceTestError as exc:
        raise _bad_request(exc)


def _file_or_404(path: Path | None, download_name: str | None = None):
    if path is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path, filename=download_name)


@router.get("/voice-test/assets/generated-audio/{relative_path:path}")
def generated_audio(relative_path: str):
    path = service.audio_file(relative_path)
    if path is None:
        raise HTTPException(status_code=404, detail="音频不存在")
    media_type = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})


@router.get("/voice-test/evidence/{relative_path:path}")
def evidence(relative_path: str):
    return _file_or_404(service.evidence_file(relative_path))


@router.get("/voice-test/reports/{report_id}/{file_name}")
def report_artifact(report_id: str, file_name: str):
    path = service.report_file(report_id, file_name)
    download = file_name if file_name != "index.html" else None
    return _file_or_404(path, download)
