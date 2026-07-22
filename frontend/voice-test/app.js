const source = window.VOICE_TEST_DATA || { acceptanceItems: [], utterances: [], summary: {} };
const domainData = window.DOMAIN_TEST_DATA || { summary: {}, items: [], files: [] };
const generatedAudioAssets = window.GENERATED_AUDIO_ASSETS?.assets || [];

const fields = {
  id: "语料编号",
  group: "语料分组",
  category: "一级类别",
  scene: "二级场景",
  itemRef: "对应验收项",
  env: "环境等级",
  position: "发音位置",
  text: "语料文本",
  intent: "预期意图",
  slots: "关键槽位/参数",
  difficulty: "难度标签",
  blind: "是否盲样",
  note: "备注",
};

const itemFields = { id: "编号", category: "一级类别", priority: "优先级", title: "验收项" };
const STORAGE_KEY = "voice-test-platform-state-v2";
const PAGE_SIZE = 18;

const el = (id) => document.getElementById(id);
const byId = new Map(source.utterances.map((row) => [row[fields.id], row]));
const audioById = generatedAudioAssets.reduce((acc, asset) => {
  if (!acc.has(asset.id)) acc.set(asset.id, []);
  acc.get(asset.id).push(asset);
  return acc;
}, new Map());

const domainZh = {
  APP_CONTROL: "应用控制",
  NAVIGATION: "导航",
  REDNOTE: "小红书",
  WEB_SEARCH: "充电",
  MEDIA_CONTROL: "媒体控制",
  SYSTEM_CONTROL: "系统控制",
  FLD: "FLD 领域",
  PAYMENT: "支付",
  NEWS: "新闻",
  WEATHER: "天气",
  ENCYCLOPEDIA: "百科",
  VEHICLE_CONTROL: "车辆控制",
  AI_WIDGET: "AI 小组件",
  THEME_MALL: "主题商城",
  BOOK_TICKETS: "票务预订",
  VIBE_CAPTURE: "氛围捕捉",
};

const state = {
  activeView: "overview",
  page: 1,
  selectedIds: new Set(),
  selectedAudioUtteranceIds: new Set(),
  selectedRealAudioIds: new Set(),
  selectedDomainIds: new Set(),
  corpusFilters: {
    q: "",
    categories: new Set(),
    groups: new Set(),
    envs: new Set(),
    positions: new Set(),
    priorities: new Set(),
    difficulties: new Set(),
    blinds: new Set(),
  },
  audioPage: 1,
  realAudioPage: 1,
  realAudioPageSize: 20,
  realAudioFilters: {
    categories: new Set(),
    groups: new Set(),
    envs: new Set(),
    positions: new Set(),
    priorities: new Set(),
    difficulties: new Set(),
    blinds: new Set(),
  },
  domainPage: 1,
  domainPageSize: 20,
  selectedDomainModules: new Set(),
  domainResults: [],
  results: [],
  reportHistory: [],
  selectedReportData: null,
  adbDevices: [],
  devices: loadState().devices || [],
  realVoiceRunning: false,
  reportFilters: { result: "", q: "", category: "", mode: "", priority: "" },
};

function loadState() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

