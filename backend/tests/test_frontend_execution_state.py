"""执行中心前端生命周期的静态回归契约。"""
from backend.app import config


def _source(relative: str) -> str:
    return (config.FRONTEND_DIR / relative).read_text(encoding="utf-8")


def test_theme_switch_does_not_rebuild_execution_center():
    source = _source("js/main.js")
    assert "if (key === 'cov') go(key);" in source
    assert "initThemeBar(() => go(getCurrentKey()))" not in source


def test_terminal_job_is_retained_for_page_restore():
    source = _source("js/views/exec.js")
    assert "const LAST_JOB_STORAGE_KEY = 'jdo.lastJobId';" in source
    assert "sessionStorage.setItem(LAST_JOB_STORAGE_KEY, activeJobId);" in source
    assert "[LAST_JOB_STORAGE_KEY, LAST_JOB_CONTEXT_KEY]" in source
    assert "const ACTIVE_JOB_CONTEXT_KEY = 'jdo.activeJobContext';" in source
    assert "storedContext === context" in source
    assert "clearStoredJobIds();" in source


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
    assert "routeScriptId ? api.get('/api/scripts') : api.get('/api/tasks')" in execution
    assert "replaceRouteParams({ task: taskSelect.value })" in execution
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
