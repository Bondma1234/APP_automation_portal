/* 语音测试：由平台同一 FastAPI 进程托管的完整子模块。 */
import { phead } from '../ui.js';
import { getRouteParam } from '../router.js';

const ALLOWED_SECTIONS = new Set(['overview', 'corpus', 'domain', 'vehicle', 'report']);

export async function render() {
  const requested = getRouteParam('view') || 'overview';
  const section = ALLOWED_SECTIONS.has(requested) ? requested : 'overview';
  return phead('语音测试', '正式语料、落域校验、实车语音和历史报告统一在当前平台运行')
    + `<section class="voice-module-shell">
        <iframe
          id="voiceModuleFrame"
          class="voice-module-frame"
          src="/voice-test/index.html?embedded=1&view=${encodeURIComponent(section)}"
          title="语音测试平台"
        ></iframe>
      </section>`;
}

export function init() {
  // 子模块与主平台同源，接口统一注册在 /api/voice-test 下。
}
