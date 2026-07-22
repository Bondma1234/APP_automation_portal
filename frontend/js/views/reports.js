/* 报告中心：同时呈现 pytest 节点结果、功能用例口径与真实执行环境。 */
import { api } from '../api.js';
import { root, phead, btn, badge, chip, toast, mdHead, openModal } from '../ui.js';
import { store } from '../store.js';
import { go } from '../router.js';

const RESULT_META = {
  passed:               ['b-ok', '通过'],
  ok:                   ['b-ok', '通过'],
  '通过':                ['b-ok', '通过'],
  failed:               ['b-fail', '失败'],
  fail:                 ['b-fail', '失败'],
  '失败':                ['b-fail', '失败'],
  skipped:              ['b-mut', '跳过'],
  '跳过':                ['b-mut', '跳过'],
  xfailed:              ['b-info', '预期失败'],
  '预期失败':             ['b-info', '预期失败'],
  xpassed:              ['b-run', '意外通过'],
  timeout:              ['b-run', '超时'],
  '超时':                ['b-run', '超时'],
  blocked:              ['b-run', '阻塞'],
  '阻塞':                ['b-run', '阻塞'],
  not_run:              ['b-mut', '未执行'],
  '未执行':               ['b-mut', '未执行'],
  infrastructure_error: ['b-fail', '环境异常'],
  '环境异常':             ['b-fail', '环境异常'],
  '基础设施错误':         ['b-fail', '环境异常'],
  incomplete:            ['b-mut', '未完成'],
  '未完成':              ['b-mut', '未完成'],
  partial:              ['b-run', '部分完成'],
  '部分完成':             ['b-run', '部分完成'],
  cancelled:            ['b-mut', '已取消'],
  canceled:             ['b-mut', '已取消'],
  '已取消':               ['b-mut', '已取消'],
  '取消':                 ['b-mut', '已取消'],
  running:              ['b-run', '执行中'],
  queued:               ['b-mut', '排队中'],
};

function esc(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
  })[ch]);
}

function number(...values) {
  const value = values.find((v) => v !== undefined && v !== null && v !== '');
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}

function resultBadge(value) {
  const key = String(value || 'not_run').toLowerCase();
  const meta = RESULT_META[key] || RESULT_META[value] || ['b-mut', esc(value || '未知')];
  return badge(meta[0], meta[1]);
}

function modeBadge(value) {
  const mode = String(value || '').toLowerCase();
  if (!mode) return badge('b-mut', '未知');
  if (['real', 'device', '真机'].includes(mode)) return badge('b-info', '真机');
  if (['demo', 'simulated', 'simulation', '模拟'].includes(mode)) return badge('b-mut', '模拟');
  return badge('b-mut', esc(value));
}

function counts(r) {
  let nested = r.outcome_counts || r.counts || r.state_counts || {};
  if (typeof nested === 'string') {
    try { nested = JSON.parse(nested); } catch (_) { nested = {}; }
  }
  const get = (name, legacy) => number(
    nested[name], r[`${name}_count`], r[`node_${name}`], r[`pytest_nodes_${name}`], legacy,
  );
  const nodeTotal = number(r.pytest_nodes_total, r.node_total, r.total);
  const passed = get('passed', r.pass);
  const failedLegacy = r.pytest_nodes_total == null && r.node_total == null ? Math.max(number(r.total) - number(r.pass), 0) : undefined;
  const result = {
    passed,
    failed: get('failed', failedLegacy),
    skipped: get('skipped'),
    xfailed: get('xfailed'),
    xpassed: get('xpassed'),
    timeout: get('timeout'),
    blocked: get('blocked'),
    not_run: get('not_run'),
    cancelled: get('cancelled'),
    infrastructure_error: get('infrastructure_error'),
  };
  const computedCompleted = Object.entries(result).reduce(
    (sum, [key, value]) => sum + (['not_run', 'cancelled'].includes(key) ? 0 : value), 0,
  );
  return {
    ...result,
    nodeTotal,
    nodeCompleted: number(r.pytest_nodes_completed, r.node_completed, r.node_done, computedCompleted),
    caseTotal: number(r.functional_cases_total, r.case_total, r.total),
    caseCompleted: number(r.functional_cases_completed, r.case_completed, r.case_done, r.total),
    casePassed: number(r.functional_cases_passed, r.case_passed, r.pass),
    caseFailed: number(r.functional_cases_failed, r.case_failed, Math.max(number(r.total) - number(r.pass), 0)),
    caseSkipped: number(r.functional_cases_skipped, r.case_skipped),
    caseXfailed: number(r.functional_cases_xfailed, r.case_xfailed),
    caseTimeout: number(r.functional_cases_timeout, r.case_timeout),
    caseBlocked: number(r.functional_cases_blocked, r.case_blocked),
    caseNotRun: number(r.functional_cases_not_run, r.case_not_run),
    caseCancelled: number(r.functional_cases_cancelled, r.case_cancelled),
    caseInfrastructureError: number(r.functional_cases_infrastructure_error, r.case_infrastructure_error),
  };
}

