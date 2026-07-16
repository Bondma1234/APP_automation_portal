/* 设备管理：配置真实 ADB serial，并展示运行时探测与最近预检。 */
import { api } from '../api.js';
import { root, phead, btn, badge, openModal, mdHead, toast } from '../ui.js';
import { store } from '../store.js';
import { go } from '../router.js';

let currentDevices = [];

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
  try { return JSON.parse(value); } catch (_) { return { summary: String(value) }; }
}

function firstValue(...values) {
  for (const value of values) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (text && !['—', '-', 'null', 'undefined', 'unknown'].includes(text.toLowerCase())) return text;
  }
  return '';
}

function normalizePlatform(value) {
  const text = firstValue(value);
  if (!text) return '';
  if (/android\s+automotive|\baaos\b/i.test(text)) return text.replace(/android\s+automotive(?:\s+os)?/i, 'AAOS');
  return text;
}

function platformLabel(runtime, preflightRuntime, d) {
  // runtime 是设备实时探测；顶层旧字段其次，静态 devices.os 只在没有实时系统信息时兜底。
  const runtimeOs = normalizePlatform(firstValue(runtime.os, preflightRuntime.os));
  const platform = normalizePlatform(firstValue(
    runtime.platform, preflightRuntime.platform, d.platform, d.platform_name, runtimeOs,
  ));
  const rawVersion = firstValue(
    runtime.android_version, preflightRuntime.android_version,
    runtime.android_release, preflightRuntime.android_release,
    runtime.os_version, preflightRuntime.os_version,
    d.android_version, d.android_release, d.os_version,
  );
  const version = rawVersion.replace(/^(?:android|aaos)\s*/i, '');
  const rawApi = firstValue(
    runtime.api_level, preflightRuntime.api_level,
    runtime.android_api_level, preflightRuntime.android_api_level,
    runtime.sdk_int, preflightRuntime.sdk_int,
    d.api_level, d.android_api_level, d.sdk_int,
  );
  const api = rawApi.replace(/^api\s*/i, '');
  let system = platform;
  if (!version && runtimeOs && (!system || /\d/.test(runtimeOs))) system = runtimeOs;
  if (version && !new RegExp(`(?:^|\\s)${version.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?:$|\\s)`, 'i').test(system)) {
    system = `${system || 'Android'} ${version}`;
  }
  if (!system && !api) system = firstValue(d.os);
  if (api && !new RegExp(`\\bAPI\\s*${api.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'i').test(system)) {
    system = [system, `API ${api}`].filter(Boolean).join(' · ');
  }
  return system;
}

function modelLabel(runtime, preflightRuntime, preflightDevice, d) {
  const model = firstValue(
    runtime.model, preflightRuntime.model, preflightDevice.model,
    runtime.device_model, preflightRuntime.device_model, d.device_model, d.model,
  );
  const maker = firstValue(
    runtime.manufacturer, preflightRuntime.manufacturer, preflightDevice.manufacturer,
    runtime.device_brand, preflightRuntime.device_brand, d.manufacturer, d.device_brand,
  );
  if (!maker || new RegExp(maker.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i').test(model)) return model;
  return [maker, model].filter(Boolean).join(' ');
}

function normalize(d) {
  const runtime = parseObject(d.runtime || d.context);
  const preflight = parseObject(d.last_preflight || runtime.preflight || d.preflight);
  const preflightRuntime = parseObject(preflight.runtime);
  const preflightDevice = parseObject(preflight.device);
  const configured = d.configured !== undefined ? bool(d.configured) : Boolean(d.serial || d.device_serial);
  return {
    ...d,
    id: d.id ?? d.device_id,
    name: d.name || d.device_name || `设备 #${d.id ?? '-'}`,
    brand: d.brand || '未分组',
    assetUdid: d.udid || '',
    serial: runtime.serial || d.serial || d.device_serial || (configured ? d.udid : ''),
    configured,
    reachable: runtime.reachable !== undefined ? bool(runtime.reachable) : (d.reachable !== undefined ? bool(d.reachable) : bool(d.online)),
    state: d.runtime_state || runtime.state || 'idle',
    locale: runtime.locale || d.locale || '',
    expectedLocale: d.expected_locale || '',
    appVersion: runtime.app_version || d.app_version || '',
    model: modelLabel(runtime, preflightRuntime, preflightDevice, d),
    platformLabel: platformLabel(runtime, preflightRuntime, d),
    systemCheckedAt: firstValue(runtime.system_checked_at, preflightRuntime.system_checked_at, d.system_checked_at),
    resolutionLabel: firstValue(runtime.resolution, preflightRuntime.resolution, d.resolution),
    focus: runtime.focus || d.focus || '',
    license: runtime.license || d.license || '',
    account: runtime.account || d.account || '',
    preflight,
  };
}

function runtimeBadge(d) {
  if (!d.configured) return badge('b-mut', '未配置');
  if (!d.reachable) return badge('b-fail', '不可达');
  if (d.state === 'running') return badge('b-run', '执行中');
  if (d.state === 'queued') return badge('b-run', '已排队');
  return badge('b-ok', '空闲可用');
}

function preflightBadge(d) {
  const state = String(d.preflight.status || d.preflight.result || d.preflight.preflight_status || '').toLowerCase();
  if (!state) return badge('b-mut', '未预检');
  if (['passed', 'pass', 'ok', 'ready'].includes(state)) return badge('b-ok', '预检通过');
  if (['blocked', 'failed', 'fail', 'error'].includes(state)) return badge('b-fail', '预检阻塞');
  return badge('b-run', esc(d.preflight.status || '预检中'));
}

export async function render() {
  const raw = await api.get('/api/devices');
  currentDevices = (Array.isArray(raw) ? raw : raw.items || raw.rows || []).map(normalize);
  const cards = currentDevices.map((d, index) => {
    const environment = [d.locale && `locale ${d.locale}`, d.appVersion && `App ${d.appVersion}`, d.resolutionLabel]
      .filter(Boolean).map(esc).join(' · ');
    const preflightReason = d.preflight.reason || d.preflight.error || d.preflight.summary || '';
    return `<div class="card device-runtime-card">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:9px;">
        <div><div style="font-weight:500;font-size:13px;color:var(--color-text-primary);">${esc(d.name)}</div><div class="sub" style="margin-top:2px;">${esc(d.brand)} · device_id ${esc(d.id)}</div></div>
        <div style="display:flex;gap:5px;align-items:center;">${runtimeBadge(d)}<button class="iconbtn devProbe" data-index="${index}" title="探测连通性" aria-label="探测连通性"${d.configured ? '' : ' disabled'}><i class="ti ti-plug-connected" aria-hidden="true"></i></button><button class="iconbtn devEdit" data-index="${index}" title="编辑台架" aria-label="编辑台架"><i class="ti ti-pencil" aria-hidden="true"></i></button></div>
      </div>
      <table style="width:100%;font-size:12px;color:var(--color-text-secondary);">
        <tr><td style="padding:3px 0;">ADB serial</td><td class="device-value-mono">${esc(d.serial || '未配置')}</td></tr>
        ${d.assetUdid && d.assetUdid !== d.serial ? `<tr><td style="padding:3px 0;">原 udid</td><td class="device-value-mono">${esc(d.assetUdid)}</td></tr>` : ''}
        <tr><td style="padding:3px 0;">系统平台</td><td class="device-value">${esc(d.platformLabel || '尚未探测')}</td></tr>
        <tr><td style="padding:3px 0;">设备型号</td><td class="device-value">${esc(d.model || '尚未探测')}</td></tr>
        <tr><td style="padding:3px 0;">运行环境</td><td class="device-value">${environment || '尚未探测'}</td></tr>
        ${d.systemCheckedAt ? `<tr><td style="padding:3px 0;">系统探测</td><td class="device-value-mono">${esc(d.systemCheckedAt)}</td></tr>` : ''}
        <tr><td style="padding:3px 0;">预期 locale</td><td class="device-value">${esc(d.expectedLocale || '未限制')}</td></tr>
        <tr><td style="padding:3px 0;">当前焦点</td><td class="device-value-mono">${esc(d.focus || '—')}</td></tr>
        <tr><td style="padding:3px 0;">许可证 / 账号</td><td class="device-value">${esc([d.license, d.account].filter(Boolean).join(' / ') || '未探测')}</td></tr>
        <tr><td style="padding:3px 0;">最近预检</td><td class="device-value">${preflightBadge(d)}</td></tr>
      </table>
      ${preflightReason ? `<div class="device-preflight-reason">${esc(preflightReason)}</div>` : ''}
    </div>`;
  }).join('');
  const actions = `<span style="display:inline-flex;gap:7px;">${btn('接入台架', 'ti-device-mobile-plus', 1, 'devAdd')}${btn('刷新状态', 'ti-refresh', 0, 'devRefresh')}</span>`;
  return phead('设备管理', '配置真实 ADB serial；执行中心只允许选择已配置且当前可达的设备', actions)
    + (cards ? `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(285px,1fr));gap:10px;">${cards}</div>`
      : '<div class="sub" style="text-align:center;padding:35px;">暂无台架，点击“接入台架”添加真实设备。</div>');
}

export function init() {
  const el = root();
  el.querySelector('#devRefresh').addEventListener('click', () => go('devices'));
  el.querySelector('#devAdd').addEventListener('click', () => editDevice(null));
  el.querySelectorAll('.devEdit').forEach((button) => {
    button.addEventListener('click', () => editDevice(currentDevices[Number(button.dataset.index)]));
  });
  el.querySelectorAll('.devProbe').forEach((button) => {
    button.addEventListener('click', async () => {
      const device = currentDevices[Number(button.dataset.index)];
      button.disabled = true;
      button.innerHTML = '<i class="ti ti-loader" aria-hidden="true"></i>';
      try {
        const result = await api.post(`/api/devices/${device.id}/probe`, {});
        toast(result.online ? `设备 ${result.serial || device.serial} 可达` : `设备 ${result.serial || device.serial} 当前不可达`);
        go('devices');
      } catch (err) {
        toast(err.message);
        button.disabled = false;
        button.innerHTML = '<i class="ti ti-plug-connected" aria-hidden="true"></i>';
      }
    });
  });
}

function brandOptions(current) {
  const brands = [...new Set([...(store.meta.device_brands || []), ...(store.meta.brands || []), current].filter(Boolean))];
  return brands.map((brand) => `<option value="${esc(brand)}"${brand === current ? ' selected' : ''}>${esc(brand)}</option>`).join('');
}

function editDevice(device) {
  const editing = Boolean(device);
  const modal = openModal(`${mdHead(editing ? '编辑台架' : '接入台架')}
    <div class="mdlab" style="margin-bottom:5px;">台架名称</div>
    <input id="devName" value="${esc(device?.name || '')}" placeholder="如：OneInfo 台架 #1" style="width:100%;height:34px;padding:0 9px;border-radius:var(--border-radius-md);margin-bottom:11px;">
    <div class="mdlab" style="margin-bottom:5px;">品牌</div>
    <select id="devBrand" style="width:100%;height:34px;padding:0 9px;border-radius:var(--border-radius-md);margin-bottom:11px;">
      ${brandOptions(device?.brand || '')}${brandOptions(device?.brand || '') ? '' : '<option value="">请选择品牌</option>'}
    </select>
    <div class="mdlab" style="margin-bottom:5px;">ADB serial</div>
    <input id="devSerial" value="${esc(device?.serial || '')}" placeholder="例如 192.0.2.89:5555 或 USB serial" style="width:100%;height:34px;padding:0 9px;border-radius:var(--border-radius-md);">
    <div class="sub" style="margin:5px 0 11px;">保存后平台会按 device_id 解析此 serial，不再使用品牌硬编码地址。</div>
    <div class="mdlab" style="margin-bottom:5px;">预期 locale（可选）</div>
    <input id="devLocale" value="${esc(device?.expectedLocale || 'zh-CN')}" placeholder="例如 zh-CN；不填则只展示、不阻塞" style="width:100%;height:34px;padding:0 9px;border-radius:var(--border-radius-md);">
    <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:15px;"><button id="mdCancel" class="gbtn">取消</button><button id="devSave" class="pbtn">保存并探测</button></div>`, 440);
  modal.querySelector('#devSave').addEventListener('click', async () => {
    const name = modal.querySelector('#devName').value.trim();
    const brand = modal.querySelector('#devBrand').value.trim();
    const udid = modal.querySelector('#devSerial').value.trim();
    const expectedLocale = modal.querySelector('#devLocale').value.trim();
    if (!name || !brand || !udid) { toast('请填写台架名称、品牌和 ADB serial'); return; }
    const save = modal.querySelector('#devSave');
    save.disabled = true;
    try {
      const body = { name, brand, udid, expected_locale: expectedLocale };
      const response = editing ? await api.put(`/api/devices/${device.id}`, body) : await api.post('/api/devices', body);
      const deviceId = editing ? device.id : response.id;
      let reachable = null;
      if (deviceId !== undefined) {
        try { reachable = (await api.post(`/api/devices/${deviceId}/probe`, {})).online; } catch (_) { /* 配置已保存，允许稍后手动探测 */ }
      }
      modal.remove();
      toast(`${editing ? '台架配置已更新' : '台架已接入'}${reachable === true ? '，设备可达' : reachable === false ? '，当前不可达' : '，等待探测'}`);
      go('devices');
    } catch (err) {
      toast(err.message);
      save.disabled = false;
    }
  });
}
