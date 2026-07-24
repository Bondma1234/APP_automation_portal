/* 执行中心：按真实设备 ID 发起执行，并展示排队、预检、运行与多结果状态。 */
import { api } from '../api.js';
import { root, phead, toast, opt, mdHead, openModal } from '../ui.js';
import { store } from '../store.js';
import { getNavigationId, getRouteParam, go, isNavigationCurrent, replaceRouteParams } from '../router.js';

let pollTimer = null;
let pollGeneration = 0;
let pollFailures = 0;
let renderedLogs = 0;
let activeJob = null;
let activeJobId = '';
let latestProgress = null;
let recoveredProgress = null;
let recoveryNotice = '';
let cancelRequestInFlight = false;
let terminalHandled = false;
let selectedDevices = [];
let renderGeneration = 0;

const TERMINAL = new Set(['done', 'completed', 'failed', 'blocked', 'timeout', 'infrastructure_error', 'cancelled']);
const ACTIVE = new Set(['queued', 'preflight', 'running', 'cancelling']);
const ACTIVE_JOB_STORAGE_KEY = 'jdo.activeJobId';
const LAST_JOB_STORAGE_KEY = 'jdo.lastJobId';
const ACTIVE_JOB_CONTEXT_KEY = 'jdo.activeJobContext';
const LAST_JOB_CONTEXT_KEY = 'jdo.lastJobContext';
const STATE_META = {
  queued:               ['排队中', 'ti-clock', 'var(--color-background-secondary)', 'var(--color-text-secondary)'],
  preflight:            ['环境预检', 'ti-shield-check', 'var(--color-background-info)', 'var(--color-text-info)'],
  running:              ['执行中', 'ti-loader', 'var(--color-background-warning)', 'var(--color-text-warning)'],
  run:                  ['执行中', 'ti-loader', 'var(--color-background-warning)', 'var(--color-text-warning)'],
  passed:               ['通过', 'ti-check', 'var(--color-background-success)', 'var(--color-text-success)'],
  ok:                   ['通过', 'ti-check', 'var(--color-background-success)', 'var(--color-text-success)'],
  failed:               ['失败', 'ti-x', 'var(--color-background-danger)', 'var(--color-text-danger)'],
  fail:                 ['失败', 'ti-x', 'var(--color-background-danger)', 'var(--color-text-danger)'],
  skipped:              ['跳过', 'ti-player-skip-forward', 'var(--color-background-secondary)', 'var(--color-text-secondary)'],
  xfailed:              ['预期失败', 'ti-circle-minus', 'var(--color-background-info)', 'var(--color-text-info)'],
  xpassed:              ['意外通过', 'ti-alert-circle', 'var(--color-background-warning)', 'var(--color-text-warning)'],
  timeout:              ['超时', 'ti-clock-exclamation', 'var(--color-background-warning)', 'var(--color-text-warning)'],
  blocked:              ['阻塞', 'ti-ban', 'var(--color-background-warning)', 'var(--color-text-warning)'],
  not_run:              ['未执行', 'ti-minus', 'var(--color-background-secondary)', 'var(--color-text-tertiary)'],
  pending:              ['未执行', 'ti-minus', 'var(--color-background-secondary)', 'var(--color-text-tertiary)'],
  cancelled:            ['已取消', 'ti-player-stop', 'var(--color-background-secondary)', 'var(--color-text-secondary)'],
  infrastructure_error: ['环境异常', 'ti-server-off', 'var(--color-background-danger)', 'var(--color-text-danger)'],
};

function readStoredActiveJob() {
  try {
    return {
      id: sessionStorage.getItem(ACTIVE_JOB_STORAGE_KEY) || '',
      context: sessionStorage.getItem(ACTIVE_JOB_CONTEXT_KEY) || '',
    };
  } catch (_) { return { id: '', context: '' }; }
}

function readStoredLastJob(context) {
  try {
    const id = sessionStorage.getItem(LAST_JOB_STORAGE_KEY) || '';
    const storedContext = sessionStorage.getItem(LAST_JOB_CONTEXT_KEY) || '';
    // 最近一次终态仅在当前上下文恢复；活动任务则由 readStoredActiveJob 跨上下文恢复。
    return id && (!storedContext || storedContext === context)
      ? { id, context: storedContext }
      : { id: '', context: storedContext };
  } catch (_) { return { id: '', context: '' }; }
}

function storeActiveJobId(jobId, context = '') {
  activeJobId = String(jobId || '');
  try {
    if (activeJobId) {
      sessionStorage.setItem(ACTIVE_JOB_STORAGE_KEY, activeJobId);
      sessionStorage.setItem(LAST_JOB_STORAGE_KEY, activeJobId);
      if (context) {
        sessionStorage.setItem(ACTIVE_JOB_CONTEXT_KEY, context);
        sessionStorage.setItem(LAST_JOB_CONTEXT_KEY, context);
      }
    } else {
      // 终态只清除“活动”标记，保留最近一次 job，页面刷新/重新进入后仍能查看最终矩阵与日志。
      sessionStorage.removeItem(ACTIVE_JOB_STORAGE_KEY);
      sessionStorage.removeItem(ACTIVE_JOB_CONTEXT_KEY);
    }
  } catch (_) { /* sessionStorage 被禁用时仍可在当前页面执行 */ }
}

function clearStoredJobIds() {
  activeJobId = '';
  try {
    sessionStorage.removeItem(ACTIVE_JOB_STORAGE_KEY);
    sessionStorage.removeItem(LAST_JOB_STORAGE_KEY);
    sessionStorage.removeItem(ACTIVE_JOB_CONTEXT_KEY);
    sessionStorage.removeItem(LAST_JOB_CONTEXT_KEY);
  } catch (_) { /* ignore */ }
}

function executionContextFromProgress(progress, fallback = '') {
  const scriptId = Number(progress?.script_id);
  if (Number.isInteger(scriptId) && scriptId > 0) return `script:${scriptId}`;
  const task = String(progress?.task || '').trim();
  return task ? `task:${task}` : fallback;
}