function executionContext(r) {
  let preflight = r.preflight || r.device_context || {};
  if (typeof preflight === 'string') {
    try { preflight = JSON.parse(preflight); } catch (_) { preflight = { summary: preflight }; }
  }
  return {
    deviceId: r.device_id ?? preflight.device_id,
    name: r.device_name || preflight.device_name || r.brand || '',
    serial: r.device_serial || r.serial || preflight.serial || '',
    locale: r.locale || preflight.locale || '',
    appVersion: r.app_version || preflight.app_version || '',
    mode: r.execution_mode || r.mode || preflight.execution_mode || '',
    model: r.device_model || preflight.model || '',
    os: r.device_os || preflight.os || '',
    license: r.license || preflight.license || '',
    account: r.account || preflight.account || '',
    summary: preflight.summary || preflight.reason || '',
    artifact: r.artifact_hash || r.artifact_sha256 || '',
  };
}

function filterQuery() {
  const f = store.repFilter;
  const status = f.status === '全部状态' ? '' : f.status;
  return new URLSearchParams({
    date_from: f.from || '', date_to: f.to || '', app: f.app === '全部 App' ? '' : (f.app || ''),
    brand: f.brand === '全部品牌' ? '' : (f.brand || ''), status: status || '',
  }).toString();
}

function option(value, label, current) {
  return `<option value="${esc(value)}"${value === current ? ' selected' : ''}>${esc(label)}</option>`;
}

