/* 路由层：侧边栏导航 + 面包屑 + 视图切换。
   每个视图模块导出 { render: async ()=>html, init: ()=>void }：
   render 负责取数并返回 HTML（对应原型的 S[key]），init 负责绑定事件（对应原型的 initX）。 */
import { root, toast } from './ui.js';
import * as dashboard from './views/dashboard.js';
import * as cases from './views/cases.js';
import * as scripts from './views/scripts.js';
import * as tasks from './views/tasks.js';
import * as exec from './views/exec.js';
import * as reports from './views/reports.js';
import * as coverage from './views/coverage.js';
import * as devices from './views/devices.js';
import * as apps from './views/apps.js';
import * as sched from './views/sched.js';
import * as settings from './views/settings.js';
import * as voice from './views/voice.js';

// 侧边栏 5 分组 11 模块（与原型一致，顺序即展示顺序）
export const groups = [
  ['概览', [['dash', '工作台', 'ti-layout-dashboard']]],
  ['测试管理', [['cases', '测试用例', 'ti-list-check'], ['scripts', '脚本管理', 'ti-file-code'], ['tasks', '测试任务', 'ti-clipboard-list'], ['voice', '语音测试', 'ti-microphone']]],
  ['执行与结果', [['exec', '执行中心', 'ti-player-play'], ['reports', '测试报告', 'ti-report'], ['cov', '覆盖率看板', 'ti-chart-bar']]],
  ['资源', [['devices', '设备管理', 'ti-devices'], ['apps', '应用管理', 'ti-apps']]],
  ['系统', [['sched', '定时调度', 'ti-clock'], ['settings', '系统设置', 'ti-settings']]],
];

const VIEWS = {
  dash: dashboard, cases, scripts, tasks, exec, reports,
  cov: coverage, devices, apps, sched, settings, voice,
};

const DEFAULT_KEY = 'dash';

// key -> [分组名, 模块名]（面包屑）
const CRUMB = {};
groups.forEach(([g, items]) => items.forEach(([k, name]) => { CRUMB[k] = [g, name]; }));

let currentKey = DEFAULT_KEY;
let currentParams = new URLSearchParams();
let navigationId = 0;
let routingStarted = false;
let locationSyncQueued = false;
export const getCurrentKey = () => currentKey;
export const getRouteParam = (name) => currentParams.get(name);
export const getNavigationId = () => navigationId;
export const isNavigationCurrent = (id) => id === navigationId;

function normalizedParams(params = {}) {
  const result = new URLSearchParams();
  const source = params instanceof URLSearchParams ? params.entries() : Object.entries(params);
  for (const [key, value] of source) {
    if (value === undefined || value === null || value === '') continue;
    result.set(key, String(value));
  }
  result.sort();
  return result;
}

function routeHash(key, params = new URLSearchParams()) {
  const query = params.toString();
  return `#/${key}${query ? `?${query}` : ''}`;
}

function readLocationRoute() {
  const raw = window.location.hash.replace(/^#\/?/, '');
  const [path = '', query = ''] = raw.split('?', 2);
  const valid = Object.prototype.hasOwnProperty.call(VIEWS, path);
  return {
    key: valid ? path : DEFAULT_KEY,
    params: valid ? normalizedParams(new URLSearchParams(query)) : new URLSearchParams(),
    valid,
  };
}

function writeLocation(key, params, mode) {
  const hash = routeHash(key, params);
  if (window.location.hash === hash) return;
  const url = `${window.location.pathname}${window.location.search}${hash}`;
  window.history[mode === 'replace' ? 'replaceState' : 'pushState'](null, '', url);
}

/** 仅替换当前路由参数，不重新渲染页面；用于保存下拉选择等轻量上下文。 */
export function replaceRouteParams(values = {}) {
  const next = normalizedParams(currentParams);
  Object.entries(values).forEach(([key, value]) => {
    if (value === undefined || value === null || value === '') next.delete(key);
    else next.set(key, String(value));
  });
  next.sort();
  currentParams = next;
  writeLocation(currentKey, currentParams, 'replace');
}

/** 切换到模块 k：高亮侧栏 → 更新面包屑 → 渲染视图 → 绑定事件 */
export async function go(k, params = {}, options = {}) {
  const key = Object.prototype.hasOwnProperty.call(VIEWS, k) ? k : DEFAULT_KEY;
  const nextParams = normalizedParams(params);
  const requestId = ++navigationId;
  currentKey = key;
  currentParams = nextParams;
  if (options.history !== 'none') writeLocation(key, nextParams, options.history || 'push');
  const el = root();
  el.querySelectorAll('.sbtn').forEach((b) => b.classList.toggle('active', b.dataset.k === key));
  const cb = el.querySelector('#crumb');
  if (cb && CRUMB[key]) {
    cb.innerHTML = `<span style="color:var(--color-text-secondary);">${CRUMB[key][0]}</span> <span style="color:var(--color-text-tertiary);">/</span> <span style="color:var(--color-text-primary);">${CRUMB[key][1]}</span>`;
  }
  const view = VIEWS[key];
  try {
    const html = await view.render();
    if (requestId !== navigationId) return; // 渲染期间发生了新导航，丢弃旧页面响应
    el.querySelector('#content').innerHTML = html;
    view.init();
  } catch (err) {
    if (requestId !== navigationId) return;
    // 后端不可达时给出可操作的提示，而不是白屏
    el.querySelector('#content').innerHTML = `<div class="sub" style="padding:30px;text-align:center;">加载失败：${err.message}<br>请确认后端服务已启动（backend · 端口 8770）</div>`;
  }
}

/** 首屏按地址恢复；空地址或非法地址统一规范到工作台。 */
export async function restoreRoute() {
  const route = readLocationRoute();
  if (!route.valid || !window.location.hash) writeLocation(route.key, route.params, 'replace');
  return go(route.key, route.params, { history: 'none' });
}

/** 浏览器后退/前进或手工修改 hash 时，重新渲染地址对应页面。 */
export function startRouting() {
  if (routingStarted) return;
  routingStarted = true;
  const sync = () => {
    if (locationSyncQueued) return;
    locationSyncQueued = true;
    queueMicrotask(() => {
      locationSyncQueued = false;
      const route = readLocationRoute();
      const expected = routeHash(route.key, route.params);
      if (!route.valid) writeLocation(route.key, route.params, 'replace');
      if (expected === routeHash(currentKey, currentParams)) return;
      go(route.key, route.params, { history: 'none' });
    });
  };
  window.addEventListener('popstate', sync);
  window.addEventListener('hashchange', sync);
}

/** 构建侧边栏导航（启动时调用一次） */
export function buildSidebar() {
  const side = root().querySelector('#side');
  groups.forEach(([label, items]) => {
    const g = document.createElement('div');
    g.className = 'glab';
    g.textContent = label;
    side.appendChild(g);
    items.forEach(([k, name, icon]) => {
      const b = document.createElement('button');
      b.className = 'sbtn';
      b.dataset.k = k;
      b.innerHTML = `<i class="ti ${icon}" style="font-size:16px;" aria-hidden="true"></i>${name}`;
      b.addEventListener('click', () => go(k));
      side.appendChild(b);
    });
  });
}
