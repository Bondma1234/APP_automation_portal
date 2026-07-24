/* 入口：启动顺序 = 主题 → 侧边栏 → 时钟 → 元数据 → 路由页 → 恢复登录态。
   未登录时在已渲染的框架上显示登录层，已登录时刷新后直接恢复当前页面。 */
import { api } from './api.js';
import { store } from './store.js';
import { root } from './ui.js';
import { initThemeBar } from './theme.js';
import { buildSidebar, go, getCurrentKey, restoreRoute, startRouting } from './router.js';
import { logout, restoreLogin, showLogin } from './views/login.js';

// 冷缓存下先主动加载图标字体；只有字体可用后才显示 PUA 图标字形。
// 加载失败时保留按钮布局和文字，避免把私有区字符回退成“X”缺字框。
function prepareIconFont() {
  if (!document.fonts?.load) {
    document.documentElement.classList.add('icon-font-ready');
    return;
  }
  document.fonts.load('16px "jdo-tabler-icons"')
    .then(() => document.documentElement.classList.add('icon-font-ready'))
    .catch(() => {});
}

prepareIconFont();

// ---- 顶部栏实时时钟（与原型格式一致：YYYY-MM-DDTHH:mm:ss） ----
function pad(n) { return n < 10 ? '0' + n : '' + n; }
function tickClock() {
  const d = new Date();
  const s = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const el = root().querySelector('#svcTime');
  if (el) el.textContent = s;
}

// ---- 服务状态心跳：定期探测 /api/health，异常时把「服务正常」变红 ----
async function checkHealth() {
  const dot = root().querySelector('#svcDot');
  const text = root().querySelector('#svcText');
  try {
    await api.get('/api/health');
    dot.style.background = 'var(--color-text-success)';
    text.textContent = '服务正常';
  } catch (e) {
    dot.style.background = 'var(--color-text-danger)';
    text.textContent = '服务异常';
  }
}

async function boot() {
  initThemeBar(() => {
    const key = getCurrentKey();
    // CSS 变量会让普通视图原地换肤，不得重建执行中心，否则会中断轮询并清空当前矩阵。
    // 只有使用 Canvas/脚本计算颜色的覆盖率看板需要重新渲染。
    if (key === 'cov') go(key);
  });
  buildSidebar();
  startRouting();
  root().querySelector('#logoutBtn').addEventListener('click', logout);

  setInterval(tickClock, 1000); tickClock();
  setInterval(checkHealth, 30000); checkHealth();

  try {
    const meta = await api.get('/api/meta');      // App / 品牌 下拉数据源
    Object.assign(store.meta, meta);
  } catch (e) { /* 后端未启动时视图层会给出提示 */ }

  await restoreRoute();
  if (!restoreLogin()) showLogin();               // 仅未登录时显示登录层；刷新后恢复会话
}

boot();