export async function render() {
  const f = store.repFilter;
  const raw = await api.get(`/api/reports?${filterQuery()}`);
  const reports = Array.isArray(raw) ? raw : raw.items || raw.rows || [];
  const currentStatus = f.status === '全部状态' ? '' : f.status;
  const appOpts = option('', '全部 App', f.app === '全部 App' ? '' : f.app)
    + store.meta.apps.map((a) => option(a, a, f.app)).join('');
  const brOpts = option('', '全部品牌', f.brand === '全部品牌' ? '' : f.brand)
    + store.meta.brands.map((b) => option(b, b, f.brand)).join('');
  const stOpts = [
    ['', '全部状态'], ['通过', '通过'], ['失败', '失败'], ['未完成', '未完成'], ['部分完成', '部分完成'], ['阻塞', '阻塞'], ['超时', '超时'], ['已取消', '已取消'], ['环境异常', '环境异常'],
  ].map(([value, label]) => option(value, label, currentStatus)).join('');
  const ctl = 'height:34px;font-size:13px;padding:0 10px;border-radius:var(--border-radius-md);';
  const toolbar = `<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px;">
    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
      <input id="rFrom" type="date" value="${esc(f.from)}" style="${ctl}width:150px;"><span class="sub">至</span>
      <input id="rTo" type="date" value="${esc(f.to)}" style="${ctl}width:150px;">
      <select id="rApp" style="${ctl}width:125px;">${appOpts}</select>
      <select id="rBrand" style="${ctl}width:115px;">${brOpts}</select>
      <select id="rStatus" style="${ctl}width:120px;">${stOpts}</select>${btn('查询', 'ti-search', 1, 'rQuery')}
    </div><div style="display:flex;gap:8px;">${btn('语音测试报告', 'ti-microphone', 0, 'rVoiceReports')}${btn('导出 Excel', 'ti-file-export', 0, 'rExport')}</div></div>`;

  let body = reports.length ? '' : '<tr><td colspan="10" class="sub" style="text-align:center;padding:18px;">无匹配报告</td></tr>';
  reports.forEach((r, i) => {
    const c = counts(r);
    const ctx = executionContext(r);
    const status = r.status || (c.cancelled ? '已取消' : c.failed || c.timeout || c.infrastructure_error ? '失败' : c.blocked ? '阻塞' : '通过');
    const nodeText = `${c.passed}/${c.nodeTotal}`;
    const nodeAbnormal = [
      c.blocked && `阻塞 ${c.blocked}`, c.timeout && `超时 ${c.timeout}`,
      c.not_run && `未执行 ${c.not_run}`, c.cancelled && `已取消 ${c.cancelled}`,
      c.infrastructure_error && `环境异常 ${c.infrastructure_error}`,
    ].filter(Boolean).join(' · ');
    const nodeSub = nodeAbnormal || (c.nodeCompleted < c.nodeTotal
      ? `完成 ${c.nodeCompleted}` : `${c.skipped + c.xfailed} 跳过/预期失败`);
    const caseText = `${c.casePassed}/${c.caseTotal}`;
    const caseAbnormal = [
      c.caseBlocked && `阻塞 ${c.caseBlocked}`, c.caseTimeout && `超时 ${c.caseTimeout}`,
      c.caseNotRun && `未执行 ${c.caseNotRun}`, c.caseCancelled && `已取消 ${c.caseCancelled}`,
      c.caseInfrastructureError && `环境异常 ${c.caseInfrastructureError}`,
    ].filter(Boolean).join(' · ');
    const caseSub = caseAbnormal || `完成 ${c.caseCompleted}`;
    const deviceTitle = [ctx.serial, ctx.locale && `locale ${ctx.locale}`, ctx.appVersion && `App ${ctx.appVersion}`].filter(Boolean).join(' · ');
    body += `<tr class="rprow hov" data-i="${i}" style="cursor:pointer;">
      <td>#${esc(r.id)}</td><td>${esc(r.task)}</td>
      <td><div>${esc(ctx.name || r.brand || '—')}</div><div class="report-subline" title="${esc(deviceTitle)}">${esc(ctx.serial || '无 serial')}</div></td>
      <td><div>${nodeText}</div><div class="report-subline">${nodeSub}</div></td>
      <td><div>${caseText}</div><div class="report-subline">${caseSub}</div></td>
      <td class="sub">${esc(r.dur || r.duration || '—')}</td><td>${resultBadge(status)}</td>
      <td class="sub">${esc(String(r.time || r.created_at || '').slice(5))}</td>
      <td>${modeBadge(ctx.mode)}</td>
      <td style="text-align:right;"><div style="display:inline-flex;align-items:center;justify-content:flex-end;gap:6px;">
        <button class="iconbtn alBtn" data-id="${esc(r.id)}" title="打开 Allure" aria-label="打开 Allure" style="width:auto;padding:0 8px;gap:4px;"><i class="ti ti-external-link" aria-hidden="true"></i> Allure</button>
        <button class="iconbtn rpDeleteBtn" data-id="${esc(r.id)}" data-task="${esc(r.task)}" data-device="${esc(ctx.name || r.brand || '—')}" data-time="${esc(r.time || r.created_at || '')}" title="删除报告" aria-label="删除报告 #${esc(r.id)}" style="color:var(--color-text-danger);border-color:var(--color-background-danger);"><i class="ti ti-trash" aria-hidden="true"></i></button>
      </div></td>
    </tr>`;
    body += `<tr class="rpdet" data-i="${i}" style="display:none;"><td colspan="10" style="padding:4px 7px 10px;">${detail(r)}</td></tr>`;
  });

  return phead('测试报告', '分开呈现 pytest 节点与功能用例口径；展开可核对设备、环境和每条结果', `<span class="sub">共 ${reports.length} 条</span>`)
    + toolbar
    + `<table class="tbl"><thead><tr><th>编号</th><th>任务/资产</th><th>执行设备</th><th>pytest 节点<br><span class="report-head-note">通过/总数</span></th><th>功能用例<br><span class="report-head-note">通过/总数</span></th><th>耗时</th><th>结果</th><th>时间</th><th>模式</th><th style="text-align:right;">操作</th></tr></thead><tbody>${body}</tbody></table>`;
}

