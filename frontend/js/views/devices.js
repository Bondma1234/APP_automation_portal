/* 设备管理：配置真实 ADB serial，并展示运行时探测与最近预检。 */
import { api } from '../api.js';
import { root, phead, btn, badge, openModal, mdHead, toast } from '../ui.js';
import { store } from '../store.js';
import { go } from '../router.js';

let currentDevices = [];

async function refreshDeviceMeta() {
  try {
    Object.assign(store.meta, await api.get('/api/meta'));
  } catch (_) { /* 设备操作已成功时，不让元数据刷新失败覆盖主结果。 */ }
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
  currentDevices = (Array.isArray(raw) ? raw : raw.items || raw.rows || [])
    .map(normalize)
    .filter((device) => device.configured);
  const cards = currentDevices.map((d, index) => {
    const environment = [d.locale && `locale ${d.locale}`, d.appVersion && `App ${d.appVersion}`, d.resolutionLabel]
      .filter(Boolean).map(esc).join(' · ');
    const preflightReason = d.preflight.reason || d.preflight.error || d.preflight.summary || '';
    return `<div class="card device-runtime-card">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:9px;">
        <div><div style="font-weight:500;font-size:13px;color:var(--color-text-primary);">${esc(d.name)}</div><div class="sub" style="margin-top:2px;">${esc(d.brand)} · device_id ${esc(d.id)}</div></div>
        <div style="display:flex;gap:5px;align-items:center;">${runtimeBadge(d)}<button class="iconbtn devProbe" data-index="${index}" title="探测连通性" aria-label="探测连通性"${d.configured ? '' : ' disabled'}><i class="ti ti-plug-connected" aria-hidden="true"></i></button><button class="iconbtn devEdit" data-index="${index}" title="编辑台架" aria-label="编辑台架"><i class="ti ti-pencil" aria-hidden="true"></i></button><button class="iconbtn device-delete-btn devDelete" data-index="${index}" title="删除台架" aria-label="删除台架"><i class="ti ti-trash" aria-hidden="true"></i></button></div>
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
  return phead('设备管理', '仅展示已登记真实设备；保存后自动探活，执行前再完成完整预检', actions)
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
  el.querySelectorAll('.devDelete').forEach((button) => {
    button.addEventListener('click', () => confirmDeleteDevice(currentDevices[Number(button.dataset.index)]));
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

function confirmDeleteDevice(device) {
  const modal = openModal(`${mdHead('删除台架')}
    <div class="device-delete-copy">确定删除台架“${esc(device.name)}”吗？删除后无法恢复。</div>
    <div class="device-form-actions"><button id="mdCancel" class="gbtn">取消</button><button id="devDeleteConfirm" class="danger-btn"><i class="ti ti-trash" aria-hidden="true"></i> 删除</button></div>`, 400);
  modal.querySelector('#devDeleteConfirm').addEventListener('click', async () => {
    const confirmButton = modal.querySelector('#devDeleteConfirm');
    confirmButton.disabled = true;
    try {
      await api.del(`/api/devices/${device.id}`);
      await refreshDeviceMeta();
      modal.remove();
      toast(`台架“${device.name}”已删除`);
      go('devices');
    } catch (err) {
      toast(err.message);
      confirmButton.disabled = false;
    }
  });
}

function brandOptions(current) {
  const brands = [...new Set([...(store.meta.device_brands || []), ...(store.meta.brands || []), current].filter(Boolean))];
  return brands.map((brand) => `<option value="${esc(brand)}"${brand === current ? ' selected' : ''}>${esc(brand)}</option>`).join('');
}

function normalizeSerialInput(value) {
  const serial = String(value || '').trim();
  return /^\d{1,3}(?:\.\d{1,3}){3}$/.test(serial) ? `${serial}:5555` : serial;
}

function editDevice(device) {
  const editing = Boolean(device);
  const modal = openModal(`${mdHead(editing ? '编辑台架' : '接入台架')}
    <div class="device-form">
      <label class="device-form-field device-form-field-wide">
        <span class="mdlab">台架名称</span>
        <input id="devName" value="${esc(device?.name || '')}" placeholder="如 奥迪 MMI 台架 #3">
      </label>
      <div class="device-form-grid">
        <label class="device-form-field">
          <span class="mdlab">品牌</span>
          <select id="devBrand">
            ${brandOptions(device?.brand || '') || '<option value="">请选择品牌</option>'}
          </select>
        </label>
        <label class="device-form-field">
          <span class="mdlab">台架地址 <span class="device-form-label-note">（可直接填写 IP）</span></span>
          <input id="devSerial" value="${esc(device?.serial || '')}" placeholder="如 198.51.100.110 或 198.51.100.110:5555">
        </label>
      </div>
      <div class="device-form-grid">
        <label class="device-form-field">
          <span class="mdlab">分辨率</span>
          <input id="devResolution" value="${esc(device?.resolution || '')}" placeholder="1920×816">
        </label>
        <label class="device-form-field">
          <span class="mdlab">系统</span>
          <input id="devSystem" value="${esc(device?.os || '')}" placeholder="Android 14 (AAOS)">
        </label>
      </div>
      <div class="device-form-hint">仅填写 IP 时自动补全默认端口 :5555；也支持 USB serial。保存后会立即探活一次。</div>
      <div id="devFormStatus" class="device-form-status" role="status" aria-live="polite"></div>
    </div>
    <div class="device-form-actions"><button id="mdCancel" class="gbtn">取消</button><button id="devSave" class="pbtn"><i class="ti ${editing ? 'ti-device-floppy' : 'ti-plus'}" aria-hidden="true"></i> ${editing ? '保存' : '接入'}</button></div>`, 632);
  modal.querySelector('#devSave').addEventListener('click', async () => {
    const name = modal.querySelector('#devName').value.trim();
    const brand = modal.querySelector('#devBrand').value.trim();
    const serialInput = modal.querySelector('#devSerial');
    const udid = normalizeSerialInput(serialInput.value);
    const resolution = modal.querySelector('#devResolution').value.trim();
    const os = modal.querySelector('#devSystem').value.trim();
    if (!name || !brand || !udid) { toast('请填写台架名称、品牌和 ADB serial'); return; }
    const save = modal.querySelector('#devSave');
    const status = modal.querySelector('#devFormStatus');
    const originalSave = save.innerHTML;
    serialInput.value = udid;
    save.disabled = true;
    save.innerHTML = '<i class="ti ti-loader" aria-hidden="true"></i> 正在保存';
    status.className = 'device-form-status is-active';
    status.textContent = '正在保存台架配置…';
    try {
      const body = {
        name, brand, udid, resolution, os,
        expected_locale: device?.expectedLocale || null,
      };
      const response = editing ? await api.put(`/api/devices/${device.id}`, body) : await api.post('/api/devices', body);
      const deviceId = editing ? device.id : response.id;
      let reachable = null;
      let probeDetail = '';
      if (deviceId !== undefined) {
        status.textContent = '配置已保存，正在连接并探测设备…';
        save.innerHTML = '<i class="ti ti-loader" aria-hidden="true"></i> 正在探活';
        try {
          const probe = await api.post(`/api/devices/${deviceId}/probe`, {});
          reachable = probe.online;
          probeDetail = probe.state || '';
        } catch (err) {
          probeDetail = err.message;
        }
      }
      await refreshDeviceMeta();
      modal.remove();
      toast(`${editing ? '台架配置已更新' : '台架已接入'}${reachable === true ? '，设备可达' : reachable === false ? `，当前不可达：${probeDetail || 'ADB 无响应'}` : `，探测未完成${probeDetail ? `：${probeDetail}` : ''}`}`);
      go('devices');
    } catch (err) {
      toast(err.message);
      save.disabled = false;
      save.innerHTML = originalSave;
      status.className = 'device-form-status is-error';
      status.textContent = err.message;
    }
  });
}