function parseExecutionContext(context) {
  const script = /^script:(\d+)$/.exec(String(context || ''));
  if (script && Number(script[1]) > 0) return { type: 'script', scriptId: Number(script[1]) };
  const task = /^task:(.*)$/.exec(String(context || ''));
  if (task && task[1]) return { type: 'task', task: task[1] };
  return null;
}

function jobIdOf(job) {
  if (typeof job === 'string' || typeof job === 'number') return String(job);
  return String(job?.id || job?.job_id || job?.job || '');
}

function activeJobsOf(payload) {
  const rows = Array.isArray(payload)
    ? payload
    : (payload?.jobs || payload?.items || payload?.rows || (jobIdOf(payload) ? [payload] : []));
  return (Array.isArray(rows) ? rows : [])
    .filter((job) => jobIdOf(job))
    .filter((job) => typeof job !== 'object' || !job.status || ACTIVE.has(job.status));
}

function jobTime(job) {
  if (!job || typeof job !== 'object') return 0;
  for (const key of ['updated_at', 'started_at', 'created_at', 'queued_at']) {
    const value = Date.parse(job[key] || '');
    if (Number.isFinite(value)) return value;
  }
  return 0;
}

async function discoverActiveJob(context = '', allowGlobal = true) {
  try {
    const jobs = activeJobsOf(await api.get('/api/run/active'));
    if (!jobs.length) return null;
    const matches = context
      ? jobs.filter((job) => executionContextFromProgress(job) === context)
      : [];
    const pool = matches.length ? matches : (allowGlobal ? jobs : []);
    if (!pool.length) return null;
    const chosen = pool
      .map((job, index) => ({ job, index, time: jobTime(job) }))
      .sort((a, b) => b.time - a.time || a.index - b.index)[0]?.job;
    return {
      id: jobIdOf(chosen),
      context: executionContextFromProgress(chosen, context),
      snapshot: chosen,
      count: jobs.length,
    };
  } catch (_) {
    // 兼容尚未提供活动任务发现接口的旧服务；仍可通过 sessionStorage/URL 恢复。
    return null;
  }
}

function syncRecoveredRoute(context, jobId) {
  const parsed = parseExecutionContext(context);
  if (parsed?.type === 'script') {
    replaceRouteParams({ scriptId: parsed.scriptId, task: null, job: jobId });
  } else if (parsed?.type === 'task') {
    replaceRouteParams({ scriptId: null, task: parsed.task, job: jobId });
  } else {
    replaceRouteParams({ job: jobId });
  }
}

function stopPolling() {
  pollGeneration += 1;
  if (pollTimer) clearTimeout(pollTimer);
  pollTimer = null;
}

function esc(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
  })[ch]);
}

function bool(value, fallback = false) {
  if (value === undefined || value === null) return fallback;
  if (typeof value === 'string') return !['', '0', 'false', 'offline', 'no'].includes(value.toLowerCase());
  return Boolean(value);
}

function parseObject(value) {
  if (!value) return {};
  if (typeof value === 'object') return value;
  try { return JSON.parse(value); } catch (_) { return {}; }
}

function firstValue(...values) {
  for (const value of values) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (text && !['—', '-', 'null', 'undefined', 'unknown'].includes(text.toLowerCase())) return text;
  }
  return '';
}

