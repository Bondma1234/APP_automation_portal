"""执行中心接口：发起执行（立即返回 job）+ 进度轮询。"""
from fastapi import APIRouter, HTTPException

from ..models import RunBody
from ..services import run_service

router = APIRouter(prefix="/api/run", tags=["run"])


@router.post("")
def start_run(body: RunBody):
    """启动后台执行，立即返回 job_id 与矩阵行标签（前端先画格子再轮询点亮）。"""
    try:
        job_id = run_service.start(body.task, body.brands, body.device_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    job = run_service.get_progress(job_id)
    return {"job": job_id, "rows": job["rows"], "brands": job["brands"],
            "devices": job["devices"], "total": job["total"],
            "pytest_nodes_total": job["pytest_nodes_total"],
            "functional_cases_total": job["functional_cases_total"]}


@router.get("/active")
def active_runs(include_terminal: bool = False):
    """返回当前进程内可恢复的任务快照，默认仅包含活动任务。"""
    return run_service.list_active_jobs(include_terminal=include_terminal)


@router.get("/{job_id}/progress")
def progress(job_id: str):
    job = run_service.get_progress(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job 不存在（平台可能已重启）")
    return job


@router.post("/{job_id}/cancel")
def cancel_run(job_id: str):
    """幂等终止整个 job；已结束任务只返回当前状态，不改写结果。"""
    result = run_service.cancel(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="job 不存在（平台可能已重启）")
    return result