function detail(r) {
  const c = counts(r);
  const ctx = executionContext(r);
  const outcomeChips = [
    ['通过', c.passed, 'var(--color-text-success)'], ['失败', c.failed, 'var(--color-text-danger)'],
    ['跳过', c.skipped, 'var(--color-text-secondary)'], ['预期失败', c.xfailed, 'var(--color-text-info)'],
    ['超时', c.timeout, 'var(--color-text-warning)'], ['阻塞', c.blocked, 'var(--color-text-warning)'],
    ['未执行', c.not_run, 'var(--color-text-secondary)'], ['已取消', c.cancelled, 'var(--color-text-secondary)'],
    ['环境异常', c.infrastructure_error, 'var(--color-text-danger)'],
  ].filter(([, value], index) => value || index < 2)
    .map(([label, value, color]) => chip(`${label} `, `<span style="color:${color}">${value}</span>`)).join('');
  const contextChips = [
    ctx.serial && chip('serial ', esc(ctx.serial)), ctx.locale && chip('locale ', esc(ctx.locale)),
    ctx.appVersion && chip('App ', esc(ctx.appVersion)), ctx.model && chip('设备 ', esc(ctx.model)),
    ctx.os && chip('系统 ', esc(ctx.os)), ctx.mode && chip('模式 ', esc(ctx.mode)),
    ctx.artifact && chip('制品 ', `<span title="${esc(ctx.artifact)}" style="font-family:var(--font-mono);">${esc(ctx.artifact.slice(0, 12))}</span>`),
  ].filter(Boolean).join('');
  const head = `<div class="report-detail-head">
    <div class="report-detail-group"><span class="mdlab">PYTEST 节点 ${c.nodeCompleted}/${c.nodeTotal}</span>${outcomeChips}</div>
    <div class="report-detail-group"><span class="mdlab">功能用例 ${c.caseCompleted}/${c.caseTotal}</span>${chip('通过 ', `<span style="color:var(--color-text-success)">${c.casePassed}</span>`)}${chip('失败 ', `<span style="color:var(--color-text-danger)">${c.caseFailed}</span>`)}${c.caseSkipped ? chip('跳过 ', c.caseSkipped) : ''}${c.caseXfailed ? chip('预期失败 ', c.caseXfailed) : ''}${c.caseTimeout ? chip('超时 ', c.caseTimeout) : ''}${c.caseBlocked ? chip('阻塞 ', c.caseBlocked) : ''}${c.caseNotRun ? chip('未执行 ', c.caseNotRun) : ''}${c.caseCancelled ? chip('已取消 ', c.caseCancelled) : ''}${c.caseInfrastructureError ? chip('环境异常 ', c.caseInfrastructureError) : ''}</div>
    <div class="report-detail-group"><span class="mdlab">执行环境</span>${contextChips || '<span class="sub">旧报告未记录设备上下文</span>'}</div>
    ${ctx.summary ? `<div class="report-preflight"><i class="ti ti-shield-check" aria-hidden="true"></i>${esc(ctx.summary)}</div>` : ''}
    <button class="iconbtn alBtn" data-id="${esc(r.id)}" style="width:auto;padding:0 10px;gap:4px;margin-left:auto;border-color:var(--color-border-info);color:var(--color-text-info);"><i class="ti ti-external-link" aria-hidden="true"></i> 打开 Allure</button>
  </div>`;

  const nodeRows = Array.isArray(r.nodes) ? r.nodes : Array.isArray(r.pytest_nodes) ? r.pytest_nodes : [];
  const cases = Array.isArray(r.cases) ? r.cases : Array.isArray(r.functional_cases) ? r.functional_cases : [];
  const dataRows = nodeRows.length ? nodeRows : cases;
  let rows = dataRows.map((item) => {
    const result = item.result || item.outcome || item.status || 'not_run';
    const nodeid = item.nodeid || item.pytest_nodeid || '';
    const caseId = item.case_id || item.id || '';
    const name = item.name || item.title || item.label || '';
    const error = item.error || item.message || item.reason || '';
    return `<tr>
      <td style="font-family:var(--font-mono);font-size:11px;">${esc(caseId || '—')}</td>
      <td class="report-nodeid" title="${esc(nodeid)}">${esc(nodeid || '旧报告未记录')}</td>
      <td>${esc(name || '—')}</td><td>${resultBadge(result)}</td>
    </tr>${error ? `<tr><td colspan="4" style="padding:0 7px 8px;"><div class="report-error">${esc(error)}</div></td></tr>` : ''}`;
  }).join('');
  if (!rows) rows = '<tr><td colspan="4" class="sub" style="text-align:center;padding:12px;">该报告暂无节点/功能用例明细</td></tr>';
  const shown = dataRows.length;
  const more = c.caseTotal > shown ? `<div class="sub" style="text-align:center;padding:8px;">当前接口返回 ${shown} 条明细；功能用例总数 ${c.caseTotal} 条</div>` : '';
  return `<div class="report-detail">${head}<table class="tbl"><thead><tr><th>功能用例编号</th><th>pytest nodeid</th><th>名称</th><th>结果</th></tr></thead><tbody>${rows}</tbody></table>${more}</div>`;
}