function escapeRegExp(value) {
  return String(value || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function normalizePlatform(value) {
  const text = firstValue(value);
  if (!text) return '';
  if (/android\s+automotive|\baaos\b/i.test(text)) return text.replace(/android\s+automotive(?:\s+os)?/i, 'AAOS');
  return text;
}

function deviceRuntimeInfo(d, runtime = {}, preflight = {}) {
  const pfRuntime = parseObject(preflight.runtime);
  const pfDevice = parseObject(preflight.device);
  const runtimeOs = normalizePlatform(firstValue(runtime.os, pfRuntime.os));
  const platform = normalizePlatform(firstValue(
    runtime.platform, pfRuntime.platform, d.platform, d.platform_name, runtimeOs,
  ));
  const rawVersion = firstValue(
    runtime.android_version, pfRuntime.android_version,
    runtime.android_release, pfRuntime.android_release,
    runtime.os_version, pfRuntime.os_version,
    d.android_version, d.android_release, d.os_version,
  );
  const version = rawVersion.replace(/^(?:android|aaos)\s*/i, '');
  const rawApi = firstValue(
    runtime.api_level, pfRuntime.api_level,
    runtime.android_api_level, pfRuntime.android_api_level,
    runtime.sdk_int, pfRuntime.sdk_int,
    d.api_level, d.android_api_level, d.sdk_int,
  );
  const api = rawApi.replace(/^api\s*/i, '');
  let platformLabel = platform;
  if (!version && runtimeOs && (!platformLabel || /\d/.test(runtimeOs))) platformLabel = runtimeOs;
  if (version && !new RegExp(`(?:^|\\s)${escapeRegExp(version)}(?:$|\\s)`, 'i').test(platformLabel)) {
    platformLabel = `${platformLabel || 'Android'} ${version}`;
  }
  if (!platformLabel && !api) platformLabel = firstValue(d.os);
  if (api && !new RegExp(`\\bAPI\\s*${escapeRegExp(api)}\\b`, 'i').test(platformLabel)) {
    platformLabel = [platformLabel, `API ${api}`].filter(Boolean).join(' · ');
  }
  const model = firstValue(
    runtime.model, pfRuntime.model, pfDevice.model,
    runtime.device_model, pfRuntime.device_model, d.device_model, d.model,
  );
  const maker = firstValue(
    runtime.manufacturer, pfRuntime.manufacturer, pfDevice.manufacturer,
    runtime.device_brand, pfRuntime.device_brand, d.manufacturer, d.device_brand,
  );
  const modelLabel = maker && !new RegExp(escapeRegExp(maker), 'i').test(model)
    ? [maker, model].filter(Boolean).join(' ')
    : model;
  return {
    platformLabel,
    modelLabel,
    resolution: firstValue(runtime.resolution, pfRuntime.resolution, d.resolution),
    systemCheckedAt: firstValue(runtime.system_checked_at, pfRuntime.system_checked_at, d.system_checked_at),
  };
}

function normalDevice(d) {
  const runtime = parseObject(d.runtime || d.context);
  const preflight = parseObject(d.last_preflight || runtime.preflight || d.preflight);
  const system = deviceRuntimeInfo(d, runtime, preflight);
  const explicitSerial = runtime.serial || d.serial || d.device_serial || '';
  const serial = explicitSerial || d.udid || '';
  const configured = d.configured !== undefined
    ? bool(d.configured)
    : Boolean(explicitSerial && !['—', '-'].includes(String(explicitSerial).trim()));
  const reachable = runtime.reachable !== undefined
    ? bool(runtime.reachable)
    : (d.reachable !== undefined ? bool(d.reachable) : bool(d.online));
  return {
    raw: d,
    id: d.id ?? d.device_id,
    name: d.name || d.device_name || `设备 #${d.id ?? d.device_id ?? '-'}`,
    brand: d.brand || runtime.brand || '未分组',
    serial,
    legacyUdid: d.udid || '',
    configured,
    reachable,
    runtimeState: d.runtime_state || runtime.state || d.state || 'idle',
    locale: runtime.locale || d.locale || d.expected_locale || '',
    expectedLocale: d.expected_locale || '',
    appVersion: runtime.app_version || d.app_version || '',
    focus: runtime.focus || d.focus || '',
    os: system.platformLabel,
    platformLabel: system.platformLabel,
    model: system.modelLabel,
    resolution: system.resolution,
    systemCheckedAt: system.systemCheckedAt,
    preflight: d.last_preflight || runtime.preflight_status || d.preflight_status || '',
  };
}

function canRun(d) {
  // 可达性由本次执行的 preflight 最终确认；已配置设备即允许提交，繁忙设备进入队列。
  return d.id !== undefined && d.id !== null && d.configured && d.runtimeState !== 'quarantined';
}

function deviceStateBadge(d) {
  if (!d.configured) return '<span class="badge b-mut">未配置 serial</span>';
  if (d.runtimeState === 'quarantined') return '<span class="badge b-fail">已隔离 · 请重启服务</span>';
  if (!d.reachable) return '<span class="badge b-run">待预检</span>';
  if (d.runtimeState === 'running') return '<span class="badge b-run">执行中 · 可排队</span>';
  if (d.runtimeState === 'queued') return '<span class="badge b-run">已排队</span>';
  return '<span class="badge b-ok">可执行</span>';
}

function renderDevices(devices) {
  if (!devices.length) {
    return '<div class="sub" style="padding:14px;text-align:center;border:0.5px dashed var(--color-border-secondary);border-radius:var(--border-radius-md);">暂无台架，请先到“设备管理”配置真实 ADB serial。</div>';
  }
  return `<div class="exec-device-grid">${devices.map((d) => {
    const enabled = canRun(d);
    const context = [d.platformLabel, d.model && `型号 ${d.model}`, d.resolution,
      d.locale && `locale ${d.locale}`, d.appVersion && `App ${d.appVersion}`]
      .filter(Boolean).map(esc).join(' · ');
    return `<label class="exec-device-card${enabled ? '' : ' is-disabled'}">
      <span style="display:flex;align-items:flex-start;gap:9px;min-width:0;">
        <input type="checkbox" class="exd" value="${esc(d.id)}" data-brand="${esc(d.brand)}"${enabled ? '' : ' disabled'}>
        <span style="min-width:0;">
          <span style="display:block;color:var(--color-text-primary);font-weight:500;">${esc(d.name)}</span>
          <span class="exec-device-serial">${esc(d.serial || '未配置')}</span>
          ${context ? `<span class="exec-device-context">${context}</span>` : ''}
        </span>
      </span>
      ${deviceStateBadge(d)}
    </label>`;
  }).join('')}</div>`;
}

export async function render() {
  const generation = ++renderGeneration;
  const navigation = getNavigationId();
  const isCurrentRender = () => generation === renderGeneration && isNavigationCurrent(navigation);
  stopPolling();
  activeJob = null;
  activeJobId = '';
  latestProgress = null;
  recoveredProgress = null;
  recoveryNotice = '';
  cancelRequestInFlight = false;
  terminalHandled = false;
  renderedLogs = 0;

  const routeScriptRaw = getRouteParam('scriptId');
  const parsedScriptId = /^\d+$/.test(routeScriptRaw || '') ? Number(routeScriptRaw) : null;
  const routeScriptId = parsedScriptId && parsedScriptId > 0 ? parsedScriptId : null;
  const routeTask = getRouteParam('task');
  const routeJobId = String(getRouteParam('job') || '').trim();
  const routeContext = routeScriptId
    ? `script:${routeScriptId}`
    : (routeTask ? `task:${routeTask}` : '');
  const storedActive = readStoredActiveJob();

  // 活动 job 对页面上下文具有最高优先级：从其他模块返回时不能被执行中心默认任务覆盖。
  let recoveryCandidate = routeJobId
    ? { id: routeJobId, context: routeContext, count: 1, source: 'route' }
    : (storedActive.id ? { ...storedActive, count: 1, source: 'storage' } : null);
  if (!recoveryCandidate) {
    recoveryCandidate = await discoverActiveJob(
      routeContext || storedActive.context,
      !routeContext,
    );
    if (!isCurrentRender()) return '';
    if (recoveryCandidate) recoveryCandidate.source = 'discovery';
  }
  if (recoveryCandidate?.count > 1) {
    recoveryNotice = `检测到 ${recoveryCandidate.count} 个活动任务，已恢复最近任务 ${recoveryCandidate.id}`;
  }

  while (recoveryCandidate?.id) {
    try {
      recoveredProgress = await api.get(`/api/run/${encodeURIComponent(recoveryCandidate.id)}/progress`);
      if (!isCurrentRender()) return '';
      activeJob = recoveredProgress;
      latestProgress = recoveredProgress;
      const recoveredContext = executionContextFromProgress(
        recoveredProgress,
        recoveryCandidate.context || routeContext,
      );
      // 先写入活动和最近任务，再按终态只清活动标记，保证 URL 直达的终态也可再次恢复。
      storeActiveJobId(recoveryCandidate.id, recoveredContext);
      if (TERMINAL.has(recoveredProgress.status)) storeActiveJobId('');
      syncRecoveredRoute(recoveredContext, recoveryCandidate.id);
      recoveryCandidate.context = recoveredContext;
      break;
    } catch (err) {
      if (!isCurrentRender()) return '';
      if (/不存在|404|重启/i.test(err.message || '')) {
        const staleContext = recoveryCandidate.context || routeContext;
        const canDiscoverFallback = recoveryCandidate.source !== 'discovery';
        clearStoredJobIds();
        replaceRouteParams({ job: null });
        recoveryCandidate = canDiscoverFallback
          ? await discoverActiveJob(staleContext, !routeContext)
          : null;
        if (!isCurrentRender()) return '';
        if (recoveryCandidate) {
          recoveryCandidate.source = 'discovery';
          recoveryNotice = recoveryCandidate.count > 1
            ? `原任务已失效；检测到 ${recoveryCandidate.count} 个活动任务，已恢复最近任务 ${recoveryCandidate.id}`
            : `原任务已失效，已恢复活动任务 ${recoveryCandidate.id}`;
          continue;
        }
        recoveryNotice = err.message;
        break;
      } else {
        // 网络短暂异常时保留 job id，禁止误发起第二个任务，后续轮询继续恢复。
        const snapshot = recoveryCandidate.snapshot && typeof recoveryCandidate.snapshot === 'object'
          ? recoveryCandidate.snapshot
          : {};
        const recoveredContext = executionContextFromProgress(
          snapshot,
          recoveryCandidate.context || routeContext,
        );
        storeActiveJobId(recoveryCandidate.id, recoveredContext);
        syncRecoveredRoute(recoveredContext, recoveryCandidate.id);
        recoveredProgress = {
          ...snapshot,
          id: recoveryCandidate.id,
          status: snapshot.status || 'queued',
          rows: snapshot.rows || [],
          devices: snapshot.devices || [],
          logs: snapshot.logs || [],
        };
        activeJob = recoveredProgress;
        latestProgress = recoveredProgress;
        recoveryNotice = `活动任务恢复暂时失败：${err.message}`;
        recoveryCandidate.context = recoveredContext;
        break;
      }
    }
  }

  const recoveredContext = executionContextFromProgress(
    recoveredProgress,
    recoveryCandidate?.context || '',
  );
  const recoveredContextInfo = parseExecutionContext(recoveredContext);
  const effectiveScriptId = recoveredContextInfo?.type === 'script'
    ? recoveredContextInfo.scriptId
    : (recoveredProgress ? null : routeScriptId);
  const [rawDevices, source] = await Promise.all([
    api.get('/api/devices'),
    effectiveScriptId ? api.get('/api/scripts') : api.get('/api/tasks'),
  ]);
  if (!isCurrentRender()) return '';
  let tasks = effectiveScriptId ? [] : source;
  if (!recoveredProgress && routeScriptRaw && !routeScriptId) {
    replaceRouteParams({ scriptId: null });
    recoveryNotice = `无效的脚本编号「${routeScriptRaw}」，已切回按任务执行`;
  }
  if (effectiveScriptId) {
    const script = source.find((item) => Number(item.id) === effectiveScriptId);
    const restoredScript = recoveredContextInfo?.type === 'script'
      ? { id: effectiveScriptId, name: recoveredProgress?.task || `脚本 #${effectiveScriptId}` }
      : null;
    store.execScript = script
      ? { id: Number(script.id), name: script.name }
      : restoredScript;
    if (store.execScript) {
      replaceRouteParams({ task: null });
    } else {
      replaceRouteParams({ scriptId: null });
      tasks = await api.get('/api/tasks');
      if (!isCurrentRender()) return '';
      recoveryNotice = `脚本 #${effectiveScriptId} 不存在，已切回按任务执行`;
    }
  } else {
    store.execScript = null;
  }
  const names = tasks.map((t) => t.name);
  const recoveredTask = recoveredContextInfo?.type === 'task' ? recoveredContextInfo.task : '';
  if (recoveredTask && !names.includes(recoveredTask)) names.unshift(recoveredTask);
  const preferredTask = recoveredTask || routeTask || store.execTask;
  const selectedTask = preferredTask && names.includes(preferredTask) ? preferredTask : names[0];
  if (!recoveredProgress && routeTask && routeTask !== selectedTask) {
    replaceRouteParams({ task: selectedTask || null });
  }
  store.execTask = '';
  const pageContext = store.execScript
    ? `script:${store.execScript.id}`
    : `task:${selectedTask || ''}`;

  // LAST 只作为当前任务/脚本上下文的终态回看，不可跨上下文抢占页面。
  const storedLast = recoveredProgress ? { id: '' } : readStoredLastJob(pageContext);
  if (storedLast.id) {
    try {
      recoveredProgress = await api.get(`/api/run/${encodeURIComponent(storedLast.id)}/progress`);
      if (!isCurrentRender()) return '';
      activeJob = recoveredProgress;
      latestProgress = recoveredProgress;
      const lastContext = executionContextFromProgress(recoveredProgress, pageContext);
      storeActiveJobId(storedLast.id, lastContext);
      if (TERMINAL.has(recoveredProgress.status)) storeActiveJobId('');
      syncRecoveredRoute(lastContext, storedLast.id);
    } catch (err) {
      if (!isCurrentRender()) return '';
      if (/不存在|404|重启/i.test(err.message || '')) {
        clearStoredJobIds();
        recoveryNotice = err.message;
      } else {
        recoveryNotice = `最近任务恢复暂时失败：${err.message}`;
      }
    }
  } else if (!recoveredProgress) {
    activeJobId = '';
  }
  // 执行中心只展示已经登记真实 ADB serial 的台架；原型资产编号和其他占位记录
  // 即使仍残留在旧数据库中，也不再占用设备选择区域。
  const devices = (Array.isArray(rawDevices) ? rawDevices : rawDevices.items || rawDevices.rows || [])
    .map(normalDevice)
    .filter((device) => device.configured);
  const availableCount = devices.filter(canRun).length;
  const deviceBlock = `<div style="margin-bottom:14px;">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:7px;">
      <span class="mdlab">选择执行设备（按 device_id 提交）</span>
      <span class="sub">${availableCount} 台可执行</span>
    </div>${renderDevices(devices)}
  </div>`;
  const ctl = 'height:34px;font-size:13px;padding:0 10px;border-radius:var(--border-radius-md);';

  if (store.execScript) {
    const s = store.execScript;
    return phead('执行中心 · 自动化资产', '执行指定资产当前版本；开始前会完成设备和应用环境预检')
      + `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px;">
        <span style="display:inline-flex;align-items:center;gap:6px;height:34px;padding:0 12px;border-radius:var(--border-radius-md);background:var(--color-background-info);color:var(--color-text-info);font-size:13px;"><i class="ti ti-file-code" aria-hidden="true"></i> ${esc(s.name)}</span>
        <span class="lnk" id="exToTask" style="font-size:12px;">切回按任务执行</span>
        <span class="sub" style="margin-left:auto;">模式：真机</span>
      </div>${deviceBlock}${runAction(availableCount, recoveredProgress?.status)}${panels()}`;
  }

  return phead('执行中心', '选择任务和真实台架；设备繁忙时自动排队，预检不通过时标记为 BLOCKED')
    + `<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px;">
      <span class="sub">测试任务</span><select id="exTask" style="${ctl}width:210px;">${names.map((n) => opt(n, selectedTask)).join('')}</select>
      <span class="sub">执行模式：真机</span>
    </div>${deviceBlock}${runAction(availableCount, recoveredProgress?.status)}${panels()}`;
}

function runAction(availableCount, status) {
  const active = activeJobId && ACTIVE.has(status || 'queued');
  const cancelling = status === 'cancelling';
  return `<div class="exec-actions" style="display:flex;justify-content:flex-end;gap:8px;margin-bottom:12px;">
    <button id="stopBtn" class="danger-btn"${active ? '' : ' hidden'}${cancelling ? ' disabled' : ''}><i class="ti ${cancelling ? 'ti-loader-2 exec-spin' : 'ti-player-stop'}" style="vertical-align:-2px;" aria-hidden="true"></i> ${cancelling ? '终止中…' : '终止执行'}</button>
    <button id="runBtn" class="pbtn"${availableCount && !active ? '' : ' disabled'} data-available="${availableCount ? '1' : '0'}"><i class="ti ti-player-play" style="vertical-align:-2px;" aria-hidden="true"></i> 开始执行</button>
  </div>`;
}

function panels() {
  const legend = ['passed', 'failed', 'skipped', 'xfailed', 'timeout', 'blocked', 'not_run', 'cancelled', 'infrastructure_error']
    .map((state) => statePill(state)).join('');
  return `<div class="exec-progress-track"><div id="exBar"></div></div>
    <div id="exProg" class="exec-progress-line"><span>${statusPill('queued')}</span><span>等待发起执行</span></div>
    <div id="exContext" class="exec-context" style="display:none;"></div>
    <div style="display:flex;gap:5px;flex-wrap:wrap;margin:8px 0 10px;">${legend}</div>
    <div id="exMatrix" style="margin-bottom:13px;"></div>
    <div class="sub" style="margin-bottom:4px;">实时日志</div>
    <div id="exLog" class="exec-log">等待执行…</div>`;
}

function statePill(state, count) {
  const meta = STATE_META[state] || STATE_META.not_run;
  return `<span class="exec-state-pill" style="background:${meta[2]};color:${meta[3]};"><i class="ti ${meta[1]}" aria-hidden="true"></i>${meta[0]}${count === undefined ? '' : ` ${Number(count) || 0}`}</span>`;
}

function statusPill(status) {
  const normalized = status === 'completed' ? 'done' : status;
  const map = {
    queued: ['b-mut', '排队中'], preflight: ['b-info', '环境预检'], running: ['b-run', '执行中'], cancelling: ['b-run', '终止中'],
    done: ['b-ok', '已完成'], blocked: ['b-run', '已阻塞'], timeout: ['b-run', '已超时'],
    failed: ['b-fail', '执行失败'], infrastructure_error: ['b-fail', '环境异常'], cancelled: ['b-mut', '已取消'],
  };
  const item = map[normalized] || map.queued;
  return `<span class="badge ${item[0]}">${item[1]}</span>`;
}

export function init() {
  const el = root();
  const runBtn = el.querySelector('#runBtn');
  if (runBtn) runBtn.addEventListener('click', startRun);
  const stopBtn = el.querySelector('#stopBtn');
  if (stopBtn) stopBtn.addEventListener('click', confirmCancel);
  const toTask = el.querySelector('#exToTask');
  if (toTask) toTask.addEventListener('click', () => { store.execScript = null; go('exec'); });
  const taskSelect = el.querySelector('#exTask');
  if (taskSelect) {
    taskSelect.addEventListener('change', () => replaceRouteParams({
      scriptId: null,
      task: taskSelect.value,
      job: null,
    }));
  }
  if (recoveryNotice) toast(recoveryNotice);
  if (recoveredProgress) restoreJob(recoveredProgress);
}

async function startRun() {
  const el = root();
  const runBtn = el.querySelector('#runBtn');
  const checked = Array.from(el.querySelectorAll('.exd:checked'));
  const deviceIds = checked.map((c) => /^\d+$/.test(c.value) ? Number(c.value) : c.value);
  const brands = [...new Set(checked.map((c) => c.dataset.brand).filter(Boolean))];
  if (!deviceIds.length) { toast('请至少选择一台可执行的真实设备'); return; }

  selectedDevices = checked.map((c) => ({ id: c.value, brand: c.dataset.brand, label: c.closest('label')?.querySelector('.exec-device-serial')?.textContent || c.value }));
  runBtn.disabled = true;
  runBtn.innerHTML = '<i class="ti ti-loader-2 exec-spin" style="vertical-align:-2px;" aria-hidden="true"></i> 正在提交…';
  const log = el.querySelector('#exLog');
  log.innerHTML = '';
  log.style.color = 'var(--color-text-primary)';

  try {
    const body = { device_ids: deviceIds, brands, execution_mode: 'real' };
    const taskName = store.execScript ? '' : el.querySelector('#exTask').value;
    if (taskName) replaceRouteParams({ task: taskName });
    const job = store.execScript
      ? await api.post(`/api/scripts/${store.execScript.id}/run`, body)
      : await api.post('/api/run', { ...body, task: taskName });
    const jobId = job.job || job.id;
    if (!jobId) throw new Error('服务端未返回 job id');
    activeJob = { ...job, status: job.status || 'queued' };
    latestProgress = activeJob;
    terminalHandled = false;
    cancelRequestInFlight = false;
    const executionContext = store.execScript ? `script:${store.execScript.id}` : `task:${taskName}`;
    storeActiveJobId(jobId, executionContext);
    syncRecoveredRoute(executionContext, jobId);
    const columns = normalizeColumns(job);
    drawMatrix(job.rows || [], columns);
    updateProgress(job, 'queued');
    syncRunControls('queued');
    renderedLogs = 0;
    beginPolling(jobId);
  } catch (err) {
    toast(err.message);
    runBtn.innerHTML = '<i class="ti ti-player-play" style="vertical-align:-2px;" aria-hidden="true"></i> 开始执行';
    runBtn.disabled = runBtn.dataset.available !== '1';
  }
}

function beginPolling(jobId) {
  if (!jobId) { toast('服务端未返回 job id'); syncRunControls('failed'); return; }
  stopPolling();
  const generation = pollGeneration;
  pollFailures = 0;
  const poll = async () => {
    if (generation !== pollGeneration) return;
    // 已离开执行中心时停止页面轮询；sessionStorage 中的 id 供返回时恢复。
    if (!root().querySelector('#exProg')) { pollTimer = null; return; }
    let p;
    try {
      p = await api.get(`/api/run/${jobId}/progress`);
    } catch (err) {
      if (generation !== pollGeneration) return;
      pollFailures += 1;
      if (pollFailures === 1) toast(`进度更新失败，正在重试：${err.message}`);
      pollTimer = setTimeout(poll, Math.min(500 * (2 ** pollFailures), 5000));
      return;
    }
    if (generation !== pollGeneration) return;
    pollFailures = 0;
    applyProgress(p);
    if (TERMINAL.has(p.status)) {
      finishJob(p);
      return;
    }
    pollTimer = setTimeout(poll, 500);
  };
  pollTimer = setTimeout(poll, 0);
}

function restoreJob(progress) {
  const columns = normalizeColumns(progress);
  drawMatrix(progress.rows || [], columns);
  const log = root().querySelector('#exLog');
  if (log) {
    log.innerHTML = '';
    log.style.color = 'var(--color-text-primary)';
  }
  renderedLogs = 0;
  applyProgress(progress);
  if (TERMINAL.has(progress.status)) {
    finishJob(progress, true);
  } else if (activeJobId) {
    beginPolling(activeJobId);
  }
}

function applyProgress(p) {
  latestProgress = p;
  activeJob = { ...(activeJob || {}), ...p };
  const shown = cancelRequestInFlight && ACTIVE.has(p.status) && p.status !== 'cancelling'
    ? { ...p, status: 'cancelling' }
    : p;
  paintCells(shown);
  updateProgress(shown);
  paintContext(p);
  appendLogs(p.logs || []);
  syncRunControls(shown.status);
}

function syncRunControls(status) {
  const el = root();
  const runBtn = el.querySelector('#runBtn');
  const stopBtn = el.querySelector('#stopBtn');
  const active = Boolean(activeJobId) && ACTIVE.has(status || 'queued');
  if (runBtn) {
    runBtn.disabled = active || runBtn.dataset.available !== '1';
    runBtn.innerHTML = '<i class="ti ti-player-play" style="vertical-align:-2px;" aria-hidden="true"></i> 开始执行';
  }
  if (stopBtn) {
    stopBtn.hidden = !active;
    const cancelling = status === 'cancelling' || cancelRequestInFlight;
    stopBtn.disabled = cancelling;
    stopBtn.innerHTML = `<i class="ti ${cancelling ? 'ti-loader-2 exec-spin' : 'ti-player-stop'}" style="vertical-align:-2px;" aria-hidden="true"></i> ${cancelling ? '终止中…' : '终止执行'}`;
  }
}

function finishJob(p, silent = false) {
  if (terminalHandled) return;
  terminalHandled = true;
  stopPolling();
  cancelRequestInFlight = false;
  storeActiveJobId('');
  syncRunControls(p.status);
  appendSummary(p);
  if (!silent && p.status === 'cancelled') toast('执行已终止，已完成结果已保留');
}

function confirmCancel() {
  if (!activeJobId || cancelRequestInFlight || TERMINAL.has(latestProgress?.status)) return;
  const status = latestProgress?.status || activeJob?.status || 'queued';
  const queued = status === 'queued';
  const deviceCount = (latestProgress?.devices || activeJob?.devices || selectedDevices || []).length;
  const scope = deviceCount ? `本次任务涉及 ${deviceCount} 台设备。` : '';
  const html = mdHead('终止执行')
    + `<div style="font-size:12.5px;line-height:1.7;color:var(--color-text-secondary);margin-bottom:15px;">${queued
      ? `当前任务仍在排队。终止后将从设备队列移除，不会启动环境预检和 pytest。${esc(scope)}`
      : `将停止仍在预检或运行中的自动化任务。已完成结果会保留，其余用例标记为已取消。${esc(scope)}`}</div>`
    + '<div style="display:flex;justify-content:flex-end;gap:8px;"><button id="mdCancel" class="gbtn">继续执行</button><button id="cancelRunOk" class="danger-btn"><i class="ti ti-player-stop" style="vertical-align:-2px;" aria-hidden="true"></i> 确认终止</button></div>';
  const modal = openModal(html, 430);
  modal.querySelector('#cancelRunOk').addEventListener('click', () => requestCancel(modal));
}

async function requestCancel(modal) {
  if (!activeJobId || cancelRequestInFlight) return;
  const jobId = activeJobId;
  const previousStatus = latestProgress?.status || activeJob?.status || 'running';
  cancelRequestInFlight = true;
  modal.remove();
  updateProgress({ ...(latestProgress || activeJob || {}), status: 'cancelling' });
  syncRunControls('cancelling');
  try {
    const response = await api.post(`/api/run/${encodeURIComponent(jobId)}/cancel`);
    if (terminalHandled || activeJobId !== jobId) return;
    const status = response?.status || 'cancelling';
    const shownStatus = TERMINAL.has(status) ? 'cancelling' : status;
    updateProgress({ ...(latestProgress || activeJob || {}), status: shownStatus });
    syncRunControls(shownStatus);
    toast(response?.accepted === false ? '任务已进入终态，正在同步结果' : '终止请求已提交');
  } catch (err) {
    if (terminalHandled || activeJobId !== jobId) return;
    cancelRequestInFlight = false;
    const currentStatus = latestProgress?.status || previousStatus;
    updateProgress({ ...(latestProgress || activeJob || {}), status: currentStatus });
    syncRunControls(currentStatus);
    toast(`终止失败：${err.message}`);
  }
}

function countsOf(p) {
  return p.counts || p.state_counts || p.outcome_counts || {};
}

function caseCountsOf(p) {
  return p.case_counts || p.functional_case_counts || {};
}

function compactOutcomeText(counts) {
  const labels = [
    ['passed', '通过'], ['failed', '失败'], ['skipped', '跳过'], ['xfailed', '预期失败'],
    ['timeout', '超时'], ['blocked', '阻塞'], ['not_run', '未执行'], ['cancelled', '已取消'],
    ['infrastructure_error', '环境异常'],
  ];
  const values = labels
    .map(([key, label]) => [label, Number(counts[key] ?? (key === 'passed' ? counts.ok : key === 'failed' ? counts.fail : 0) ?? 0)])
    .filter(([, value]) => value > 0)
    .map(([label, value]) => `${label} ${value}`);
  return values.length ? values.join(' / ') : '尚无结果';
}

function updateProgress(p, fallbackStatus) {
  const status = p.status || fallbackStatus || 'queued';
  const counts = countsOf(p);
  const caseCounts = caseCountsOf(p);
  const nodeTotal = Number(p.pytest_nodes_total ?? p.node_total ?? activeJob?.pytest_nodes_total ?? activeJob?.node_total ?? p.total ?? activeJob?.total ?? 0);
  const nodeDone = Number(p.pytest_nodes_completed ?? p.node_completed ?? p.node_done ?? activeJob?.node_done ?? p.done ?? 0);
  const caseTotal = Number(p.functional_cases_total ?? p.case_total ?? activeJob?.functional_cases_total ?? activeJob?.case_total ?? 0);
  const caseDone = Number(p.functional_cases_completed ?? p.case_completed ?? p.case_done ?? 0);
  const denominator = nodeTotal || Number(p.total || 0);
  const hasNodeProgress = p.pytest_nodes_completed !== undefined
    || p.node_completed !== undefined || p.node_done !== undefined;
  const rawNumerator = hasNodeProgress ? nodeDone : Number(p.done || 0);
  const numerator = Math.min(rawNumerator, denominator || rawNumerator);
  const pct = denominator ? Math.round((numerator / denominator) * 100) : 0;
  const bar = root().querySelector('#exBar');
  if (bar) bar.style.width = `${pct}%`;
  const nodeResultText = Object.keys(counts).length ? `（${compactOutcomeText(counts)}）` : '';
  const caseText = caseTotal
    ? `<span>功能用例 ${caseDone || 0}/${caseTotal}${Object.keys(caseCounts).length ? `（${compactOutcomeText(caseCounts)}）` : ''}</span>`
    : '';
  const line = root().querySelector('#exProg');
  if (line) line.innerHTML = `${statusPill(status)}<span>pytest 节点 ${nodeDone}/${nodeTotal}${nodeResultText}</span>${caseText}`;
}

function appendLogs(lines) {
  const log = root().querySelector('#exLog');
  if (!log) return;
  for (; renderedLogs < lines.length; renderedLogs++) {
    const line = String(lines[renderedLogs] ?? '');
    const div = document.createElement('div');
    div.textContent = line;
    if (/失败|异常|ERROR|FAIL/i.test(line)) div.style.color = 'var(--color-text-danger)';
    else if (/阻塞|超时|WARN/i.test(line)) div.style.color = 'var(--color-text-warning)';
    log.appendChild(div);
  }
}

function appendSummary(p) {
  const log = root().querySelector('#exLog');
  if (!log) return;
  const counts = countsOf(p);
  const d = document.createElement('div');
  d.style.cssText = 'margin-top:7px;padding-top:7px;border-top:0.5px solid var(--color-border-tertiary);';
  d.innerHTML = `${statusPill(p.status)} <span style="margin-left:5px;">${esc(p.summary || `通过 ${counts.passed ?? counts.ok ?? 0}，失败 ${counts.failed ?? counts.fail ?? 0}，未执行 ${counts.not_run ?? 0}，已取消 ${counts.cancelled ?? 0}`)}</span>`;
  log.appendChild(d);
}

function normalizeColumns(job) {
  const cols = job.devices || job.columns || job.brands || [];
  if (cols.length) return cols.map((item, index) => {
    if (typeof item === 'string') return { key: item, label: item, column: item, index };
    return {
      key: item.column ?? item.id ?? item.device_id ?? index,
      column: item.column ?? item.id ?? item.device_id ?? index,
      label: item.name || item.device_name || item.brand || item.serial || `设备 ${index + 1}`,
      serial: item.serial || item.device_serial || '', index,
    };
  });
  return selectedDevices.map((d, index) => ({ key: d.id, column: index, label: d.brand || d.label, serial: d.label, index }));
}

function drawMatrix(rows, columns) {
  const safeColumns = columns.length ? columns : [{ key: 0, column: 0, label: '设备' }];
  let html = `<div class="exec-matrix" style="grid-template-columns:minmax(150px,1.4fr) repeat(${safeColumns.length},minmax(125px,1fr));"><div></div>`
    + safeColumns.map((c) => `<div class="exec-matrix-head"><span>${esc(c.label)}</span>${c.serial ? `<small>${esc(c.serial)}</small>` : ''}</div>`).join('');
  rows.forEach((row, ri) => {
    const label = typeof row === 'string' ? row : row.label || row.name || row.nodeid || row.case_id || `节点 ${ri + 1}`;
    const key = typeof row === 'object' ? (row.row ?? row.index ?? ri) : ri;
    html += `<div class="exec-matrix-label" title="${esc(label)}">${esc(label)}</div>`;
    safeColumns.forEach((column, ci) => {
      html += `<div id="cell-${esc(key)}-${esc(column.column ?? ci)}" data-fallback-id="cell-${ri}-${ci}" class="exec-matrix-cell" title="未执行">${stateIcon('not_run')}</div>`;
    });
  });
  html += '</div>';
  const target = root().querySelector('#exMatrix');
  if (target) target.innerHTML = html;
}

function stateIcon(state) {
  const meta = STATE_META[state] || STATE_META.not_run;
  return `<i class="ti ${meta[1]}" aria-hidden="true"></i><span>${meta[0]}</span>`;
}

function paintCells(p) {
  const el = root();
  const cells = p.cells || {};
  Object.entries(cells).forEach(([key, rawState]) => {
    let cell = el.querySelector(`#cell-${CSS.escape(key)}`);
    if (!cell) cell = Array.from(el.querySelectorAll('.exec-matrix-cell')).find((node) => node.dataset.fallbackId === `cell-${key}`);
    if (!cell) return;
    const state = rawState === 'ok' ? 'passed' : rawState === 'fail' ? 'failed' : rawState === 'run' ? 'running' : (rawState || 'not_run');
    const meta = STATE_META[state] || STATE_META.not_run;
    cell.dataset.state = state;
    cell.style.background = meta[2];
    cell.style.color = meta[3];
    cell.title = meta[0];
    cell.innerHTML = stateIcon(state);
  });
}

function paintContext(p) {
  const raw = p.device_context || p.devices || {};
  const preflight = p.preflight || {};
  const states = p.device_states || {};
  const list = Array.isArray(raw) ? raw : Object.entries(raw).map(([column, value]) => ({ column, ...(typeof value === 'object' ? value : { serial: value }) }));
  const columns = normalizeColumns({ devices: list });
  if (!columns.length && !Object.keys(preflight).length) return;
  const contextEl = root().querySelector('#exContext');
  if (!contextEl) return;
  const source = list.length ? list : Object.keys(preflight).map((column) => ({ column }));
  contextEl.style.display = 'grid';
  contextEl.innerHTML = source.map((d, index) => {
    const column = d.column ?? d.id ?? d.device_id ?? index;
    const pf = preflight[column] || preflight[String(column)] || d.preflight || {};
    const pfRuntime = parseObject(pf.runtime);
    const runtime = { ...pfRuntime, ...parseObject(d.runtime || d.context) };
    const system = deviceRuntimeInfo(d, runtime, pf);
    const rawState = states[column] || states[String(column)] || d.state || p.status;
    const state = typeof rawState === 'object' ? (rawState.status || p.status) : rawState;
    const queuePosition = typeof rawState === 'object' ? rawState.queue_position : null;
    const name = d.name || d.device_name || d.brand || d.serial || columns[index]?.label || `设备 ${index + 1}`;
    const serial = d.serial || d.device_serial || pf.device?.serial || columns[index]?.serial || '';
    const locale = d.locale || pf.locale || pfRuntime.locale || '';
    const version = d.app_version || pf.app_version || pfRuntime.version || '';
    const reason = pf.reason || pf.error || pf.summary || d.reason || '';
    return `<div><div style="display:flex;align-items:center;gap:6px;"><b>${esc(name)}</b>${statusPill(state)}</div>
      <div class="sub" style="margin-top:3px;">${[serial, system.platformLabel, system.modelLabel && `型号 ${system.modelLabel}`, system.resolution, locale && `locale ${locale}`, version && `App ${version}`, queuePosition && `队列第 ${queuePosition} 位`].filter(Boolean).map(esc).join(' · ') || '等待设备上下文'}</div>
      ${reason ? `<div style="font-size:11px;color:var(--color-text-warning);margin-top:3px;">${esc(reason)}</div>` : ''}</div>`;
  }).join('');
}