function saveState() {
  localStorage.setItem(
    STORAGE_KEY,
    JSON.stringify({
      devices: state.devices,
      results: state.results.slice(-300),
    })
  );
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function unique(rows, field) {
  return [...new Set(rows.map((row) => row[field]).filter(Boolean))].sort((a, b) =>
    String(a).localeCompare(String(b), "zh-CN")
  );
}

function setOptions(id, values, allLabel = "全部") {
  const select = el(id);
  if (!select) return;
  select.innerHTML = `<option value="">${allLabel}</option>${values
    .map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(formatOption(value))}</option>`)
    .join("")}`;
}

function formatOption(value) {
  return domainZh[value] ? `${value} / ${domainZh[value]}` : value;
}

function inferPriority(row) {
  const text = [row[fields.difficulty], row[fields.note], row[fields.group], row[fields.env]].join(" ");
  if (/P0|唤醒|安全|支付|导航|车辆控制|空调/.test(text)) return "P0";
  if (/高频|常用|P1/.test(text)) return "P1";
  return "P2";
}

function passRate(pass, total) {
  return total ? `${Math.round((pass / total) * 100)}%` : "--";
}

function isWakeUtterance(row) {
  return [row?.[fields.category], row?.[fields.intent], row?.[fields.slots], row?.[fields.text]]
    .join(" ")
    .includes("唤醒");
}

function getPreferredAudioAsset(row) {
  const versions = audioById.get(row?.[fields.id]) || [];
  return (
    versions.find((asset) => asset.file?.endsWith("_clean.wav")) ||
    versions.find((asset) => asset.file?.toLowerCase().endsWith(".wav")) ||
    versions[0] ||
    null
  );
}

function getPreferredWavAudioAsset(row) {
  const versions = audioById.get(row?.[fields.id]) || [];
  return (
    versions.find((asset) => asset.file?.endsWith("_clean.wav")) ||
    versions.find((asset) => asset.file?.toLowerCase().endsWith(".wav")) ||
    null
  );
}

let activeCorpusAudio = null;

function getPreferredCorpusAudioAsset(row) {
  const versions = (audioById.get(row?.[fields.id]) || []).filter(
    (asset) =>
      (!asset.text || asset.text === row?.[fields.text]) &&
      (!asset.category || asset.category === row?.[fields.category])
  );
  const describe = (asset) => `${asset.assetId || ""} ${asset.voice || ""} ${asset.kind || ""} ${asset.file || ""}`;
  const female = versions.find((asset) => /neural-female-xiaoxiao|zh-CN-XiaoxiaoNeural|xiaoxiao/i.test(describe(asset)));
  const male = versions.find((asset) => /neural-male-yunxi|zh-CN-YunxiNeural|yunxi/i.test(describe(asset)));
  const numericId = Number(String(row?.[fields.id] || "").match(/\d+/)?.[0] || 0);
  const preferredNeural = numericId % 2 === 0 ? male || female : female || male;
  return (
    preferredNeural ||
    versions.find((asset) => /真人|human|record/i.test(describe(asset))) ||
    versions.find((asset) => /Microsoft-Huihui-Desktop|Microsoft Huihui Desktop/i.test(`${asset.assetId || ""} ${asset.voice || ""} ${asset.file || ""}`)) ||
    versions.find((asset) => /huihui-desktop-v2/i.test(`${asset.assetId || ""} ${asset.file || ""}`)) ||
    versions.find((asset) => asset.file?.toLowerCase().endsWith(".wav")) ||
    versions.find((asset) => asset.file?.toLowerCase().endsWith(".mp3")) ||
    versions[0] ||
    null
  );
}

function getPlayableAudioAsset(row) {
  const versions = (audioById.get(row?.[fields.id]) || []).filter(
    (asset) => (!asset.text || asset.text === row?.[fields.text]) && (!asset.category || asset.category === row?.[fields.category])
  );
  return (
    getPreferredCorpusAudioAsset(row) ||
    versions.find((asset) => asset.file?.toLowerCase().endsWith(".wav")) ||
    versions.find((asset) => /zh-CN-XiaoxiaoNeural|xiaoxiao/i.test(`${asset.voice || ""} ${asset.file || ""}`)) ||
    versions.find((asset) => /neural/i.test(`${asset.voice || ""} ${asset.kind || ""} ${asset.file || ""}`)) ||
    versions.find((asset) => asset.file?.toLowerCase().endsWith(".mp3")) ||
    versions[0] ||
    null
  );
}

function registerGeneratedAudioAsset(asset) {
  if (!asset?.id || !asset?.file) return;
  if (!generatedAudioAssets.some((item) => item.assetId === asset.assetId || item.file === asset.file)) {
    generatedAudioAssets.push(asset);
  }
  const versions = audioById.get(asset.id) || [];
  if (!versions.some((item) => item.assetId === asset.assetId || item.file === asset.file)) {
    versions.push(asset);
  }
  audioById.set(asset.id, versions);
}

function speakCorpusWithBrowser(row) {
  if (!window.speechSynthesis) return alert("当前浏览器不支持语音朗读。");
  const utterance = new SpeechSynthesisUtterance(row[fields.text]);
  utterance.lang = "zh-CN";
  utterance.rate = 0.95;
  window.speechSynthesis.speak(utterance);
}

async function generateUnifiedCorpusAudio(row) {
  const response = await fetch("/api/voice-test/generate-corpus-audio", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      id: row[fields.id],
      text: row[fields.text],
      group: row[fields.group],
      category: row[fields.category],
      scene: row[fields.scene],
      itemRef: row[fields.itemRef],
      env: row[fields.env],
      position: row[fields.position],
      intent: row[fields.intent],
      slots: row[fields.slots],
      difficulty: row[fields.difficulty],
      blind: row[fields.blind],
    }),
  });
  const data = await response.json();
  if (!response.ok || !data.ok || !data.asset) throw new Error(data.error || "生成音频失败");
  registerGeneratedAudioAsset(data.asset);
  return data.asset;
}

async function playCorpusAudio(row) {
  if (!row) return;
  if (activeCorpusAudio) {
    activeCorpusAudio.pause();
    activeCorpusAudio = null;
  }
  if (window.speechSynthesis) window.speechSynthesis.cancel();

  let asset = getPreferredCorpusAudioAsset(row);
  if (!asset?.file) {
    try {
      asset = await generateUnifiedCorpusAudio(row);
      renderCorpus();
    } catch (error) {
      console.warn(error);
      speakCorpusWithBrowser(row);
      return;
    }
  }

  if (asset?.file) {
    activeCorpusAudio = new Audio(asset.file);
    activeCorpusAudio.play().catch(() => {
      activeCorpusAudio = null;
      speakCorpusWithBrowser(row);
    });
    return;
  }

  speakCorpusWithBrowser(row);
}

function switchView(view) {
  state.activeView = view;
  document.querySelectorAll(".view").forEach((section) => section.classList.toggle("active", section.id === view));
  document.querySelectorAll(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.view === view));
  const titles = { overview: "总览", corpus: "语料库", audio: "音频模拟", domain: "落域测试", vehicle: "车机连接", report: "报告" };
  el("view-title").textContent = titles[view] || "总览";
  renderCurrentView();
}

function renderCurrentView() {
  if (state.activeView === "overview") renderOverview();
  if (state.activeView === "corpus") renderCorpus();
  if (state.activeView === "audio") renderAudio();
  if (state.activeView === "domain") renderDomain();
  if (state.activeView === "vehicle") renderVehicle();
  if (state.activeView === "report") renderReport();
}

function renderOverview() {
  el("metric-items").textContent = source.acceptanceItems.length || Object.keys(source.summary?.categoryCounts || {}).length;
  el("metric-utterances").textContent = source.utterances.length;
  const pCounts = countValues(source.utterances.map(inferPriority));
  el("metric-priority").textContent = `P0 ${pCounts.P0 || 0} / P1 ${pCounts.P1 || 0} / P2 ${pCounts.P2 || 0}`;
  const blind = countValues(source.utterances.map((row) => row[fields.blind] || "否"));
  el("metric-blind").textContent = `盲样 ${blind["是"] || 0}`;
  el("metric-plan").textContent = state.selectedIds.size + state.selectedRealAudioIds.size + state.selectedDomainIds.size;
  el("metric-modes").textContent = "正式语料 / 落域 / 车机";
  const total = state.results.length + state.domainResults.length;
  const pass = [...state.results, ...state.domainResults].filter((row) => row.pass).length;
  el("metric-pass").textContent = passRate(pass, total);
  el("metric-p0").textContent = `失败数 ${total - pass}`;
  renderCategoryBars();
}

function countValues(values) {
  return values.reduce((acc, value) => {
    acc[value || "未分类"] = (acc[value || "未分类"] || 0) + 1;
    return acc;
  }, {});
}

function renderCategoryBars() {
  const counts = countValues(source.utterances.map((row) => row[fields.category]));
  const max = Math.max(1, ...Object.values(counts));
  el("category-bars").innerHTML = Object.entries(counts)
    .sort((a, b) => b[1] - a[1])
    .map(
      ([key, value]) => `<div class="bar-row">
        <span class="bar-label">${escapeHtml(formatOption(key))}</span>
        <div class="bar-track"><div class="bar-fill" style="width:${Math.max(4, (value / max) * 100)}%"></div></div>
        <span>${value}</span>
      </div>`
    )
    .join("");
}

function renderMultiList(listId, values, selectedSet, label, compact = false) {
  const list = el(listId);
  if (!list) return;
  list.className = compact ? "corpus-multi-list compact" : "corpus-multi-list";
  list.innerHTML = values
    .map(
      (value) => `<label class="corpus-multi-option">
        <input type="checkbox" data-filter-list="${listId}" value="${escapeHtml(value)}" ${selectedSet.has(value) ? "checked" : ""} />
        <span>${escapeHtml(label ? label(value) : value)}</span>
      </label>`
    )
    .join("");
}

function updateCorpusFilterLegends() {
  const config = [
    ["filter-category-list", state.corpusFilters.categories],
    ["filter-group-list", state.corpusFilters.groups],
    ["filter-env-list", state.corpusFilters.envs],
    ["filter-position-list", state.corpusFilters.positions],
    ["filter-priority-list", state.corpusFilters.priorities],
    ["filter-difficulty-list", state.corpusFilters.difficulties],
    ["filter-blind-list", state.corpusFilters.blinds],
  ];
  config.forEach(([listId, selectedSet]) => {
    const list = el(listId);
    const field = list?.closest(".corpus-multi-field");
    const legend = field?.querySelector("legend");
    if (!legend) return;
    if (!legend.dataset.label) legend.dataset.label = legend.textContent.trim();
    const total = list.querySelectorAll("input").length;
    const selected = selectedSet.size;
    legend.innerHTML = `<span>${escapeHtml(legend.dataset.label)}</span><span class="corpus-filter-count">${selected ? `${selected}/${total}` : total}</span><span class="corpus-filter-chevron">⌄</span>`;
  });
}

function renderAllCorpusFilterOptions() {
  renderMultiList("filter-category-list", unique(source.utterances, fields.category), state.corpusFilters.categories, formatOption);
  renderMultiList("filter-group-list", unique(source.utterances, fields.group), state.corpusFilters.groups);
  renderMultiList("filter-env-list", unique(source.utterances, fields.env), state.corpusFilters.envs);
  renderMultiList("filter-position-list", unique(source.utterances, fields.position), state.corpusFilters.positions);
  renderMultiList("filter-priority-list", ["P0", "P1", "P2"], state.corpusFilters.priorities, null, true);
  renderMultiList("filter-difficulty-list", unique(source.utterances, fields.difficulty), state.corpusFilters.difficulties);
  renderMultiList("filter-blind-list", unique(source.utterances, fields.blind), state.corpusFilters.blinds, null, true);
  updateCorpusFilterLegends();
}

function updateRealAudioFilterLegends() {
  const config = [
    ["real-filter-category-list", state.realAudioFilters.categories],
    ["real-filter-group-list", state.realAudioFilters.groups],
    ["real-filter-env-list", state.realAudioFilters.envs],
    ["real-filter-position-list", state.realAudioFilters.positions],
    ["real-filter-priority-list", state.realAudioFilters.priorities],
    ["real-filter-difficulty-list", state.realAudioFilters.difficulties],
    ["real-filter-blind-list", state.realAudioFilters.blinds],
  ];
  config.forEach(([listId, selectedSet]) => {
    const list = el(listId);
    const field = list?.closest(".corpus-multi-field");
    const legend = field?.querySelector("legend");
    if (!legend) return;
    if (!legend.dataset.label) legend.dataset.label = legend.textContent.trim();
    const total = list.querySelectorAll("input").length;
    const selected = selectedSet.size;
    legend.innerHTML = `<span>${escapeHtml(legend.dataset.label)}</span><span class="corpus-filter-count">${selected ? `${selected}/${total}` : total}</span><span class="corpus-filter-chevron">⌄</span>`;
  });
}

function renderRealAudioFilterOptions() {
  renderMultiList("real-filter-category-list", unique(source.utterances, fields.category), state.realAudioFilters.categories, formatOption);
  renderMultiList("real-filter-group-list", unique(source.utterances, fields.group), state.realAudioFilters.groups);
  renderMultiList("real-filter-env-list", unique(source.utterances, fields.env), state.realAudioFilters.envs);
  renderMultiList("real-filter-position-list", unique(source.utterances, fields.position), state.realAudioFilters.positions);
  renderMultiList("real-filter-priority-list", ["P0", "P1", "P2"], state.realAudioFilters.priorities, null, true);
  renderMultiList("real-filter-difficulty-list", unique(source.utterances, fields.difficulty), state.realAudioFilters.difficulties);
  renderMultiList("real-filter-blind-list", unique(source.utterances, fields.blind), state.realAudioFilters.blinds, null, true);
  updateRealAudioFilterLegends();
}

function filteredCorpusRows() {
  const f = state.corpusFilters;
  const q = (el("filter-search")?.value || "").trim().toLowerCase();
  return source.utterances.filter((row) => {
    if (f.categories.size && !f.categories.has(row[fields.category])) return false;
    if (f.groups.size && !f.groups.has(row[fields.group])) return false;
    if (f.envs.size && !f.envs.has(row[fields.env])) return false;
    if (f.positions.size && !f.positions.has(row[fields.position])) return false;
    if (f.priorities.size && !f.priorities.has(inferPriority(row))) return false;
    if (f.difficulties.size && !f.difficulties.has(row[fields.difficulty])) return false;
    if (f.blinds.size && !f.blinds.has(row[fields.blind])) return false;
    if (!q) return true;
    return [
      row[fields.id],
      row[fields.text],
      row[fields.category],
      row[fields.intent],
      row[fields.slots],
      row[fields.group],
      row[fields.env],
      row[fields.position],
    ]
      .join(" ")
      .toLowerCase()
      .includes(q);
  });
}

function currentCorpusPage() {
  const rows = filteredCorpusRows();
  const totalPages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  state.page = Math.min(Math.max(1, state.page), totalPages);
  const start = (state.page - 1) * PAGE_SIZE;
  return { rows, pageRows: rows.slice(start, start + PAGE_SIZE), totalPages };
}

function renderCorpus() {
  const { rows, pageRows, totalPages } = currentCorpusPage();
  const visibleIds = new Set(rows.map((row) => row[fields.id]));
  [...state.selectedIds].forEach((id) => {
    if (!visibleIds.has(id)) state.selectedIds.delete(id);
  });
  el("corpus-count").textContent = `${rows.length} 条结果，已选 ${state.selectedIds.size} 条`;
  el("page-info").textContent = `${state.page} / ${totalPages}`;
  el("toggle-page").checked = pageRows.length > 0 && pageRows.every((row) => state.selectedIds.has(row[fields.id]));
  el("corpus-table").innerHTML = pageRows
    .map((row) => {
      const id = row[fields.id];
      const audioAsset = getPreferredCorpusAudioAsset(row);
      return `<tr>
        <td><input type="checkbox" data-row-id="${escapeHtml(id)}" ${state.selectedIds.has(id) ? "checked" : ""} /></td>
        <td><span class="tag">${escapeHtml(id)}</span></td>
        <td><strong>${escapeHtml(row[fields.text])}</strong><div class="subline">${escapeHtml(row[fields.intent])} / ${escapeHtml(
        row[fields.slots]
      )}</div></td>
        <td class="corpus-audio-cell">
          <button class="ghost-button small-button audio-play-button" data-play-corpus-id="${escapeHtml(id)}">
            ${audioAsset ? "播放" : "朗读"}
          </button>
          <div class="subline">${audioAsset ? escapeHtml(audioAsset.voice || audioAsset.kind || "已生成") : "浏览器 TTS"}</div>
        </td>
        <td>${escapeHtml(formatOption(row[fields.category]))}</td>
        <td>${escapeHtml(row[fields.env])}</td>
        <td>${escapeHtml(row[fields.position])}</td>
        <td><span class="pill fail">${inferPriority(row)}</span></td>
        <td>${escapeHtml(row[fields.difficulty])}</td>
        <td>${escapeHtml(row[fields.blind])}</td>
      </tr>`;
    })
    .join("");
}

function filteredAudioRows() {
  const q = (el("audio-search")?.value || "").trim().toLowerCase();
  const kind = el("audio-kind")?.value || "";
  const category = el("audio-category")?.value || "";
  const env = el("audio-env-filter")?.value || "";
  return source.utterances.filter((row) => {
    const versions = audioById.get(row[fields.id]) || [];
    if (kind === "__with_audio" && !versions.length) return false;
    if (kind === "__without_audio" && versions.length) return false;
    if (kind && !kind.startsWith("__") && !versions.some((asset) => asset.kind === kind)) return false;
    if (category && row[fields.category] !== category) return false;
    if (env && row[fields.env] !== env) return false;
    if (!q) return true;
    return [row[fields.id], row[fields.text], row[fields.category], row[fields.intent], row[fields.slots]].join(" ").toLowerCase().includes(q);
  });
}

function renderAudio() {
  const rows = filteredAudioRows().slice(0, 80);
  const allRows = filteredAudioRows();
  const versionCount = allRows.reduce((sum, row) => sum + (audioById.get(row[fields.id]) || []).length, 0);
  el("audio-count").textContent = `${allRows.length} 条语料 / ${versionCount} 个音频版本，已选 ${state.selectedAudioUtteranceIds.size} 条`;
  if (!rows.length) {
    el("audio-list").className = "audio-list empty-state";
    el("audio-list").textContent = "没有匹配的音频语料。";
    return;
  }
  el("audio-list").className = "audio-list";
  el("audio-list").innerHTML = rows
    .map((row) => {
      const id = row[fields.id];
      const versions = audioById.get(id) || [];
      return `<article class="audio-item">
        <div class="audio-item-head">
          <label class="check audio-check">
            <input type="checkbox" data-audio-utterance-id="${escapeHtml(id)}" ${state.selectedAudioUtteranceIds.has(id) ? "checked" : ""} />
            <span><strong>${escapeHtml(id)} · ${escapeHtml(row[fields.text])}</strong>
            <span class="subline">${escapeHtml(formatOption(row[fields.category]))} / ${escapeHtml(row[fields.env])}</span></span>
          </label>
        </div>
        ${versions.length ? versions.map(renderAudioAsset).join("") : '<div class="empty-state compact-empty">这条语料还没有生成音频文件。</div>'}
        <div class="button-row">
          <button class="ghost-button" data-speak-corpus-id="${escapeHtml(id)}">朗读此语料</button>
          <button class="ghost-button" data-add-audio-plan="${escapeHtml(id)}">实车执行此语料</button>
          <button class="ghost-button" data-view-corpus-id="${escapeHtml(id)}">查看语料库记录</button>
        </div>
      </article>`;
    })
    .join("");
}

function renderAudioAsset(asset) {
  return `<div class="audio-version-card">
    <div class="audio-version-line">
      <span class="pill">${escapeHtml(asset.kind || "音频")}</span>
      <span class="subline">${escapeHtml(asset.file?.split("/").pop() || "")}</span>
    </div>
    <audio controls preload="none" src="${escapeHtml(asset.file)}"></audio>
  </div>`;
}

function domainRows() {
  return domainData.items || [];
}

function selectedDomainModules() {
  return [...state.selectedDomainModules];
}

function filteredDomainRows() {
  const q = (el("domain-search")?.value || "").trim().toLowerCase();
  const scene = el("domain-scene")?.value || "";
  const modules = selectedDomainModules();
  return domainRows().filter((row) => {
    if (modules.length && !modules.includes(row.expectedDomain)) return false;
    if (scene && row.sourceFile !== scene) return false;
    if (!q) return true;
    return [row.id, row.text, row.expectedDomain, row.expectedDomainZh, row.scene, row.sourceFile, row.module].join(" ").toLowerCase().includes(q);
  });
}

function renderDomainModuleOptions() {
  const modules = unique(domainRows(), "expectedDomain");
  el("domain-module-list").innerHTML = modules
    .map(
      (module) => `<label class="domain-module-option">
        <input type="checkbox" data-domain-module="${escapeHtml(module)}" ${state.selectedDomainModules.has(module) ? "checked" : ""} />
        <span>${escapeHtml(formatOption(module))}</span>
      </label>`
    )
    .join("");
}

function updateDomainSceneOptions() {
  const modules = selectedDomainModules();
  const rows = modules.length ? domainRows().filter((row) => modules.includes(row.expectedDomain)) : domainRows();
  setOptions("domain-scene", unique(rows, "sourceFile"));
}

function currentDomainPageRows() {
  const rows = filteredDomainRows();
  const totalPages = Math.max(1, Math.ceil(rows.length / state.domainPageSize));
  state.domainPage = Math.min(Math.max(1, state.domainPage), totalPages);
  const start = (state.domainPage - 1) * state.domainPageSize;
  return { rows, pageRows: rows.slice(start, start + state.domainPageSize), totalPages, start, end: Math.min(rows.length, start + state.domainPageSize) };
}

function renderDomain() {
  const { rows, pageRows, totalPages, start, end } = currentDomainPageRows();
  const stats = resultStats(state.domainResults);
  el("domain-corpus-meta").textContent = `${domainData.summary?.utteranceCount || rows.length} 条语料，${domainData.summary?.fileCount || 0} 个文件`;
  el("domain-count").textContent = `${rows.length} 条结果，已选 ${state.selectedDomainIds.size} 条`;
  el("domain-selected-note").textContent = `已选择 ${state.selectedDomainIds.size} 项`;
  el("domain-run-total").textContent = stats.total;
  el("domain-accuracy").textContent = passRate(stats.pass, stats.total);
  el("domain-failures").textContent = stats.fail;
  el("domain-avg-latency").textContent = stats.avgLatency ? `${stats.avgLatency}ms` : "--";
  el("domain-progress").style.width = stats.total ? `${Math.max(4, (stats.pass / stats.total) * 100)}%` : "0%";
  el("domain-page-range").textContent = rows.length ? `第 ${start + 1}-${end} 条/总共 ${rows.length} 条` : "第 0-0 条/总共 0 条";
  el("domain-prev-page").disabled = state.domainPage <= 1;
  el("domain-next-page").disabled = state.domainPage >= totalPages;
  el("domain-page-size").value = String(state.domainPageSize);
  renderDomainPages(totalPages);
  el("domain-table").innerHTML = pageRows.length
    ? pageRows.map(renderDomainRow).join("")
    : '<div class="empty-state">没有匹配的落域语料。</div>';
  renderDomainResults();
}

function renderDomainPages(totalPages) {
  const pages = [];
  const page = state.domainPage;
  for (let i = Math.max(1, page - 2); i <= Math.min(totalPages, page + 2); i++) pages.push(i);
  if (!pages.includes(1)) pages.unshift(1);
  if (!pages.includes(totalPages)) pages.push(totalPages);
  el("domain-page-numbers").innerHTML = pages
    .map((p, idx) => `${idx && p - pages[idx - 1] > 1 ? '<span>...</span>' : ""}<button class="ghost-button ${p === page ? "active" : ""}" data-domain-page="${p}">${p}</button>`)
    .join("");
}

function renderDomainRow(row) {
  const checked = state.selectedDomainIds.has(row.id) ? "checked" : "";
  return `<article class="domain-item ${checked ? "selected" : ""}">
    <label class="check">
      <input type="checkbox" data-domain-id="${escapeHtml(row.id)}" ${checked} />
      <span><strong>${escapeHtml(row.id)} · ${escapeHtml(row.text)}</strong>
      <span class="subline">期望：${escapeHtml(formatOption(row.expectedDomain))} · 意图：${escapeHtml(row.expectedIntent || "")}</span></span>
    </label>
    <div class="domain-meta-grid">
      <span>模块目录：${escapeHtml(row.module || "")}</span>
      <span>场景：${escapeHtml(row.scene || "")}</span>
      <span>轮次：${escapeHtml(row.turn || "")}</span>
      <span>来源：${escapeHtml(row.sourceFile || "")}:${escapeHtml(row.line || "")}</span>
    </div>
  </article>`;
}

function renderDomainResults() {
  if (!state.domainResults.length) {
    el("domain-results").className = "domain-results empty-state";
    el("domain-results").textContent = "暂无落域测试结果。";
    return;
  }
  el("domain-results").className = "domain-results";
  el("domain-results").innerHTML = state.domainResults
    .slice()
    .reverse()
    .map(
      (row, index) => `<article class="domain-result-item ${row.pass ? "pass" : "fail"}">
        <button class="ghost-button small-button" data-copy-domain-response="${state.domainResults.length - 1 - index}">复制响应</button>
        <strong>${row.pass ? "通过" : "失败"} · ${escapeHtml(row.id)}</strong>
        <p>${escapeHtml(row.text)}</p>
        <div class="subline">期望 ${escapeHtml(row.expectedDomain)}，实际 ${escapeHtml(row.actualDomain || "null")} · ${row.latency}ms</div>
        <details><summary>查看接口响应</summary><pre>${escapeHtml(JSON.stringify(row.rawResponse || row.error || {}, null, 2))}</pre></details>
      </article>`
    )
    .join("");
}

async function runDomainTests() {
  const ids = [...state.selectedDomainIds];
  if (!ids.length) return alert("请先选择落域语料。");
  const endpoint = el("domain-endpoint").value.trim();
  if (!endpoint) return alert("请填写落域接口地址。");
  const rows = ids.map((id) => domainRows().find((row) => row.id === id)).filter(Boolean);
  for (const [index, row] of rows.entries()) {
    const started = performance.now();
    try {
      const response = await fetch("/api/voice-test/domain-classification", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          targetUrl: endpoint,
          current_text: row.text,
          requestId: `${row.id}-${Date.now()}-${index}`,
          modelStrategy: "NLP_FLD_V2",
        }),
      });
      const data = await response.json();
      const actual = String(data.normalized?.domain || data.result?.domain?.name || data.domain?.name || "").toUpperCase();
      state.domainResults.push({
        resultType: "domain",
        id: row.id,
        text: row.text,
        expectedDomain: row.expectedDomain,
        actualDomain: actual || null,
        pass: actual === String(row.expectedDomain).toUpperCase(),
        latency: Math.round(performance.now() - started),
        reason: actual === String(row.expectedDomain).toUpperCase() ? "落域匹配" : `期望 ${row.expectedDomain}，实际 ${actual || "null"}`,
        rawResponse: data.rawResponse || data,
        module: row.module,
        scene: row.scene,
        timestamp: new Date().toLocaleString("zh-CN"),
      });
    } catch (error) {
      state.domainResults.push({
        resultType: "domain",
        id: row.id,
        text: row.text,
        expectedDomain: row.expectedDomain,
        actualDomain: null,
        pass: false,
        latency: Math.round(performance.now() - started),
        reason: error.message,
        error: error.message,
        timestamp: new Date().toLocaleString("zh-CN"),
      });
    }
    renderDomain();
  }
  state.results.push(...state.domainResults.slice(-rows.length));
  saveState();
  await saveReport(buildReportPayload(state.domainResults.slice(-rows.length), "自动归档-落域测试报告-", "domain"));
}

function resultStats(rows) {
  const total = rows.length;
  const pass = rows.filter((row) => row.pass).length;
  const fail = total - pass;
  const latencies = rows.map((row) => Number(row.latency)).filter(Boolean);
  return {
    total,
    pass,
    fail,
    avgLatency: latencies.length ? Math.round(latencies.reduce((a, b) => a + b, 0) / latencies.length) : 0,
  };
}

function renderDevices() {
  const adbSerials = new Set(state.adbDevices.map((device) => device.serial));
  const list = el("device-list");
  if (!state.devices.length) {
    list.className = "device-list empty-state";
    list.textContent = "暂无登记设备。真实连接状态请看下方 ADB 设备。";
    return;
  }
  list.className = "device-list";
  list.innerHTML = state.devices
    .map((device) => {
      const connected = device.adbSerial && adbSerials.has(device.adbSerial);
      return `<article class="device-item">
        <span class="dot ${connected ? "online" : "warn"}"></span>
        <div><strong>${escapeHtml(device.name)}</strong><div class="device-status">${escapeHtml(device.type || "")} · ${escapeHtml(
        device.version || "未填写版本"
      )}</div>${device.adbSerial ? `<div class="subline">ADB Serial：${escapeHtml(device.adbSerial)}</div>` : ""}</div>
        <div class="device-actions"><span class="pill ${connected ? "" : "warn"}">${connected ? "ADB 已连接" : "仅登记"}</span>
        <button class="danger-button" data-delete-device="${escapeHtml(device.id)}">删除</button></div>
      </article>`;
    })
    .join("");
}

function renderAdbDevices() {
  const select = el("real-device-select");
  const current = select.value;
  if (!state.adbDevices.length) {
    select.innerHTML = '<option value="">未发现 ADB 设备</option>';
    el("adb-device-list").className = "adb-device-list empty-state";
    el("adb-device-list").textContent = "未发现 ADB 设备。";
  } else {
    select.innerHTML = state.adbDevices
      .map((device) => `<option value="${escapeHtml(device.serial)}">${escapeHtml(device.serial)} · ${escapeHtml(device.model || device.product || device.status)}</option>`)
      .join("");
    if (current && state.adbDevices.some((device) => device.serial === current)) select.value = current;
    const selected = select.value;
    el("adb-device-list").className = "adb-device-list";
    el("adb-device-list").innerHTML = state.adbDevices
      .map(
        (device) => `<article class="adb-device-item ${device.serial === selected ? "selected" : ""}">
          <span class="dot online"></span>
          <div><strong>${escapeHtml(device.serial)}</strong><div class="subline">${escapeHtml(device.model || device.product || device.status)}</div></div>
          <span class="pill">${device.serial === selected ? "当前连接" : "可用"}</span>
        </article>`
      )
      .join("");
  }
  renderRealDeviceStatus();
}

function renderRealDeviceStatus() {
  const serial = el("real-device-select")?.value || "";
  const device = state.adbDevices.find((item) => item.serial === serial);
  const status = el("real-device-status");
  if (!status) return;
  if (!device) {
    status.className = "field-hint";
    status.textContent = "未连接 ADB 设备";
  } else {
    status.className = "field-hint connected";
    status.textContent = `已连接：${device.serial} / ${device.model || device.product || device.status}`;
  }
}

async function loadAdbDevices() {
  try {
    const response = await fetch("/api/voice-test/adb-devices", { cache: "no-store" });
    const data = await response.json();
    state.adbDevices = data.devices || [];
    appendRealVoiceLog(state.adbDevices.length ? `发现 ${state.adbDevices.length} 台 ADB 设备。` : "未发现 ADB 设备。");
  } catch (error) {
    state.adbDevices = [];
    appendRealVoiceLog(`刷新 ADB 失败：${error.message}`);
  }
  renderAdbDevices();
  renderDevices();
}

function realAudioRows() {
  const f = state.realAudioFilters;
  const q = (el("real-audio-search")?.value || "").trim().toLowerCase();
  return source.utterances.filter((row) => {
    if (isWakeUtterance(row)) return false;
    if (f.categories.size && !f.categories.has(row[fields.category])) return false;
    if (f.groups.size && !f.groups.has(row[fields.group])) return false;
    if (f.envs.size && !f.envs.has(row[fields.env])) return false;
    if (f.positions.size && !f.positions.has(row[fields.position])) return false;
    if (f.priorities.size && !f.priorities.has(inferPriority(row))) return false;
    if (f.difficulties.size && !f.difficulties.has(row[fields.difficulty])) return false;
    if (f.blinds.size && !f.blinds.has(row[fields.blind])) return false;
    if (!q) return true;
    return [
      row[fields.id],
      row[fields.text],
      row[fields.category],
      row[fields.intent],
      row[fields.slots],
      row[fields.group],
      row[fields.env],
      row[fields.position],
    ]
      .join(" ")
      .toLowerCase()
      .includes(q);
  });
}

function currentRealAudioPageRows() {
  const rows = realAudioRows();
  const totalPages = Math.max(1, Math.ceil(rows.length / state.realAudioPageSize));
  state.realAudioPage = Math.min(Math.max(1, state.realAudioPage), totalPages);
  const start = (state.realAudioPage - 1) * state.realAudioPageSize;
  return { rows, pageRows: rows.slice(start, start + state.realAudioPageSize), totalPages, start, end: Math.min(rows.length, start + state.realAudioPageSize) };
}

function renderRealAudioCases() {
  const { rows, pageRows, totalPages, start, end } = currentRealAudioPageRows();
  const visibleIds = new Set(rows.map((row) => row[fields.id]));
  [...state.selectedRealAudioIds].forEach((id) => {
    const row = byId.get(id);
    if (!row || isWakeUtterance(row) || !visibleIds.has(id)) state.selectedRealAudioIds.delete(id);
  });
  el("real-audio-count").textContent = `${rows.length} 条语料，已选 ${state.selectedRealAudioIds.size} 条`;
  el("real-audio-page-range").textContent = rows.length ? `第 ${start + 1}-${end} 条/总共 ${rows.length} 条` : "第 0-0 条/总共 0 条";
  el("real-audio-page-info").textContent = `${state.realAudioPage} / ${totalPages}`;
  el("real-audio-prev").disabled = state.realAudioPage <= 1;
  el("real-audio-next").disabled = state.realAudioPage >= totalPages;
  el("real-audio-page-size").value = String(state.realAudioPageSize);
  const list = el("real-audio-list");
  if (!pageRows.length) {
    list.className = "real-audio-list empty-state";
    list.textContent = "暂无匹配语料。";
    return;
  }
  list.className = "real-audio-list";
  list.innerHTML = pageRows
    .map((row) => {
      const id = row[fields.id];
      const asset = getPreferredCorpusAudioAsset(row);
      return `<article class="real-audio-item ${state.selectedRealAudioIds.has(id) ? "selected" : ""}">
        <label class="check audio-check">
          <input type="checkbox" data-real-audio-id="${escapeHtml(id)}" ${state.selectedRealAudioIds.has(id) ? "checked" : ""} />
          <span><strong>${escapeHtml(id)} · ${escapeHtml(row[fields.text])}</strong>
          <span class="subline">${escapeHtml(formatOption(row[fields.category]))} / ${escapeHtml(row[fields.group])} / ${escapeHtml(row[fields.env])} / ${escapeHtml(row[fields.position])}</span></span>
        </label>
        <div class="audio-version-line"><span class="pill">${asset ? "语料库音频" : "待生成"}</span><span class="subline">${asset ? escapeHtml(asset.voice || asset.kind || asset.file.split("/").pop()) : "执行前生成并绑定到语料库"}</span></div>
      </article>`;
    })
    .join("");
}

function selectedRealAudioRowsInCurrentResult() {
  const visibleIds = new Set(realAudioRows().map((row) => row[fields.id]));
  return [...state.selectedRealAudioIds]
    .filter((id) => visibleIds.has(id))
    .map((id) => byId.get(id))
    .filter(Boolean);
}

async function prepareRealVoiceAssets(rows) {
  const prepared = new Map();
  const missing = rows.filter((row) => !getPreferredCorpusAudioAsset(row));
  rows.forEach((row) => {
    const asset = getPreferredCorpusAudioAsset(row);
    if (asset?.file) prepared.set(row[fields.id], asset);
  });
  if (!missing.length) return prepared;

  appendRealVoiceLog(`本次有 ${missing.length} 条语料没有语料库音频，先生成并绑定后再执行。`);
  let done = 0;
  const concurrency = 3;
  for (let i = 0; i < missing.length; i += concurrency) {
    if (!state.realVoiceRunning) break;
    const batch = missing.slice(i, i + concurrency);
    const results = await Promise.allSettled(batch.map((row) => generateUnifiedCorpusAudio(row)));
    results.forEach((result, index) => {
      const row = batch[index];
      done += 1;
      if (result.status === "fulfilled") {
        prepared.set(row[fields.id], result.value);
        appendRealVoiceLog(`语料库音频准备 ${done}/${missing.length}：${row[fields.id]}`);
      } else {
        appendRealVoiceLog(`语料库音频生成失败 ${row[fields.id]}：${result.reason?.message || result.reason}`);
      }
    });
    renderRealAudioCases();
  }
  return prepared;
}

function renderVehicle() {
  renderDevices();
  renderAdbDevices();
  renderRealAudioCases();
}

function appendRealVoiceLog(line) {
  const box = el("real-voice-log");
  if (!box) return;
  if (box.textContent.includes("等待执行")) box.textContent = "";
  box.textContent += `${new Date().toLocaleTimeString("zh-CN")}  ${line}\n`;
  box.scrollTop = box.scrollHeight;
}

async function runRealVoiceRows(rows) {
  if (state.realVoiceRunning) {
    appendRealVoiceLog("已有实车测试正在执行，请先等待完成或点击停止。");
    return;
  }
  const serial = el("real-device-select")?.value || state.adbDevices[0]?.serial || "";
  if (!serial) return appendRealVoiceLog("没有可用 ADB 设备，请先刷新 ADB。");
  const runnable = rows.filter((row) => row && !isWakeUtterance(row));
  if (!runnable.length) return appendRealVoiceLog("没有可实测语料，请先选择语料。");
  state.realVoiceRunning = true;
  const runResults = [];
  appendRealVoiceLog(`实车测试启动：设备 ${serial}，语料 ${runnable.length} 条。`);
  const preparedAssets = await prepareRealVoiceAssets(runnable);
  if (!state.realVoiceRunning) return;
  for (const [index, row] of runnable.entries()) {
    if (!state.realVoiceRunning) break;
    const asset = preparedAssets.get(row[fields.id]) || getPreferredCorpusAudioAsset(row);
    appendRealVoiceLog(`(${index + 1}/${runnable.length}) 播放 ${row[fields.id]}：${row[fields.text]}`);
    try {
      const wakeText = el("real-wake-word")?.value || "你好小豆";
      if (asset?.file) {
        appendRealVoiceLog(`播放链路：先唤醒「${wakeText}」，再播放语料库音频 ${asset.file}`);
      } else {
        appendRealVoiceLog("这条语料暂未绑定语料库音频，服务端会临时生成命令音频。");
      }
      const response = await fetch("/api/voice-test/real-voice-test", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          serial,
          packageName: el("real-package-name")?.value || "com.jidouauto.voiceassistant",
          wakeText,
          wakeGapMs: Number(el("real-wake-gap")?.value) || 2200,
          listenMs: Math.max(14000, Number(el("real-listen-ms")?.value) || 14000),
          combinedMode: false,
          forceRestart: false,
          startActivity: index === 0,
          prePlayMs: index === 0 ? 1200 : 0,
          asrOnlyMode: false,
          utteranceId: row[fields.id],
          utteranceText: row[fields.text],
          expectedIntent: row[fields.intent],
          expectedDomain: row[fields.category],
          expectedSlots: row[fields.slots],
          audioFile: asset?.file || "",
        }),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || "实车接口返回失败");
      const result = {
        resultType: "voice",
        category: row[fields.category],
        env: row[fields.env],
        priority: inferPriority(row),
        text: row[fields.text],
        ...data.result,
      };
      state.results.push(result);
      runResults.push(result);
      if (result.wakeAudioFile) appendRealVoiceLog(`服务端实际唤醒词音频：${result.wakeAudioFile}`);
      if (result.commandAudioFile) appendRealVoiceLog(`服务端实际命令音频：${result.commandAudioFile}`);
      appendRealVoiceLog(`${result.pass ? "PASS" : "FAIL"} ${result.id} · ${result.reason || ""}`);
    } catch (error) {
      const failed = {
        resultType: "voice",
        id: row[fields.id],
        text: row[fields.text],
        category: row[fields.category],
        env: row[fields.env],
        mode: "real-car",
        priority: inferPriority(row),
        pass: false,
        latency: 0,
        reason: error.message,
        expectedDomain: row[fields.category],
        timestamp: new Date().toLocaleString("zh-CN"),
      };
      state.results.push(failed);
      runResults.push(failed);
      appendRealVoiceLog(`FAIL ${failed.id} · ${error.message}`);
    }
    saveState();
    renderReport();
  }
  state.realVoiceRunning = false;
  renderVehicle();
  if (runResults.length) {
    const saved = await saveReport(buildReportPayload(runResults, "实车语音回归测试-", "voice"));
    if (saved) appendRealVoiceLog(`实车报告已保存：${saved.title}`);
  }
}

function runSelectedCorpusOnVehicle() {
  const rows = [...state.selectedIds].map((id) => byId.get(id)).filter(Boolean);
  if (!rows.length) return alert("请先在语料库勾选要实车测试的语料。");
  state.selectedRealAudioIds.clear();
  Object.values(state.realAudioFilters).forEach((value) => value.clear());
  if (el("real-audio-search")) el("real-audio-search").value = "";
  state.realAudioPage = 1;
  rows.filter((row) => !isWakeUtterance(row)).forEach((row) => state.selectedRealAudioIds.add(row[fields.id]));
  switchView("vehicle");
  runRealVoiceRows(rows);
}

function renderReport() {
  const data = state.selectedReportData || { title: "当前评测报告", reportType: "voice", results: state.results };
  const results = filteredReportResults(data.results || []);
  const stats = resultStats(results);
  el("report-detail-title").textContent = data.title || "当前评测报告";
  const reportType = data.reportType === "domain" ? "domain" : "voice";
  el("report-detail-desc").textContent = `${reportType === "domain" ? "落域" : "语音"}测试报告 · ${results.length} 条结果`;
  el("report-total").textContent = stats.total;
  el("report-pass-count").textContent = stats.pass;
  el("report-fail-count").textContent = stats.fail;
  el("report-pass-rate").textContent = passRate(stats.pass, stats.total);
  renderReportFilterOptions(data.results || []);
  renderReportBars(results, reportType);
  renderReportTable(results, reportType);
}

function filteredReportResults(rows) {
  const f = state.reportFilters;
  const q = f.q.toLowerCase();
  return rows.filter((row) => {
    if (f.result === "pass" && !row.pass) return false;
    if (f.result === "fail" && row.pass) return false;
    if (f.category && (row.category || row.expectedDomain || row.module) !== f.category) return false;
    if (f.mode && (row.mode || row.actualDomain || row.expectedDomain) !== f.mode) return false;
    if (f.priority && row.priority !== f.priority) return false;
    if (!q) return true;
    return [row.id, row.text, row.reason, row.asr, row.expectedDomain, row.actualDomain, row.domain].join(" ").toLowerCase().includes(q);
  });
}

function renderReportFilterOptions(rows) {
  setOptions("report-filter-category", [...new Set(rows.map((row) => row.category || row.expectedDomain || row.module).filter(Boolean))]);
  setOptions("report-filter-mode", [...new Set(rows.map((row) => row.mode || row.actualDomain || row.expectedDomain).filter(Boolean))]);
  setOptions("report-filter-priority", [...new Set(rows.map((row) => row.priority).filter(Boolean))]);
  el("report-filter-result").value = state.reportFilters.result;
  el("report-filter-search").value = state.reportFilters.q;
  el("report-filter-category").value = state.reportFilters.category;
  el("report-filter-mode").value = state.reportFilters.mode;
  el("report-filter-priority").value = state.reportFilters.priority;
}

function renderReportBars(results, type) {
  const categoryCounts = countValues(results.map((row) => row.category || row.expectedDomain || "未分类"));
  const failCounts = countValues(results.filter((row) => !row.pass).map((row) => row.reason || "失败"));
  el("report-bars").innerHTML = `<div class="report-detail-grid">
    ${renderMiniStats(type === "domain" ? "期望域分布" : "分类分布", categoryCounts)}
    ${renderMiniStats("失败原因", failCounts)}
  </div>`;
}

function renderMiniStats(title, counts) {
  const entries = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 12);
  return `<section class="report-detail-block"><h4>${escapeHtml(title)}</h4>${
    entries.length
      ? `<div class="report-stat-grid">${entries
          .map(([key, value]) => `<div class="mini-stat-row"><span>${escapeHtml(key)}</span><strong>${value}</strong></div>`)
          .join("")}</div>`
      : '<div class="empty-state compact-empty">暂无数据</div>'
  }</section>`;
}

function renderReportTable(results, type) {
  if (!results.length) {
    el("failure-list").className = "failure-list empty-state";
    el("failure-list").textContent = "暂无测试明细。";
    return;
  }
  el("failure-list").className = "failure-list";
  const rows = results
    .map(
      (row, index) => `<tr>
        <td>${index + 1}</td><td>${escapeHtml(row.id || "")}</td><td>${escapeHtml(row.text || "")}</td>
        <td>${escapeHtml(row.category || row.expectedDomain || "")}</td>
        <td>${escapeHtml(row.mode || row.actualDomain || row.domain || "")}</td>
        <td>${escapeHtml(row.env || row.module || "")}</td>
        <td>${escapeHtml(row.priority || "")}</td>
        <td class="${row.pass ? "pass-text" : "fail-text"}">${row.pass ? "通过" : "失败"}</td>
        <td>${escapeHtml(row.latency || "")}ms</td>
        <td>${escapeHtml(row.reason || "")}</td>
        <td>${escapeHtml(row.asr || row.actualDomain || "")}</td>
        <td>${escapeHtml(row.intent || row.expectedIntent || "")}</td>
        <td>${escapeHtml(row.slots || row.expectedSlots || "")}</td>
      </tr>`
    )
    .join("");
  el("failure-list").innerHTML = `<section class="report-detail-block wide-detail-block">
    <h4>完整测试明细</h4>
    <div class="report-table-wrap"><table class="report-detail-table">
      <thead><tr><th>#</th><th>编号</th><th>语料</th><th>${type === "domain" ? "期望域" : "类别"}</th><th>${type === "domain" ? "实际域" : "模式"}</th><th>环境/模块</th><th>优先级</th><th>结果</th><th>耗时</th><th>原因</th><th>ASR/实际</th><th>意图</th><th>槽位</th></tr></thead>
      <tbody>${rows}</tbody>
    </table></div>
  </section>`;
}

function buildReportPayload(results, titlePrefix, type) {
  const stats = resultStats(results);
  const timestamp = new Date();
  return {
    reportType: type,
    title: `${titlePrefix}${timestamp.toISOString().replace(/[-:TZ.]/g, "").slice(0, 14)}`,
    generatedAt: timestamp.toISOString(),
    generatedAtText: timestamp.toLocaleString("zh-CN"),
    summary: {
      total: stats.total,
      pass: stats.pass,
      fail: stats.fail,
      passRateText: passRate(stats.pass, stats.total),
      avgLatency: stats.avgLatency,
    },
    runConfig: {
      endpoint: type === "domain" ? el("domain-endpoint")?.value : "",
      selectedDevice: el("real-device-select")?.value || "",
      corpusSource: source.summary?.sourceFile || "product_corpus",
    },
    results,
  };
}

async function saveReport(payload) {
  try {
    const response = await fetch("/api/voice-test/reports", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload || buildReportPayload(state.results, "手动保存-语音报告-", "voice")),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "保存失败");
    await loadReportHistory();
    return data.report;
  } catch (error) {
    alert(`保存报告失败：${error.message}`);
    return null;
  }
}

async function loadReportHistory() {
  try {
    const response = await fetch("/api/voice-test/reports", { cache: "no-store" });
    const data = await response.json();
    state.reportHistory = data.reports || [];
  } catch {
    state.reportHistory = [];
  }
  renderReportHistory();
}

function renderReportHistory() {
  el("report-history-meta").textContent = `${state.reportHistory.length} 份报告，目录：reports`;
  if (!state.reportHistory.length) {
    el("report-history-list").className = "report-history-list empty-state";
    el("report-history-list").textContent = "暂无历史报告。";
    return;
  }
  el("report-history-list").className = "report-history-list";
  el("report-history-list").innerHTML = state.reportHistory
    .map(
      (report) => `<article class="report-history-item" data-report-id="${escapeHtml(report.id)}" tabindex="0">
        <span class="pill ${report.reportType === "domain" ? "warn" : ""}">${report.reportType === "domain" ? "落域" : "语音"}</span>
        <strong>${escapeHtml(report.title)}</strong>
        <div class="subline">${escapeHtml(report.generatedAtText || report.generatedAt)} · ${report.summary?.total || 0} 条 · 通过率 ${
        report.summary?.passRateText || "--"
      } · 失败 ${report.summary?.fail || 0}</div>
        <div class="button-row">
          <a class="ghost-button" href="${escapeHtml(report.htmlPath || "#")}" target="_blank">打开页面</a>
          <a class="ghost-button" href="${escapeHtml(report.csvPath || "#")}" download>下载 CSV</a>
          <a class="ghost-button" href="${escapeHtml(report.jsonPath || "#")}" download>下载 JSON</a>
          <a class="ghost-button" href="${escapeHtml(report.markdownPath || "#")}" download>下载 MD</a>
        </div>
      </article>`
    )
    .join("");
}

async function loadSelectedReport(reportId) {
  const report = state.reportHistory.find((item) => item.id === reportId);
  if (!report?.jsonPath) return;
  const response = await fetch(report.jsonPath, { cache: "no-store" });
  state.selectedReportData = await response.json();
  renderReport();
}

function exportCsv(rows, filename) {
  const headers = ["id", "text", "category", "expectedDomain", "actualDomain", "mode", "env", "priority", "pass", "latency", "reason", "asr", "intent", "slots"];
  const csv = [headers.join(",")]
    .concat(
      rows.map((row) =>
        headers
          .map((key) => `"${String(row[key] ?? "").replaceAll('"', '""')}"`)
          .join(",")
      )
    )
    .join("\n");
  const blob = new Blob(["\uFEFF" + csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function bindEvents() {
  document.querySelectorAll(".nav-item").forEach((button) => button.addEventListener("click", () => switchView(button.dataset.view)));
  document.querySelectorAll(".corpus-multi-field > legend").forEach((legend) => {
    legend.addEventListener("click", () => {
      legend.closest(".corpus-multi-field")?.classList.toggle("open");
    });
  });
  el("export-results").addEventListener("click", () => exportCsv(state.results, "voice-test-results.csv"));
  el("reset-filters").addEventListener("click", () => {
    Object.values(state.corpusFilters).forEach((value) => value instanceof Set && value.clear());
    el("filter-search").value = "";
    state.page = 1;
    renderAllCorpusFilterOptions();
    renderCorpus();
  });
  el("filter-search").addEventListener("input", () => {
    state.page = 1;
    renderCorpus();
  });
  document.querySelectorAll("[data-corpus-filter-all]").forEach((button) =>
    button.addEventListener("click", () => {
      const key = button.dataset.corpusFilterAll;
      const config = {
        categories: [fields.category, state.corpusFilters.categories],
        envs: [fields.env, state.corpusFilters.envs],
        positions: [fields.position, state.corpusFilters.positions],
        priorities: [null, state.corpusFilters.priorities, ["P0", "P1", "P2"]],
        difficulties: [fields.difficulty, state.corpusFilters.difficulties],
        blinds: [fields.blind, state.corpusFilters.blinds],
      }[key];
      if (!config) return;
      const values = config[2] || unique(source.utterances, config[0]);
      values.forEach((value) => config[1].add(value));
      renderAllCorpusFilterOptions();
      renderCorpus();
    })
  );
  document.querySelectorAll("[data-corpus-filter-clear]").forEach((button) =>
    button.addEventListener("click", () => {
      const map = { categories: "categories", envs: "envs", positions: "positions", priorities: "priorities", difficulties: "difficulties", blinds: "blinds" };
      state.corpusFilters[map[button.dataset.corpusFilterClear]]?.clear();
      renderAllCorpusFilterOptions();
      renderCorpus();
    })
  );
  el("filter-group-select-all").addEventListener("click", () => {
    unique(source.utterances, fields.group).forEach((value) => state.corpusFilters.groups.add(value));
    renderAllCorpusFilterOptions();
    renderCorpus();
  });
  el("filter-group-clear").addEventListener("click", () => {
    state.corpusFilters.groups.clear();
    renderAllCorpusFilterOptions();
    renderCorpus();
  });
  document.body.addEventListener("change", (event) => {
    const target = event.target;
    if (target.dataset.filterList) {
      const map = {
        "filter-category-list": state.corpusFilters.categories,
        "filter-group-list": state.corpusFilters.groups,
        "filter-env-list": state.corpusFilters.envs,
        "filter-position-list": state.corpusFilters.positions,
        "filter-priority-list": state.corpusFilters.priorities,
        "filter-difficulty-list": state.corpusFilters.difficulties,
        "filter-blind-list": state.corpusFilters.blinds,
        "real-filter-category-list": state.realAudioFilters.categories,
        "real-filter-group-list": state.realAudioFilters.groups,
        "real-filter-env-list": state.realAudioFilters.envs,
        "real-filter-position-list": state.realAudioFilters.positions,
        "real-filter-priority-list": state.realAudioFilters.priorities,
        "real-filter-difficulty-list": state.realAudioFilters.difficulties,
        "real-filter-blind-list": state.realAudioFilters.blinds,
      };
      const set = map[target.dataset.filterList];
      target.checked ? set.add(target.value) : set.delete(target.value);
      if (target.dataset.filterList.startsWith("real-")) {
        state.realAudioPage = 1;
        updateRealAudioFilterLegends();
        renderRealAudioCases();
      } else {
        state.page = 1;
        updateCorpusFilterLegends();
        renderCorpus();
      }
    }
    if (target.dataset.rowId) {
      target.checked ? state.selectedIds.add(target.dataset.rowId) : state.selectedIds.delete(target.dataset.rowId);
      renderCorpus();
      renderOverview();
    }
    if (target.dataset.audioUtteranceId) {
      target.checked ? state.selectedAudioUtteranceIds.add(target.dataset.audioUtteranceId) : state.selectedAudioUtteranceIds.delete(target.dataset.audioUtteranceId);
      renderAudio();
    }
    if (target.dataset.realAudioId) {
      target.checked ? state.selectedRealAudioIds.add(target.dataset.realAudioId) : state.selectedRealAudioIds.delete(target.dataset.realAudioId);
      renderRealAudioCases();
    }
    if (target.dataset.domainId) {
      target.checked ? state.selectedDomainIds.add(target.dataset.domainId) : state.selectedDomainIds.delete(target.dataset.domainId);
      renderDomain();
    }
    if (target.dataset.domainModule) {
      target.checked ? state.selectedDomainModules.add(target.dataset.domainModule) : state.selectedDomainModules.delete(target.dataset.domainModule);
      state.domainPage = 1;
      updateDomainSceneOptions();
      renderDomain();
    }
  });
  el("toggle-page").addEventListener("change", (event) => {
    currentCorpusPage().pageRows.forEach((row) => (event.target.checked ? state.selectedIds.add(row[fields.id]) : state.selectedIds.delete(row[fields.id])));
    renderCorpus();
  });
  el("corpus-table").addEventListener("click", (event) => {
    const playId = event.target.dataset.playCorpusId;
    if (!playId) return;
    playCorpusAudio(byId.get(playId));
  });
  el("select-filtered").addEventListener("click", () => {
    filteredCorpusRows().forEach((row) => state.selectedIds.add(row[fields.id]));
    renderCorpus();
    renderOverview();
  });
  el("clear-corpus-selection").addEventListener("click", () => {
    state.selectedIds.clear();
    renderCorpus();
    renderOverview();
  });
  el("run-corpus-real").addEventListener("click", runSelectedCorpusOnVehicle);
  el("prev-page").addEventListener("click", () => {
    state.page = Math.max(1, state.page - 1);
    renderCorpus();
  });
  el("next-page").addEventListener("click", () => {
    state.page += 1;
    renderCorpus();
  });
  ["audio-search", "audio-kind", "audio-category", "audio-env-filter"].forEach((id) => el(id)?.addEventListener("input", renderAudio));
  ["audio-kind", "audio-category", "audio-env-filter"].forEach((id) => el(id)?.addEventListener("change", renderAudio));
  el("audio-select-filtered").addEventListener("click", () => {
    filteredAudioRows().forEach((row) => state.selectedAudioUtteranceIds.add(row[fields.id]));
    renderAudio();
  });
  el("audio-clear-selected").addEventListener("click", () => {
    state.selectedAudioUtteranceIds.clear();
    renderAudio();
  });
  el("audio-add-selected").addEventListener("click", () => {
    const rows = [...state.selectedAudioUtteranceIds].map((id) => byId.get(id)).filter(Boolean);
    rows.filter((row) => !isWakeUtterance(row)).forEach((row) => state.selectedRealAudioIds.add(row[fields.id]));
    switchView("vehicle");
    runRealVoiceRows(rows);
  });
  el("audio-list").addEventListener("click", (event) => {
    const speakId = event.target.dataset.speakCorpusId;
    if (speakId) {
      const row = byId.get(speakId);
      if (row && window.speechSynthesis) {
        window.speechSynthesis.cancel();
        const utterance = new SpeechSynthesisUtterance(row[fields.text]);
        utterance.lang = "zh-CN";
        utterance.rate = 0.95;
        window.speechSynthesis.speak(utterance);
      }
    }
    const viewId = event.target.dataset.viewCorpusId;
    if (viewId) {
      el("filter-search").value = viewId;
      switchView("corpus");
      renderCorpus();
    }
    const runId = event.target.dataset.addAudioPlan;
    if (runId) {
      const row = byId.get(runId);
      state.selectedRealAudioIds.add(runId);
      switchView("vehicle");
      runRealVoiceRows([row]);
    }
  });
  el("preview-tts").addEventListener("click", () => {
    const id = [...state.selectedAudioUtteranceIds][0] || filteredAudioRows()[0]?.[fields.id];
    const row = byId.get(id);
    if (!row || !window.speechSynthesis) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(row[fields.text]);
    utterance.lang = "zh-CN";
    window.speechSynthesis.speak(utterance);
  });
  el("domain-select-all-modules").addEventListener("click", () => {
    unique(domainRows(), "expectedDomain").forEach((module) => state.selectedDomainModules.add(module));
    updateDomainSceneOptions();
    renderDomainModuleOptions();
    renderDomain();
  });
  el("domain-clear-modules").addEventListener("click", () => {
    state.selectedDomainModules.clear();
    state.selectedDomainIds.clear();
    state.domainPage = 1;
    updateDomainSceneOptions();
    renderDomainModuleOptions();
    renderDomain();
  });
  ["domain-search", "domain-scene", "domain-page-size"].forEach((id) =>
    el(id)?.addEventListener("input", () => {
      state.domainPage = 1;
      state.domainPageSize = Number(el("domain-page-size").value) || 20;
      renderDomain();
    })
  );
  ["domain-scene", "domain-page-size"].forEach((id) =>
    el(id)?.addEventListener("change", () => {
      state.domainPage = 1;
      state.domainPageSize = Number(el("domain-page-size").value) || 20;
      renderDomain();
    })
  );
  el("domain-select-page").addEventListener("click", () => {
    currentDomainPageRows().pageRows.forEach((row) => state.selectedDomainIds.add(row.id));
    renderDomain();
  });
  el("domain-select-filtered").addEventListener("click", () => {
    filteredDomainRows().forEach((row) => state.selectedDomainIds.add(row.id));
    renderDomain();
  });
  el("domain-clear-selected").addEventListener("click", () => {
    state.selectedDomainIds.clear();
    renderDomain();
  });
  el("domain-run-selected").addEventListener("click", runDomainTests);
  el("domain-prev-page").addEventListener("click", () => {
    state.domainPage = Math.max(1, state.domainPage - 1);
    renderDomain();
  });
  el("domain-next-page").addEventListener("click", () => {
    state.domainPage += 1;
    renderDomain();
  });
  el("domain-page-numbers").addEventListener("click", (event) => {
    if (!event.target.dataset.domainPage) return;
    state.domainPage = Number(event.target.dataset.domainPage);
    renderDomain();
  });
  el("domain-results").addEventListener("click", async (event) => {
    const index = event.target.dataset.copyDomainResponse;
    if (index === undefined) return;
    await navigator.clipboard.writeText(JSON.stringify(state.domainResults[Number(index)]?.rawResponse || {}, null, 2));
  });
  el("refresh-adb-devices").addEventListener("click", loadAdbDevices);
  el("real-device-select").addEventListener("change", renderAdbDevices);
  el("real-audio-search").addEventListener("input", () => {
    state.realAudioPage = 1;
    renderRealAudioCases();
  });
  document.querySelectorAll("[data-real-audio-filter-all]").forEach((button) =>
    button.addEventListener("click", () => {
      const key = button.dataset.realAudioFilterAll;
      const config = {
        categories: [fields.category, state.realAudioFilters.categories],
        envs: [fields.env, state.realAudioFilters.envs],
        positions: [fields.position, state.realAudioFilters.positions],
        priorities: [null, state.realAudioFilters.priorities, ["P0", "P1", "P2"]],
        difficulties: [fields.difficulty, state.realAudioFilters.difficulties],
        blinds: [fields.blind, state.realAudioFilters.blinds],
      }[key];
      if (!config) return;
      const values = config[2] || unique(source.utterances, config[0]);
      values.forEach((value) => config[1].add(value));
      state.realAudioPage = 1;
      renderRealAudioFilterOptions();
      renderRealAudioCases();
    })
  );
  document.querySelectorAll("[data-real-audio-filter-clear]").forEach((button) =>
    button.addEventListener("click", () => {
      const map = { categories: "categories", envs: "envs", positions: "positions", priorities: "priorities", difficulties: "difficulties", blinds: "blinds" };
      state.realAudioFilters[map[button.dataset.realAudioFilterClear]]?.clear();
      state.realAudioPage = 1;
      renderRealAudioFilterOptions();
      renderRealAudioCases();
    })
  );
  el("real-filter-group-select-all").addEventListener("click", () => {
    unique(source.utterances, fields.group).forEach((value) => state.realAudioFilters.groups.add(value));
    state.realAudioPage = 1;
    renderRealAudioFilterOptions();
    renderRealAudioCases();
  });
  el("real-filter-group-clear").addEventListener("click", () => {
    state.realAudioFilters.groups.clear();
    state.realAudioPage = 1;
    renderRealAudioFilterOptions();
    renderRealAudioCases();
  });
  el("real-audio-page-size").addEventListener("change", () => {
    state.realAudioPageSize = Number(el("real-audio-page-size").value) || 20;
    state.realAudioPage = 1;
    renderRealAudioCases();
  });
  el("real-audio-select-page").addEventListener("click", () => {
    currentRealAudioPageRows().pageRows.forEach((row) => state.selectedRealAudioIds.add(row[fields.id]));
    renderRealAudioCases();
  });
  el("real-audio-select-filtered").addEventListener("click", () => {
    state.selectedRealAudioIds.clear();
    realAudioRows().forEach((row) => state.selectedRealAudioIds.add(row[fields.id]));
    renderRealAudioCases();
  });
  el("real-audio-clear").addEventListener("click", () => {
    state.selectedRealAudioIds.clear();
    renderRealAudioCases();
  });
  el("real-audio-prev").addEventListener("click", () => {
    state.realAudioPage = Math.max(1, state.realAudioPage - 1);
    renderRealAudioCases();
  });
  el("real-audio-next").addEventListener("click", () => {
    state.realAudioPage += 1;
    renderRealAudioCases();
  });
  el("run-real-plan").addEventListener("click", () => runRealVoiceRows(selectedRealAudioRowsInCurrentResult()));
  el("stop-real-run").addEventListener("click", () => {
    state.realVoiceRunning = false;
    appendRealVoiceLog("收到停止指令。");
  });
  el("add-device").addEventListener("click", () => {
    const name = el("device-name-input").value.trim();
    if (!name) return alert("请填写设备名称。");
    state.devices.push({
      id: `device-${Date.now()}`,
      name,
      type: el("device-type-input").value,
      version: el("device-version-input").value.trim(),
      adbSerial: el("real-device-select").value || "",
    });
    saveState();
    renderDevices();
  });
  el("device-list").addEventListener("click", (event) => {
    const id = event.target.dataset.deleteDevice;
    if (!id) return;
    state.devices = state.devices.filter((device) => device.id !== id);
    saveState();
    renderDevices();
  });
  el("refresh-reports").addEventListener("click", loadReportHistory);
  el("save-report").addEventListener("click", () => saveReport(buildReportPayload(state.results, "手动保存-语音报告-", "voice")));
  el("export-report").addEventListener("click", () => exportCsv(filteredReportResults((state.selectedReportData?.results || state.results)), "report-results.csv"));
  ["report-filter-result", "report-filter-category", "report-filter-mode", "report-filter-priority"].forEach((id) =>
    el(id).addEventListener("change", (event) => {
      const map = {
        "report-filter-result": "result",
        "report-filter-category": "category",
        "report-filter-mode": "mode",
        "report-filter-priority": "priority",
      };
      state.reportFilters[map[id]] = event.target.value;
      renderReport();
    })
  );
  el("report-filter-search").addEventListener("input", (event) => {
    state.reportFilters.q = event.target.value;
    renderReport();
  });
  el("report-filter-reset").addEventListener("click", () => {
    state.reportFilters = { result: "", q: "", category: "", mode: "", priority: "" };
    renderReport();
  });
  el("report-history-list").addEventListener("click", (event) => {
    const item = event.target.closest("[data-report-id]");
    if (item && !event.target.closest("a")) loadSelectedReport(item.dataset.reportId);
  });
}

function init() {
  renderAllCorpusFilterOptions();
  document.querySelector(".corpus-multi-field")?.classList.add("open");
  setOptions("audio-kind", ["__with_audio", "__without_audio", ...unique(generatedAudioAssets, "kind")]);
  el("audio-kind").options[0].textContent = "全部语料";
  [...el("audio-kind").options].forEach((option) => {
    if (option.value === "__with_audio") option.textContent = "已有生成音频";
    if (option.value === "__without_audio") option.textContent = "未生成音频";
  });
  setOptions("audio-category", unique(source.utterances, fields.category));
  setOptions("audio-env-filter", unique(source.utterances, fields.env));
  renderRealAudioFilterOptions();
  if (!state.selectedDomainModules.size) {
    unique(domainRows(), "expectedDomain").forEach((module) => state.selectedDomainModules.add(module));
  }
  renderDomainModuleOptions();
  updateDomainSceneOptions();
  bindEvents();
  const requestedView = new URLSearchParams(window.location.search).get("view") || "overview";
  const allowedViews = new Set(["overview", "corpus", "domain", "vehicle", "report"]);
  switchView(allowedViews.has(requestedView) ? requestedView : "overview");
  loadReportHistory();
  loadAdbDevices();
}

init();
