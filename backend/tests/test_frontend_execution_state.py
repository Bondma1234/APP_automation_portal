"""执行中心前端生命周期的静态回归契约。"""
from backend.app import config


def _source(relative: str) -> str:
    return (config.FRONTEND_DIR / relative).read_text(encoding="utf-8")


def test_theme_switch_does_not_rebuild_execution_center():
    source = _source("js/main.js")
    assert "if (key === 'cov') go(key);" in source
    assert "initThemeBar(() => go(getCurrentKey()))" not in source


def test_active_job_is_authoritative_and_terminal_job_stays_context_scoped():
    source = _source("js/views/exec.js")
    assert "const LAST_JOB_STORAGE_KEY = 'jdo.lastJobId';" in source
    assert "sessionStorage.setItem(LAST_JOB_STORAGE_KEY, activeJobId);" in source
    assert "const ACTIVE_JOB_CONTEXT_KEY = 'jdo.activeJobContext';" in source
    assert "function readStoredActiveJob()" in source
    assert "storedActive.id" in source
    assert "readStoredLastJob(pageContext)" in source
    assert "storedContext === context" in source
    assert "executionContextFromProgress(" in source
    assert "clearStoredJobIds();" in source


def test_execution_restore_discovers_backend_jobs_and_tracks_job_in_route():
    source = _source("js/views/exec.js")
    assert "api.get('/api/run/active')" in source
    assert "payload?.jobs || payload?.items || payload?.rows" in source
    assert "let recoveryCandidate = routeJobId" in source
    assert ": (storedActive.id ? { ...storedActive" in source
    assert "const pool = matches.length ? matches : (allowGlobal ? jobs : []);" in source
    assert "discoverActiveJob(" in source
    assert "!routeContext" in source
    assert "recoveryCandidate?.count > 1" in source
    assert "syncRecoveredRoute(recoveredContext, recoveryCandidate.id);" in source
    assert "replaceRouteParams({ scriptId: parsed.scriptId, task: null, job: jobId });" in source
    assert "replaceRouteParams({ scriptId: null, task: parsed.task, job: jobId });" in source
    assert "syncRecoveredRoute(executionContext, jobId);" in source


def test_recovered_snapshot_is_painted_before_exactly_one_poll_loop_is_started():
    source = _source("js/views/exec.js")
    restore = source[source.index("function restoreJob(progress)"):]
    assert restore.index("applyProgress(progress);") < restore.index("beginPolling(activeJobId);")
    assert "if (recoveredProgress) restoreJob(recoveredProgress);" in source
    assert "const generation = pollGeneration;" in source
    assert "if (generation !== pollGeneration) return;" in source


def test_refresh_restores_hash_route_instead_of_forcing_dashboard():
    main = _source("js/main.js")
    router = _source("js/router.js")
    assert "await restoreRoute();" in main
    assert "await go('dash');" not in main
    assert "window.addEventListener('popstate', sync);" in router
    assert "window.addEventListener('hashchange', sync);" in router
    assert "window.history[mode === 'replace' ? 'replaceState' : 'pushState']" in router
    assert "if (requestId !== navigationId) return;" in router


def test_execution_context_is_encoded_in_route():
    scripts = _source("js/views/scripts.js")
    tasks = _source("js/views/tasks.js")
    execution = _source("js/views/exec.js")
    assert "go('exec', { scriptId: b.dataset.id });" in scripts
    assert "go('exec', { task: l.dataset.name });" in tasks
    assert "const routeScriptRaw = getRouteParam('scriptId');" in execution
    assert "effectiveScriptId ? api.get('/api/scripts') : api.get('/api/tasks')" in execution
    assert "task: taskSelect.value," in execution
    assert "job: null," in execution
    assert "const isCurrentRender = () => generation === renderGeneration && isNavigationCurrent(navigation);" in execution
    assert "if (!isCurrentRender()) return '';" in execution


def test_execution_center_only_renders_configured_devices():
    execution = _source("js/views/exec.js")
    assert ".filter((device) => device.configured);" in execution


def test_device_management_exposes_delete_and_complete_intake_form():
    devices = _source("js/views/devices.js")
    assert ".filter((device) => device.configured);" in devices
    assert "api.del(`/api/devices/${device.id}`)" in devices
    assert 'id="devDeleteConfirm"' in devices
    assert 'id="devResolution"' in devices
    assert 'id="devSystem"' in devices
    assert "name, brand, udid, resolution, os" in devices