export function init() {
  const el = root();
  el.querySelector('#rVoiceReports')?.addEventListener('click', () => go('voice', { view: 'report' }));
  el.querySelector('#rQuery').addEventListener('click', () => {
    store.repFilter = {
      from: el.querySelector('#rFrom').value, to: el.querySelector('#rTo').value,
      app: el.querySelector('#rApp').value || '全部 App', brand: el.querySelector('#rBrand').value || '全部品牌',
      status: el.querySelector('#rStatus').value || '全部状态',
    };
    go('reports');
    toast('已查询');
  });
  el.querySelector('#rExport').addEventListener('click', () => {
    api.download(`/api/reports/export?${filterQuery()}`);
    toast('报告已导出 xlsx');
  });
  el.querySelectorAll('.rprow').forEach((row) => {
    row.addEventListener('click', (event) => {
      if (event.target.closest('button')) return;
      const detailRow = el.querySelector(`.rpdet[data-i="${row.dataset.i}"]`);
      detailRow.style.display = detailRow.style.display === 'none' ? 'table-row' : 'none';
    });
  });
  el.querySelectorAll('.alBtn').forEach((button) => {
    button.addEventListener('click', (event) => {
      event.stopPropagation();
      openAllure(button.dataset.id);
    });
  });
  el.querySelectorAll('.rpDeleteBtn').forEach((button) => {
    button.addEventListener('click', (event) => {
      event.stopPropagation();
      confirmDelete(button);
    });
  });
}

function confirmDelete(button) {
  const reportId = button.dataset.id;
  const task = button.dataset.task || '未命名任务';
  const device = button.dataset.device || '—';
  const time = button.dataset.time || '—';
  const html = mdHead('删除测试报告')
    + `<div style="font-size:12.5px;line-height:1.7;color:var(--color-text-secondary);margin-bottom:14px;">
        <div style="color:var(--color-text-primary);font-weight:500;margin-bottom:4px;">确认删除报告 #${esc(reportId)}？</div>
        <div>${esc(task)} · ${esc(device)}</div><div class="sub">${esc(time)}</div>
      </div>
      <div style="display:flex;gap:7px;align-items:flex-start;background:var(--color-background-danger);color:var(--color-text-danger);border-radius:var(--border-radius-md);padding:9px 10px;font-size:11.5px;line-height:1.55;margin-bottom:15px;">
        <i class="ti ti-alert-circle" style="font-size:15px;margin-top:1px;" aria-hidden="true"></i>
        <span>将永久删除报告记录、用例明细及 Allure 文件；工作台统计和导出数据会同步变化，此操作无法恢复。</span>
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px;"><button id="mdCancel" class="gbtn">取消</button><button id="deleteReportOk" class="danger-btn"><i class="ti ti-trash" style="vertical-align:-2px;" aria-hidden="true"></i> 确认删除</button></div>`;
  const modal = openModal(html, 430);
  const confirmButton = modal.querySelector('#deleteReportOk');
  confirmButton.addEventListener('click', () => deleteReport(reportId, modal, confirmButton));
}

async function deleteReport(reportId, modal, button) {
  if (button.disabled) return;
  const original = button.innerHTML;
  button.disabled = true;
  button.innerHTML = '<i class="ti ti-loader-2 exec-spin" aria-hidden="true"></i> 删除中…';
  try {
    const result = await api.del(`/api/reports/${encodeURIComponent(reportId)}`);
    modal.remove();
    await go('reports');
    toast(result.cleanup_pending?.length
      ? '报告已删除，部分 Allure 文件待清理'
      : `报告 #${reportId} 已删除`);
  } catch (err) {
    button.disabled = false;
    button.innerHTML = original;
    toast(`删除失败：${err.message}`);
  }
}

async function openAllure(reportId) {
  const win = window.open('', '_blank');
  if (win) win.document.write('<title>Allure</title><body style="font-family:sans-serif;color:#666;padding:40px;">正在生成 Allure 报告，请稍候…</body>');
  try {
    const res = await api.get(`/api/reports/${reportId}/allure`);
    if (win) win.location = res.url;
    else window.open(res.url, '_blank');
  } catch (err) {
    if (win) win.close();
    toast(err.message);
  }
}
