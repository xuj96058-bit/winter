/* Early Winter local workspace. User and research content is rendered as text. */
"use strict";

const main = document.getElementById("main");
const dialog = document.getElementById("dialog");
const state = { token: "", maxUploadBytes: 20 * 1024 * 1024, sources: [], memories: [], experiments: null, route: 0, dialogFocus: null };
const labels = { sources: "知識庫", memories: "記憶追溯", experiments: "回撤反查" };
const fieldLabels = {
  situation: "情境", hypothesis: "假設", action: "建議研究方向", exceptions: "例外與限制", source_quote: "原文引句",
  date: "日期", session: "交易日", timestamp: "時間", symbol: "標的", ticker: "標的", code: "標的", equity: "淨值", nav: "淨值",
  cash: "現金", exposure: "實際曝險", gross_exposure: "總曝險", actual_exposure: "實際曝險", drawdown: "回撤",
  shares: "股數", quantity: "數量", qty: "數量", price: "價格", close: "收盤價", value: "市值", market_value: "市值",
  weight: "權重", w: "持倉權重", multiplier: "曝險倍率", reason: "決策原因", side: "方向", action_type: "交易動作", fees: "費用",
  fee: "費用", commission: "佣金", signal_date: "訊號日期", fill_date: "成交日期", status: "狀態", policy: "政策",
  candidate_id: "候選版本", strategy: "策略", strategy_version: "策略版本", decision_date: "決策日期",
  benchmark_close: "基準收盤", target_exposure: "目標曝險", target_multiplier: "目標倍率", note: "備註",
  phase: "階段", fold_id: "驗證分段", actual_gross: "實際總曝險", target_gross: "目標總曝險", cost: "交易成本",
  signed_notional: "成交金額（含方向）", signal_candidate_id: "訊號候選版本", time_et: "美東時間",
  scheduled_review: "例行調倉日", training_cutoff: "訓練截止日", combination_score: "組合分數",
  version: "保存的策略版本", candidate_ids: "完整保存區間的候選版本", parameters: "保存的參數",
  artifact_id: "結果識別", protocol_sha256: "研究協議雜湊", strategy_signature: "策略簽章", fingerprint: "封存指紋",
  source: "版本來源", is_current_code_version: "是否為目前程式版本"
};
const numericColumns = new Set(["equity", "nav", "cash", "exposure", "gross_exposure", "actual_exposure", "drawdown", "shares", "quantity", "qty", "price", "close", "value", "market_value", "weight", "w", "multiplier", "fees", "fee", "commission", "benchmark_close", "target_exposure", "target_multiplier", "actual_gross", "target_gross", "cost", "signed_notional", "combination_score", "requested_quantity", "planned_notional", "reserved_budget"]);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else if (key in node && !key.startsWith("aria") && key !== "role") node[key] = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}
function button(text, onClick, variant = "", attrs = {}) {
  return el("button", { type: "button", class: "button " + variant, onclick: onClick, ...attrs }, text);
}
function link(text, area, id, className = "") {
  return el("a", { href: "#" + area + (id === undefined ? "" : "/" + encodeURIComponent(id)), class: className }, text);
}
function badge(text, variant = "") { return el("span", { class: "badge " + variant }, text); }
function notice(text, variant = "") { return el("div", { class: "notice " + variant }, text); }
function panel(title, content, action = null, description = "") {
  return el("section", { class: "panel" }, el("div", { class: "panel-heading" }, el("div", {}, el("h2", {}, title), description ? el("p", {}, description) : null), action), content);
}
function empty(title, message, action = null) {
  return el("div", { class: "empty-state" }, el("div", { class: "empty-symbol", "aria-hidden": "true" }, "◇"), el("h2", {}, title), el("p", {}, message), action);
}
function loading(text = "正在載入…") { return el("div", { class: "loading", role: "status" }, el("span", { class: "spinner", "aria-hidden": "true" }), text); }
function paginated(items, render, options = {}) {
  const size = options.size || 20;
  let page = Math.min(Math.max(0, options.initialPage || 0), Math.max(0, Math.ceil(items.length / size) - 1));
  const container = el("div", { class: options.className || "" });
  const rows = el("div", { class: options.rowsClass || "" });
  const pagination = el("div", { class: "pagination" });
  function paint() {
    rows.replaceChildren(...items.slice(page * size, (page + 1) * size).map((item, index) => render(item, page * size + index)));
    if (items.length <= size) { pagination.replaceChildren(); return; }
    const pages = Math.ceil(items.length / size);
    const select = el("select", { "aria-label": "選擇頁碼", onchange: event => { page = Number(event.target.value); paint(); } }, Array.from({ length: pages }, (_, index) => el("option", { value: index, selected: index === page }, "第 " + (index + 1) + " / " + pages + " 頁")));
    pagination.replaceChildren(button("← 上一頁", () => { page--; paint(); }, "small", { disabled: page === 0 }), select, button("下一頁 →", () => { page++; paint(); }, "small", { disabled: page >= pages - 1 }));
  }
  container.append(rows, pagination); paint(); return container;
}
function header(title, subtitle, action = null, eyebrow = "RESEARCH WORKSPACE") {
  return el("div", { class: "page-header" }, el("div", {}, el("div", { class: "eyebrow" }, eyebrow), el("h1", { tabindex: "-1" }, title), el("p", { class: "subtitle" }, subtitle)), action ? el("div", { class: "actions" }, action) : null);
}
function textOf(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value);
}
function parsed(value) {
  if (typeof value !== "string") return value;
  try { return JSON.parse(value); } catch (_) { return value; }
}
function dateText(value) {
  if (!value) return "未記錄日期";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? String(value) : date.toLocaleDateString("zh-Hant", { year: "numeric", month: "2-digit", day: "2-digit" });
}
function number(value, maximumFractionDigits = 2) {
  return value === null || value === undefined || !Number.isFinite(Number(value)) ? "—" : Number(value).toLocaleString("zh-Hant", { maximumFractionDigits });
}
function percent(value) { return value === null || value === undefined ? "—" : number(Number(value) * 100) + "%"; }
function truncate(text, length = 160) { text = textOf(text); return text.length > length ? text.slice(0, length) + "…" : text; }
function isDeleted(item) { return Boolean(item && (item.deleted_at || ["deleted", "revoked", "withdrawn", "invalidated"].includes(item.status))); }
function statusBadge(item) {
  const status = item.status;
  if (isDeleted(item)) return badge("來源已刪除", "red");
  if (["failed", "error", "cleanup_failed"].includes(status)) return badge("處理失敗", "red");
  if (["deleting", "pending", "processing", "parsing"].includes(status)) return badge(status === "deleting" ? "刪除中" : "處理中", "amber");
  return badge("可使用", "green");
}
function memoryText(memory) {
  const body = parsed(memory.body || memory.card || {});
  return (body && (body.hypothesis || body.source_quote || body.situation)) || memory.text || memory.raw || (typeof body === "string" ? body : "") || "尚無可顯示的內容";
}
function locatorText(value) {
  if (!value) return "原文段落";
  if (typeof value === "string") return value;
  return value.label || value.title || [value.chapter && "章節 " + value.chapter, value.page && "第 " + value.page + " 頁", value.paragraph && "段落 " + value.paragraph].filter(Boolean).join(" · ") || textOf(value);
}
function notify(message, error = false) {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.classList.toggle("error", error);
  toast.hidden = false;
  clearTimeout(notify.timer);
  notify.timer = setTimeout(() => { toast.hidden = true; }, 6000);
}
async function api(path, options = {}) {
  const headers = { Accept: "application/json", ...options.headers };
  if (options.method && options.method !== "GET") { headers["X-EW-CSRF"] = state.token; headers["Content-Type"] = "application/json"; }
  let response;
  try { response = await fetch(path, { cache: "no-store", credentials: "same-origin", ...options, headers }); }
  catch (_) { throw new Error("無法連線至本機工作台，請確認服務仍在執行。尚未確認操作是否完成時，請先重新整理查看狀態。"); }
  let result;
  try { result = await response.json(); } catch (_) { throw new Error("伺服器沒有傳回有效資料，請重新整理後再試。"); }
  if (!response.ok) throw new Error(result.message || result.error || "操作失敗（" + response.status + "）");
  return result;
}
function errorBox(error, retry = route) {
  return el("div", { class: "error-box", role: "alert" }, el("h2", {}, "暫時無法完成"), el("p", {}, error.message || String(error)), button("重新載入", retry, "small"));
}
async function refreshCounts() {
  try {
    const [sources, memories] = await Promise.all([api("/api/sources"), api("/api/memories")]);
    state.sources = sources.sources || [];
    state.memories = memories.memories || [];
    document.getElementById("source-count").textContent = state.sources.filter(item => !isDeleted(item)).length;
    document.getElementById("memory-count").textContent = state.memories.filter(item => !isDeleted(item)).length;
  } catch (_) { /* The visible route displays the actionable error. */ }
}
async function experiments() {
  if (!state.experiments) state.experiments = (await api("/api/experiments")).experiments || [];
  return state.experiments;
}

function sourceCard(source) {
  const isExperience = source.kind === "experience";
  const type = isExperience ? "NOTE" : (source.format || source.file_type || (source.filename || "").split(".").pop() || "BOOK").toUpperCase();
  return el("article", { class: "source-card" },
    el("div", { class: "card-top" }, el("span", { class: "document-icon" + (isExperience ? " experience" : ""), "aria-hidden": "true" }, type.slice(0, 5)), statusBadge(source)),
    el("h3", {}, link(source.title || "未命名來源", "sources", source.id)),
    el("p", { class: "card-summary" }, isExperience ? "個人經驗" : "書籍與文件"),
    el("div", { class: "card-meta" }, number(source.section_count || 0, 0) + " 個原文段落 · " + number(source.memory_count || 0, 0) + " 條記憶"),
    el("div", { class: "card-bottom" }, el("span", { class: "muted small" }, dateText(source.created_at || source.created)), link("查看來源 →", "sources", source.id)));
}
function memoryCard(memory) {
  const deleted = isDeleted(memory);
  return el("article", { class: "memory-card" },
    el("div", { class: "memory-card-top" }, el("span", { class: "memory-id" }, "MEMORY · " + memory.id), deleted ? badge("來源已刪除", "red") : badge(memory.card_id ? (memory.approved ? "已確認摘要" : "待確認摘要") : memory.type === "hypothesis" || memory.kind === "hypothesis" ? "待驗證假設" : "原文記憶", "blue")),
    el("p", { class: "memory-preview" }, deleted ? "相關內容已隨來源刪除。" : truncate(memoryText(memory), 190)),
    el("div", { class: "memory-card-bottom" }, el("span", {}, memory.source_title || locatorText(memory.locator)), link("追溯記憶 →", "memories", memory.id)));
}

async function sourcesPage() {
  const result = await api("/api/sources");
  state.sources = result.sources || [];
  const grid = el("div", { class: "cards-grid" });
  const search = el("input", { type: "search", class: "search", placeholder: "搜尋書名或經驗…", "aria-label": "搜尋知識來源" });
  const showDeleted = el("input", { type: "checkbox" });
  const count = el("span", { class: "section-count" });
  function filter() {
    const query = search.value.trim().toLocaleLowerCase();
    const items = state.sources.filter(source => (showDeleted.checked || !isDeleted(source)) && (source.title || "").toLocaleLowerCase().includes(query));
    count.textContent = items.length + " 項";
    grid.className = items.length ? "cards-grid" : "";
    grid.replaceChildren(...(items.length ? items.map(sourceCard) : [empty(query || showDeleted.checked ? "沒有符合的知識" : "從你的第一份知識開始", query ? "試試其他書名，或清除搜尋條件。" : "加入一本書、一段書摘或你的交易經驗。系統會保留原文位置，建立可追溯的原文記憶。", !query ? button("＋ 新增知識", showAddDialog, "primary") : null)]));
  }
  search.addEventListener("input", filter); showDeleted.addEventListener("change", filter); filter();
  return el("div", {}, header("知識庫", "管理書籍與經驗，追蹤它們如何成為記憶和研究依據。", button("＋ 新增知識", showAddDialog, "primary"), "KNOWLEDGE LIBRARY"),
    el("div", { class: "intro-strip" }, el("span", { class: "intro-icon", "aria-hidden": "true" }, "↗"), el("div", {}, el("h3", {}, "從一段原文，走到可檢查的研究依據。"), el("p", {}, "來源、記憶與實驗各自保留關聯；刪除來源時同步清理相關記憶。")), badge("來源可追溯", "green")),
    el("div", { class: "toolbar" }, el("div", { class: "toolbar-left" }, el("h2", {}, "全部來源", count), search), el("label", { class: "check-label" }, showDeleted, "顯示已刪除來源")), grid);
}
function experimentLinks(items) {
  if (!items || !items.length) return el("p", { class: "muted small" }, "尚未關聯實驗。後續回測證據可從記憶詳情加入。所有事後關聯會獨立標示。");
  return el("div", {}, items.map(item => {
    const id = typeof item === "string" ? item : item.experiment_id || item.id;
    return el("div", { class: "source-reference" }, el("span", { class: "badge blue" }, "實驗"), el("div", {}, link(item.label || item.title || id, "experiments", id), el("p", {}, item.relationship === "used_in" || item.reference_type === "used_in" ? "研究時引用" : "事後關聯證據")));
  }));
}
async function sourcePage(id, focusMemory = null) {
  const detail = await api("/api/sources/" + encodeURIComponent(id));
  const source = detail.source;
  const deleted = isDeleted(source);
  const sectionItems = detail.sections || [];
  const matchedIndex = sectionItems.findIndex(section => String(section.note_id) === String(focusMemory));
  const focusIndex = Math.max(0, matchedIndex);
  const sections = sectionItems.length ? paginated(sectionItems, (section, index) => el("details", { class: "section-block" + (matchedIndex >= 0 && index === matchedIndex ? " source-highlight" : ""), open: index === focusIndex }, el("summary", {}, locatorText(section.locator || section.label || section.title || "段落 " + (index + 1))), el("p", { class: "source-text" }, section.text || section.raw || section.content || "")), { initialPage: Math.floor(focusIndex / 20) }) : el("p", { class: "muted small" }, deleted ? "原檔與解析內容已刪除。" : "尚無可顯示的原文段落。");
  const memories = detail.memories || [];
  return el("div", {}, link("← 返回知識庫", "sources", undefined, "back-link"), header(source.title || "已刪除的來源", deleted ? "保留來源識別與歷史關聯，原文及相關記憶已移除。" : "查看原文位置、相關記憶與研究證據。", !deleted ? button("刪除來源", () => showDeleteDialog(source), "danger") : statusBadge(source), "SOURCE DETAIL"),
    deleted ? notice("此來源已刪除。agent 後續研究不再取得相關內容；既有實驗的數值結果仍可查看。", "deleted") : null,
    (source.warnings || []).map(warning => notice(textOf(warning), "warning")),
    el("div", { class: "two-columns" }, panel("原文", sections, badge(sectionItems.length + " 個段落"), (source.kind === "experience" ? "個人經驗" : "書籍／文件") + " · 加入於 " + dateText(source.created_at || source.created)), el("div", {}, panel("相關記憶", memories.length ? paginated(memories, memoryCard, { rowsClass: "memory-list", size: 10 }) : el("p", { class: "muted small" }, deleted ? "相關記憶已刪除。" : "尚無相關記憶。"), badge(memories.length + " 條")), panel("相關實驗", experimentLinks(detail.experiments)))));
}
async function memoriesPage() {
  const result = await api("/api/memories");
  const items = result.memories || [];
  state.memories = items;
  const list = el("div", { class: "memory-list" });
  const search = el("input", { type: "search", class: "search", placeholder: "搜尋記憶內容…", "aria-label": "搜尋記憶內容" });
  const count = el("span", { class: "section-count" });
  function filter() {
    const query = search.value.trim().toLocaleLowerCase();
    const visible = items.filter(item => !isDeleted(item) && (memoryText(item) + " " + (item.source_title || "")).toLocaleLowerCase().includes(query));
    count.textContent = visible.length + " 條";
    list.replaceChildren(...(visible.length ? [paginated(visible, memoryCard, { rowsClass: "memory-list" })] : [empty(query ? "沒有符合的記憶" : "記憶會從知識開始累積", query ? "試試其他關鍵字。" : "新增書籍或經驗後，可在這裏查看原文記憶及來源。匯入內容本身不代表假設已獲驗證。", !query ? button("＋ 新增知識", showAddDialog, "primary") : null)]));
  }
  search.addEventListener("input", filter); filter();
  return el("div", {}, header("記憶追溯", "追到原文、查看關聯實驗，理解每條記憶目前有哪些證據。", null, "MEMORY & PROVENANCE"), el("div", { class: "toolbar" }, el("h2", {}, "可用記憶", count), search), list);
}
function sourceReferences(sources, memory = null) {
  if (!sources || !sources.length) return el("p", { class: "muted small" }, "此紀錄尚未提供可追溯的原文來源。");
  return el("div", {}, sources.map(source => el("div", { class: "source-reference" }, el("span", { class: "document-icon", "aria-hidden": "true" }, "SRC"), el("div", {}, el("a", { href: "#sources/" + encodeURIComponent(source.id || source.source_id) + (memory ? "?memory=" + encodeURIComponent(memory.id) : "") }, source.title || "已刪除的來源"), el("p", {}, isDeleted(source) ? "來源已刪除" : locatorText(source.locator || memory?.locator)), isDeleted(source) ? badge("已刪除", "red") : null))));
}
function evidenceList(evidence, historical = false) {
  if (!evidence || !evidence.length) return el("p", { class: "muted small" }, "尚未加入回測證據。");
  return el("div", {}, evidence.map(item => {
    const body = parsed(item.body) || item;
    const verdict = body.verdict || item.verdict;
    const memory = item.memory || body.memory;
    const deleted = isDeleted(item) || isDeleted(memory) || item.source_deleted || body.source_deleted || item.redacted;
    const name = { support: "支持", counter: "反例", inconclusive: "證據不足" }[verdict] || "研究證據";
    const experimentId = item.experiment_id || body.experiment_id;
    return el("article", { class: "evidence-item" }, el("div", { class: "evidence-top" }, badge(deleted ? "來源已刪除" : name, deleted ? "red" : verdict === "support" ? "green" : verdict === "counter" ? "amber" : ""), el("small", {}, historical ? "歷史研究證據" : "事後註記")),
      el("p", {}, deleted ? "相關記憶及說明已隨來源移除。實驗數值結果保留。" : body.summary || item.summary || "未提供證據說明。"),
      el("div", { class: "actions spaced" }, memory?.id !== undefined ? link("查看記憶 #" + memory.id + " →", "memories", memory.id) : item.note_id !== undefined ? link("查看記憶 #" + item.note_id + " →", "memories", item.note_id) : null, experimentId ? link("查看實驗 →", "experiments", experimentId) : null),
      memory?.sources?.length ? el("div", { class: "soft-divider" }, el("div", { class: "detail-label" }, "關聯記憶的原文來源"), sourceReferences(memory.sources, memory)) : null,
      item.created_at || item.created ? el("div", { class: "muted small spaced" }, dateText(item.created_at || item.created)) : null);
  }));
}
async function memoryPage(id) {
  const detail = await api("/api/memories/" + encodeURIComponent(id));
  const memory = detail.memory;
  const deleted = isDeleted(memory);
  const body = parsed(memory.body || memory.card || memory.text || memory.raw || "");
  const content = typeof body === "object" && body !== null ? el("dl", { class: "definition" }, Object.entries(body).map(([key, value]) => el("div", {}, el("dt", {}, fieldLabels[key] || key), el("dd", {}, textOf(value) || "尚未提供")))) : el("p", { class: "source-text" }, body);
  const parents = detail.parents || [];
  return el("div", {}, link("← 返回記憶列表", "memories", undefined, "back-link"), header("記憶 #" + memory.id, deleted ? "相關內容已刪除；歷史研究關係以刪除標記保留。" : "從來源到證據，查看這條記憶的完整脈絡。", deleted ? badge("來源已刪除", "red") : badge("研究知識 · 尚待驗證", "blue"), "MEMORY TRACE"),
    el("div", { class: "lineage" }, el("div", { class: "lineage-node" }, el("div", { class: "detail-label" }, "01 · 知識來源"), (detail.sources || []).length + " 個來源"), el("span", { class: "lineage-arrow", "aria-hidden": "true" }, "→"), el("div", { class: "lineage-node" }, el("div", { class: "detail-label" }, "02 · 記憶"), "#" + memory.id + (deleted ? " · 已移除" : " · 可追溯")), el("span", { class: "lineage-arrow", "aria-hidden": "true" }, "→"), el("div", { class: "lineage-node" }, el("div", { class: "detail-label" }, "03 · 實驗證據"), (detail.evidence || []).length + " 筆紀錄")),
    el("div", { class: "two-columns" }, el("div", {}, panel("記憶內容", deleted ? notice("此記憶的內容已隨來源刪除，後續研究不再使用。", "deleted") : content, null, memory.card_id ? (memory.approved ? "摘要已確認忠於原文；交易假設仍需證據驗證。" : "蒸餾摘要尚待確認，交易假設亦未獲驗證。") : memory.type === "hypothesis" || memory.kind === "hypothesis" ? "待驗證假設" : "匯入時保存的原文記憶；尚未經模型蒸餾。"), panel("證據與更新", evidenceList(detail.evidence), !deleted ? button("＋ 關聯回測證據", () => showEvidenceDialog(memory.id), "small") : null, "事後註記不代表該實驗當時使用了這條記憶。")),
      el("div", {}, panel("原文來源", sourceReferences(detail.sources, memory)), parents.length ? panel("上游記憶", el("div", { class: "memory-list" }, parents.map(parent => typeof parent === "object" ? memoryCard(parent) : link("記憶 #" + parent, "memories", parent)))) : null, panel("關聯實驗", experimentLinks(detail.experiments)))));
}

function metricValue(metrics, keys) {
  for (const key of keys) if (metrics && metrics[key] !== undefined && metrics[key] !== null) return metrics[key];
  return null;
}
function metricsStats(metrics, days) {
  const total = metricValue(metrics, ["total_return", "net_return", "cumulative_return", "total_return_net"]);
  const drawdown = metricValue(metrics, ["max_drawdown", "maximum_drawdown"]);
  const ending = metricValue(metrics, ["ending_equity", "final_equity"]);
  return el("div", { class: "stats" }, [["累計報酬", percent(total), "完整保存區間，可能包含暖機期"], ["最大回撤", percent(drawdown), "完整保存區間的前高回撤"], ["期末淨值", number(ending), "依保存的帳戶曲線"], ["交易日", number(days, 0), "保存的淨值觀察數"]].map(([title, value, note]) => el("div", { class: "stat" }, el("div", { class: "stat-label" }, title), el("div", { class: "stat-value" }, value), el("div", { class: "stat-note" }, note))));
}
async function experimentsPage() {
  const items = await experiments();
  const grid = el("div", { class: "experiment-grid" });
  const search = el("input", { type: "search", class: "search", placeholder: "搜尋策略或實驗…", "aria-label": "搜尋實驗" });
  const count = el("span", { class: "section-count" });
  function filter() {
    const query = search.value.trim().toLocaleLowerCase();
    const visible = items.filter(item => (item.label + " " + item.id + " " + textOf(item.strategy)).toLocaleLowerCase().includes(query));
    count.textContent = visible.length + " 組帳戶";
    grid.className = visible.length ? "experiment-grid" : "";
    grid.replaceChildren(...(visible.length ? visible.map(item => el("article", { class: "experiment-card" },
      el("div", { class: "eyebrow" }, "SAVED EXPERIMENT"), el("h3", {}, item.label || item.id), badge(item.has_holdings && item.has_decisions ? "可查持倉與決策" : item.has_decisions ? "可查決策紀錄" : "保存的淨值紀錄", "blue"),
      el("p", { class: "experiment-period" }, (item.period_start || "—") + " → " + (item.period_end || "—") + " · 完整保存區間"),
      el("div", { class: "experiment-metrics" }, el("div", {}, el("small", {}, "累計報酬"), el("strong", {}, percent(metricValue(item.metrics, ["total_return", "net_return", "cumulative_return"])))), el("div", {}, el("small", {}, "最大回撤"), el("strong", {}, percent(metricValue(item.metrics, ["max_drawdown", "maximum_drawdown"]))))), link("打開回撤反查 →", "experiments", item.id))) : [empty("沒有找到回測紀錄", query ? "試試其他實驗名稱。" : "工作台會讀取專案 runs 與 research_history 中可辨識的回測帳戶，不會建立虛構結果。") ]));
  }
  search.addEventListener("input", filter); filter();
  return el("div", {}, header("回撤反查", "選取一段回撤，追查當時的持倉、交易決策、策略版本與研究依據。", null, "DRAWDOWN EXPLORER"),
    el("div", { class: "toolbar" }, el("h2", {}, "已保存的實驗", count), search), grid);
}
function svgEl(tag, attrs = {}, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  if (text !== undefined) node.textContent = text;
  return node;
}
function normalizedCurve(rows) {
  let peak = 0;
  return (rows || []).map(row => {
    const equity = Number(row.equity ?? row.nav ?? row.net_value ?? row.value);
    peak = Math.max(peak, equity);
    return { ...row, date: String(row.date || row.session || "").slice(0, 10), equity, drawdown: row.drawdown === undefined || row.drawdown === null ? (peak > 0 ? equity / peak - 1 : 0) : Number(row.drawdown) };
  }).filter(row => row.date && Number.isFinite(row.equity) && Number.isFinite(row.drawdown));
}
function chart(curve, onSelect) {
  if (!curve.length) return empty("沒有可畫製的淨值曲線", "此實驗未提供有效的淨值觀察。");
  const width = 980, height = 320, left = 75, right = 24, top = 26, bottom = 198, ddTop = 239, ddBottom = 290;
  const min = Math.min(...curve.map(row => row.equity)), max = Math.max(...curve.map(row => row.equity));
  const range = max - min || Math.max(Math.abs(max) * .02, 1);
  const minimum = min - range * .09, maximum = max + range * .09;
  const ddMin = Math.min(-.01, ...curve.map(row => row.drawdown));
  const x = index => left + index / Math.max(1, curve.length - 1) * (width - left - right);
  const y = value => bottom - (value - minimum) / (maximum - minimum) * (bottom - top);
  const dy = value => ddTop + value / ddMin * (ddBottom - ddTop);
  const graph = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, tabindex: "0", role: "img", "aria-label": "淨值及回撤曲線。左右方向鍵選擇交易日，Enter 查看當日紀錄。" });
  graph.append(svgEl("title", {}, "淨值及回撤"), svgEl("desc", {}, curve[0].date + " 至 " + curve[curve.length - 1].date + "。可使用下方日期欄位查詢完整區間。"));
  for (let i = 0; i < 4; i++) {
    const v = minimum + (maximum - minimum) * i / 3;
    graph.append(svgEl("line", { x1: left, y1: y(v), x2: width - right, y2: y(v), stroke: "#e9eee6", "stroke-dasharray": "3 4" }), svgEl("text", { x: left - 12, y: y(v) + 4, "text-anchor": "end", fill: "#8d9d8e", "font-size": "10", "font-family": "inherit" }, number(v, 0)));
  }
  const path = curve.map((row, i) => (i ? "L" : "M") + x(i).toFixed(2) + " " + y(row.equity).toFixed(2)).join(" ");
  graph.append(svgEl("path", { d: path + ` L ${x(curve.length - 1)} ${bottom} L ${x(0)} ${bottom} Z`, fill: "#e9f2e9", opacity: ".6" }), svgEl("path", { d: path, fill: "none", stroke: "#467d66", "stroke-width": "2", "stroke-linejoin": "round" }));
  graph.append(svgEl("text", { x: left - 12, y: ddTop + 4, "text-anchor": "end", fill: "#a69882", "font-size": "10" }, "0%"), svgEl("text", { x: left - 12, y: ddBottom + 4, "text-anchor": "end", fill: "#a69882", "font-size": "10" }, percent(ddMin)), svgEl("line", { x1: left, x2: width - right, y1: ddTop, y2: ddTop, stroke: "#eee8dd" }));
  const ddPath = curve.map((row, i) => (i ? "L" : "M") + x(i).toFixed(2) + " " + dy(row.drawdown).toFixed(2)).join(" ");
  graph.append(svgEl("path", { d: ddPath + ` L ${x(curve.length - 1)} ${ddTop} L ${x(0)} ${ddTop} Z`, fill: "#efe6d7", opacity: ".85" }), svgEl("path", { d: ddPath, fill: "none", stroke: "#b3956c", "stroke-width": "1.25" }));
  [...new Set([0, Math.floor((curve.length - 1) / 2), curve.length - 1])].forEach(i => graph.append(svgEl("text", { x: x(i), y: 313, "text-anchor": i === 0 ? "start" : i === curve.length - 1 ? "end" : "middle", fill: "#8d9d8e", "font-size": "10", "font-family": "inherit" }, curve[i].date)));
  const crosshair = svgEl("line", { x1: left, x2: left, y1: top, y2: ddBottom, stroke: "#7d9c85", "stroke-width": "1", "stroke-dasharray": "3 3", opacity: "0" });
  const dot = svgEl("circle", { r: "3.5", fill: "#386d55", stroke: "white", "stroke-width": "1.5", opacity: "0" });
  graph.append(crosshair, dot);
  const readout = el("div", { class: "chart-readout", "aria-live": "off" }, "移動至曲線查看數值");
  let selected = curve.length - 1;
  function show(index) { selected = Math.max(0, Math.min(curve.length - 1, index)); const row = curve[selected]; crosshair.setAttribute("x1", x(selected)); crosshair.setAttribute("x2", x(selected)); crosshair.setAttribute("opacity", "1"); dot.setAttribute("cx", x(selected)); dot.setAttribute("cy", y(row.equity)); dot.setAttribute("opacity", "1"); readout.textContent = row.date + " · 淨值 " + number(row.equity) + " · 回撤 " + percent(row.drawdown); }
  function position(event) { const rect = graph.getBoundingClientRect(); const chartX = (event.clientX - rect.left) / rect.width * width; return Math.round((chartX - left) / (width - left - right) * (curve.length - 1)); }
  graph.addEventListener("pointermove", event => show(position(event)));
  graph.addEventListener("click", event => { show(position(event)); onSelect(curve[selected].date); });
  graph.addEventListener("keydown", event => { if (["ArrowLeft", "ArrowRight", "Home", "End", "Enter", " "].includes(event.key)) { event.preventDefault(); if (event.key === "ArrowLeft") show(selected - 1); else if (event.key === "ArrowRight") show(selected + 1); else if (event.key === "Home") show(0); else if (event.key === "End") show(curve.length - 1); else onSelect(curve[selected].date); } });
  return el("div", { class: "chart-wrap" }, readout, graph);
}
function dataTable(rows, kind) {
  if (!Array.isArray(rows) || !rows.length) return el("p", { class: "muted small" }, "此區間沒有可顯示的" + kind + "紀錄。");
  const columns = [...new Set(rows.slice(0, 200).flatMap(row => Object.keys(row)))];
  const preferred = ["date", "session", "signal_date", "symbol", "ticker", "code", "side", "quantity", "shares", "price", "market_value", "weight", "w", "multiplier", "reason"];
  columns.sort((a, b) => { const ai = preferred.indexOf(a), bi = preferred.indexOf(b); return (ai < 0 ? 100 : ai) - (bi < 0 ? 100 : bi); });
  const valueCell = (value, key) => {
    const original = textOf(value);
    const numericString = numericColumns.has(key) && typeof value === "string" && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value.trim()) && Number.isFinite(Number(value));
    const text = typeof value === "number" || numericString ? number(value, 6) : original;
    return el("td", { title: original, class: /reason|note|message|explanation/.test(key) ? "text-cell" : "" }, text || "—");
  };
  return el("div", {}, el("div", { class: "table-wrap", tabindex: "0", "aria-label": kind + "資料表，可水平及垂直捲動" }, el("table", {}, el("thead", {}, el("tr", {}, columns.map(key => el("th", { scope: "col" }, key === "action" ? "交易動作" : fieldLabels[key] || key)))), el("tbody", {}, rows.slice(0, 200).map(row => el("tr", {}, columns.map(key => valueCell(row[key], key))))))), el("p", { class: "table-note" }, rows.length > 200 ? "畫面顯示前 200 筆，請縮小日期區間以查看其他紀錄。" : "此區間顯示 " + rows.length + " 筆紀錄。"));
}
function provenanceContent(items) {
  if (!items || !items.length) return notice("此實驗沒有保存可辨識的記憶來源關係。系統保留原始數值，不推測當時使用了哪些知識。", "warning");
  return el("div", {}, items.map(item => {
    const deleted = isDeleted(item) || item.source_deleted || item.redacted;
    const body = parsed(item.card || item.draft || item.body || {});
    const raw = item.raw || item.source_quote || body.source_quote;
    const managedId = item.managed_memory_id;
    return el("article", { class: "provenance-card" }, el("div", { class: "evidence-top" }, badge(deleted ? "來源已刪除" : item.reference_type === "used_in" ? "研究時引用" : item.reference_type === "available_not_cited" ? "已提供，未引用" : "封存研究記憶", deleted ? "red" : "blue"), el("span", { class: "mono" }, item.memory_id || item.id || "")), el("h3", { class: "spaced" }, deleted ? "相關來源與記憶已移除" : item.label || item.title || body.hypothesis || "研究記憶"), !deleted ? el("p", {}, item.summary || body.situation || body.hypothesis || truncate(raw, 350)) : null, !deleted && body.action ? el("p", {}, "研究方向：" + body.action) : null, !deleted && raw ? el("details", {}, el("summary", {}, "查看保存的原文／引句"), el("p", { class: "source-text" }, raw)) : null,
      !deleted && (item.source_path || item.locator) ? el("p", { class: "mono muted" }, locatorText(item.locator || item.source_path)) : null, managedId ? link("打開記憶追溯 →", "memories", managedId) : null);
  }));
}
function versionContent(value, compact = false) {
  if (!value) return el("p", { class: "muted small" }, "此結果沒有保存策略版本識別。");
  if (typeof value === "string") return el("p", { class: "mono" }, value);
  const entries = Object.entries(value).filter(([, content]) => content !== undefined && content !== null && content !== "" && !(typeof content === "object" && Object.keys(content).length === 0));
  const definitions = items => el("dl", { class: "definition" }, items.map(([key, content]) => el("div", {}, el("dt", {}, fieldLabels[key] || key), el("dd", { class: "mono" }, textOf(content)))));
  if (!compact) return definitions(entries);
  const primaryKeys = new Set(["version", "candidate_ids", "parameters"]);
  const primary = entries.filter(([key]) => primaryKeys.has(key));
  const technical = entries.filter(([key]) => !primaryKeys.has(key));
  return el("div", {}, primary.length ? definitions(primary) : el("p", { class: "muted small" }, "此封存結果未提供獨立的版本名稱。"), technical.length ? el("details", { class: "section-block spaced" }, el("summary", {}, "結果識別、雜湊與完整策略"), el("div", { class: "source-text" }, definitions(technical))) : null);
}
function researchFeedback(items) {
  if (!items || !items.length) return el("p", { class: "muted small" }, "此實驗未保存可辨識的後續研究回饋。");
  return el("div", {}, items.map(item => {
    const states = { not_eligible: "未達採用門檻", eligible: "通過採用門檻", promoted: "採為研究起點", rejected: "提案未通過驗證", complete: "實驗已完成" };
    const memories = item.feedback_memories || [];
    const assessment = item.assessment || {};
    return el("article", { class: "provenance-card" }, el("div", { class: "evidence-top" }, badge(states[item.status] || item.status || "實驗回饋", item.status === "not_eligible" ? "amber" : "blue"), el("span", { class: "mono" }, item.candidate_id || "")),
      item.hypothesis ? el("p", {}, "當時假設：" + item.hypothesis) : null,
      Object.keys(assessment).length ? el("details", {}, el("summary", {}, "查看保存的門檻判定"), el("p", { class: "source-text mono" }, textOf(assessment))) : null,
      memories.length ? el("div", { class: "soft-divider" }, el("h3", {}, "結果形成的後續記憶"), memories.map(memory => el("details", { class: "section-block" }, el("summary", {}, (memory.round ? "第 " + memory.round + " 輪 · " : "") + (memory.memory_id || "回饋記憶")), el("p", { class: "source-text" }, memory.raw || memory.card?.hypothesis || "此紀錄未提供原文。")))) : el("p", { class: "muted" }, item.generated_memory_ids?.length ? "已保存的回饋記憶編號：" + item.generated_memory_ids.join("、") : "此封存紀錄未提供後續記憶內容。"));
  }));
}
function intervalContent(result) {
  const rows = { holdings: result.holdings || [], decisions: result.decisions || [], fills: result.fills || [] };
  const content = el("div", {});
  const names = { holdings: "持倉", decisions: "決策", fills: "成交" };
  const tabs = el("div", { class: "tabs", "aria-label": "區間紀錄類別" });
  Object.entries(names).forEach(([key, name], index) => {
    const control = el("button", { type: "button", "aria-pressed": index === 0 ? "true" : "false" }, name + "（" + rows[key].length + "）");
    control.addEventListener("click", () => { [...tabs.children].forEach(node => node.setAttribute("aria-pressed", "false")); control.setAttribute("aria-pressed", "true"); content.replaceChildren(dataTable(rows[key], name)); });
    tabs.append(control);
  });
  content.append(dataTable(rows.holdings, "持倉"));
  const interval = result.interval || {};
  const title = typeof interval === "string" ? interval : [interval.start || interval.start_date, interval.end || interval.end_date].filter(Boolean).join(" → ");
  const details = result.availability || result.available || {};
  const availabilityNotes = Object.entries(names).filter(([key]) => details[key] === false).map(([, name]) => name);
  const note = result.note || (availabilityNotes.length ? "此封存結果未保存" + availabilityNotes.join("、") + "資料；零筆不代表當時沒有持倉或成交。" : "");
  const truncated = result.truncated || Object.values(result.table_truncated || {}).some(Boolean);
  const counts = result.table_counts || {};
  const drawdown = result.drawdown || {};
  const dataNotes = (result.notes || []).map(textOf);
  const missingNotes = dataNotes.filter(value => value.includes("明細未包含"));
  const contextNotes = dataNotes.filter(value => !value.includes("明細未包含"));
  const intervalCandidates = result.interval_candidate_ids || [];
  return el("div", {}, el("div", { class: "trace-heading" }, el("h2", {}, "區間紀錄"), title ? badge(title) : null),
    el("div", { class: "metadata" }, interval.sessions !== undefined ? el("span", {}, interval.sessions + " 個交易日") : null, interval.total_return !== undefined ? el("span", {}, "區間報酬 " + percent(interval.total_return)) : null, drawdown.minimum !== undefined ? el("span", {}, "區間最深回撤 " + percent(drawdown.minimum)) : null, drawdown.peak_date ? el("span", {}, "對應歷史前高 " + drawdown.peak_date) : null),
    el("div", { class: "intro-strip spaced" }, el("div", {}, el("div", { class: "detail-label" }, "所選區間實際使用的候選版本"), el("div", { class: "actions" }, intervalCandidates.length ? intervalCandidates.map(candidate => badge(candidate, "green")) : el("span", { class: "muted small" }, "此區間沒有保存候選版本識別（例如暖機階段）。")))),
    notice("回撤相對完整帳戶曲線的歷史前高計算；前高可能早於所選區間。決策和實際成交日期請分開查看。"),
    note ? notice(note, "warning") : null, missingNotes.map(value => notice(value, "warning")),
    contextNotes.length ? el("details", { class: "section-block" }, el("summary", {}, "資料範圍與成交時序說明"), el("div", { class: "source-text" }, contextNotes.map(value => el("p", {}, value)))) : null,
    tabs, content,
    truncated ? notice("部分資料超過顯示上限。原始區間共 " + Object.entries(counts).map(([key, count]) => (names[key] || key) + " " + number(count, 0) + " 筆").join("、") + "。請縮小日期區間查看。", "warning") : null,
    result.preceding_signal_decisions?.length ? el("details", { class: "section-block spaced" }, el("summary", {}, "查看區間前一日的訊號決策（可能於區間內成交）"), el("div", { class: "source-text" }, dataTable(result.preceding_signal_decisions, "前一日決策"))) : null,
    el("div", { class: "two-columns spaced" }, panel("策略版本與封存識別", versionContent(result.strategy_version, true), null, "這份識別涵蓋完整保存區間；所選日期的候選版本見上方標示。"), panel("原始研究依據", provenanceContent(result.provenance))),
    result.evidence?.length ? panel("實驗結果如何回到研究記憶", researchFeedback(result.evidence), null, "顯示封存的採用判定與後續回饋，不將未達門檻解讀為假設已被普遍否定。") : null,
    result.knowledge_evidence && result.knowledge_evidence.length ? panel("後續關聯的知識證據", evidenceList(result.knowledge_evidence), null, "這些是事後註記，與實驗當時使用的原始研究記憶分開保存。") : null);
}
async function experimentPage(id) {
  const detail = await api("/api/experiments/" + encodeURIComponent(id));
  const curve = normalizedCurve(detail.curve);
  const start = el("input", { type: "date", required: true, "aria-label": "查詢起始日期", min: curve[0]?.date, max: curve[curve.length - 1]?.date });
  const end = el("input", { type: "date", required: true, "aria-label": "查詢結束日期", min: curve[0]?.date, max: curve[curve.length - 1]?.date });
  let peakIndex = 0, maxPeak = 0, worstIndex = 0, worstPeak = 0;
  curve.forEach((row, index) => { if (row.equity >= maxPeak) { maxPeak = row.equity; peakIndex = index; } if (row.drawdown < (curve[worstIndex]?.drawdown || 0)) { worstIndex = index; worstPeak = peakIndex; } });
  start.value = curve[worstPeak]?.date || ""; end.value = curve[worstIndex]?.date || "";
  const results = el("div", {});
  let inspectRequest = 0;
  const queryButton = button("查看區間", inspect, "primary");
  async function inspect() {
    if (!start.value || !end.value || start.value > end.value) { notify("請選擇有效的起訖日期，開始日不能晚於結束日。", true); return; }
    if (!start.checkValidity() || !end.checkValidity()) { notify("查詢日期須位於此回測紀錄的範圍內。", true); return; }
    const request = ++inspectRequest;
    queryButton.disabled = true;
    results.replaceChildren(loading("正在讀取區間持倉、決策與研究依據…"));
    try {
      const value = await api("/api/experiments/" + encodeURIComponent(id) + "/inspect?" + new URLSearchParams({ start: start.value, end: end.value }));
      if (request === inspectRequest) results.replaceChildren(intervalContent(value));
    } catch (error) { if (request === inspectRequest) results.replaceChildren(errorBox(error, inspect)); }
    finally { if (request === inspectRequest) queryButton.disabled = false; }
  }
  const graph = chart(curve, date => { start.value = date; end.value = date; inspect(); });
  const chartPanel = el("section", { class: "panel" }, el("div", { class: "chart-header" }, el("h2", {}, "淨值與回撤"), el("div", { class: "chart-legend" }, el("span", {}, el("i", { class: "legend-line", "aria-hidden": "true" }), "帳戶淨值"), el("span", {}, el("i", { class: "legend-line drawdown", "aria-hidden": "true" }), "距前高回撤"))), graph,
    el("p", { class: "chart-hint" }, "點擊曲線檢查單日，或指定日期範圍。方向鍵選日，Enter 查詢。預設選取最大回撤的前高至谷底。"),
    el("div", { class: "range-toolbar" }, el("div", { class: "field" }, el("label", {}, "開始日期"), start), el("div", { class: "field" }, el("label", {}, "結束日期"), end), queryButton, button("最大回撤區間", () => { start.value = curve[worstPeak]?.date || ""; end.value = curve[worstIndex]?.date || ""; inspect(); }, "ghost small")));
  const savedMetrics = detail.reported_metrics || {};
  const page = el("div", {}, link("← 返回實驗列表", "experiments", undefined, "back-link"), header(detail.label || id, "讀取既有回測紀錄。區間持倉與交易用於定位結果，研究來源用於追查決策依據。", null, "EXPERIMENT TRACE"), metricsStats(detail.metrics || {}, curve.length),
    Object.keys(savedMetrics).length ? el("details", { class: "section-block saved-metrics" }, el("summary", {}, "原實驗保存的驗證期指標（與上方完整曲線區間分開）"), el("div", { class: "source-text" }, el("p", { class: "hint" }, "下列指標沿用原始驗證區間，不能與包含暖機期的完整曲線指標混用。"), versionContent(savedMetrics))) : null,
    chartPanel, results);
  if (curve.length) inspect();
  else results.append(notice("此結果沒有可供選取的日期，請查看其他實驗。", "warning"));
  return page;
}

function openDialog(title, subtitle) {
  if (dialog.open) dialog.close();
  state.dialogFocus = document.activeElement;
  const body = el("div", { class: "dialog-body" });
  const close = button("×", () => { if (dialog.dataset.busy !== "true") dialog.close(); }, "", { class: "close-button", "aria-label": "關閉對話框", "data-close-dialog": "true" });
  body.append(el("div", { class: "dialog-header" }, el("div", {}, el("h2", { id: "dialog-title" }, title), el("p", {}, subtitle)), close));
  document.getElementById("dialog-content").replaceChildren(body);
  dialog.showModal();
  return body;
}
function dialogBusy(busy) { dialog.dataset.busy = String(busy); const close = dialog.querySelector("[data-close-dialog]"); if (close) close.disabled = busy; }
dialog.addEventListener("close", () => { dialogBusy(false); if (state.dialogFocus && state.dialogFocus.isConnected) state.dialogFocus.focus(); });
dialog.addEventListener("cancel", event => { if (dialog.dataset.busy === "true") event.preventDefault(); });
dialog.addEventListener("click", event => { if (event.target === dialog && dialog.dataset.busy !== "true") { const rect = dialog.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close(); } });
function base64(blob) { return new Promise((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result).split(",")[1]); reader.onerror = () => reject(new Error("無法讀取檔案。")); reader.readAsDataURL(blob); }); }
function showAddDialog() {
  const body = openDialog("新增知識", "保留原文與位置，建立可追溯的原文記憶。匯入時不呼叫雲端模型。");
  let kind = "book";
  const title = el("input", { type: "text", id: "knowledge-title", maxLength: 160, placeholder: "例如：交易心理筆記", required: true });
  const file = el("input", { type: "file", id: "knowledge-file", accept: ".pdf,.epub,.txt,.md" });
  const experience = el("textarea", { id: "knowledge-experience", placeholder: "寫下你的經驗、觀察情境、例外或希望研究的問題…", rows: 7 });
  const fileField = el("div", { class: "field" }, el("label", { htmlFor: "knowledge-file" }, "選擇書籍或文件"), file, el("p", { class: "hint" }, "支援文字型 PDF、EPUB、TXT、Markdown；每檔上限 " + number(state.maxUploadBytes / 1024 / 1024, 0) + " MB。掃描版 PDF 需要先辨識文字。"));
  const experienceField = el("div", { class: "field", hidden: true }, el("label", { htmlFor: "knowledge-experience" }, "經驗內容"), experience);
  const error = el("div", { class: "field-error", role: "alert", hidden: true });
  const status = el("div", { class: "notice", role: "status", hidden: true });
  const tabs = el("div", { class: "segmented", "aria-label": "新增知識類型" });
  const bookButton = el("button", { type: "button", "aria-pressed": "true", onclick: () => switchKind("book") }, "上傳書籍／文件");
  const experienceButton = el("button", { type: "button", "aria-pressed": "false", onclick: () => switchKind("experience") }, "輸入個人經驗");
  tabs.append(bookButton, experienceButton);
  function switchKind(value) { kind = value; bookButton.setAttribute("aria-pressed", String(value === "book")); experienceButton.setAttribute("aria-pressed", String(value === "experience")); fileField.hidden = value !== "book"; experienceField.hidden = value !== "experience"; error.hidden = true; }
  file.addEventListener("change", () => { if (file.files[0] && !title.value.trim()) title.value = file.files[0].name.replace(/\.[^.]+$/, "").slice(0, 160); });
  const submit = el("button", { type: "submit", class: "button primary" }, "加入知識庫");
  const cancel = button("取消", () => dialog.close());
  const form = el("form", {}, tabs, el("div", { class: "field" }, el("label", { htmlFor: "knowledge-title" }, "名稱"), title), fileField, experienceField, error, status, el("div", { class: "dialog-actions" }, cancel, submit));
  form.addEventListener("submit", async event => {
    event.preventDefault(); error.hidden = true;
    if (!title.value.trim()) { title.focus(); return; }
    const selected = kind === "book" ? file.files[0] : new Blob([experience.value], { type: "text/plain;charset=utf-8" });
    if (!selected || (kind === "experience" && !experience.value.trim())) { error.textContent = kind === "book" ? "請先選擇檔案。" : "請輸入經驗內容。"; error.hidden = false; return; }
    if (selected.size > state.maxUploadBytes) { error.textContent = "檔案超過 " + number(state.maxUploadBytes / 1024 / 1024, 0) + " MB 上限，請先分成較小的檔案。"; error.hidden = false; return; }
    submit.disabled = true; cancel.disabled = true; bookButton.disabled = true; experienceButton.disabled = true; dialogBusy(true);
    status.hidden = false; status.replaceChildren(el("span", { class: "spinner", "aria-hidden": "true" }), " 正在上傳、解析原文並建立記憶，請稍候…");
    try {
      const result = await api("/api/sources", { method: "POST", body: JSON.stringify({ title: title.value.trim(), kind, filename: kind === "book" ? selected.name : title.value.trim().replace(/[\\/:*?"<>|]/g, "_") + ".txt", data_base64: await base64(selected) }) });
      const source = result.source || result;
      dialogBusy(false); if (dialog.open && body.isConnected) dialog.close();
      notify(source.duplicate || result.duplicate ? "這份內容已在知識庫中，已開啟現有來源。" : "知識已加入，原文記憶與來源位置已保存。");
      await refreshCounts();
      location.hash = "sources/" + encodeURIComponent(source.id);
      if (location.hash === "#sources/" + encodeURIComponent(source.id)) route();
    } catch (failure) { error.textContent = failure.message; error.hidden = false; status.hidden = true; }
    finally { submit.disabled = false; cancel.disabled = false; bookButton.disabled = false; experienceButton.disabled = false; dialogBusy(false); }
  });
  body.append(form); title.focus();
}
async function showDeleteDialog(source) {
  const body = openDialog("刪除知識來源", "刪除前先確認影響範圍。相關原文與記憶將從本機知識系統中清除。");
  const preview = el("div", {}, loading("正在核對相關記憶與實驗…"));
  body.append(preview);
  try {
    const result = await api("/api/sources/" + encodeURIComponent(source.id) + "/deletion-preview");
    if (!body.isConnected) return;
    const counts = result.counts || result;
    const recognized = [
      ["原文段落", counts.sections ?? counts.section_count ?? counts.direct_memory_count], ["相關記憶", counts.memories ?? counts.memory_count ?? counts.affected_memories],
      ["其中衍生記憶", counts.derived_memory_count ?? counts.derived_memories], ["其中混合來源記憶", counts.mixed_memory_count ?? counts.mixed_memories], ["關聯實驗", counts.experiments ?? counts.experiment_count],
      ["需清理的證據紀錄", counts.evidence ?? counts.evidence_count], ["受影響的進行中工作", counts.active_job_count ?? counts.jobs ?? counts.active_jobs]
    ].filter(([, value]) => typeof value === "number");
    const countRows = el("div", { class: "delete-counts" }, recognized.length ? recognized.map(([label, value]) => el("div", {}, el("span", {}, label), el("strong", {}, value + " 筆"))) : el("p", {}, "此來源及其相關記憶將一併清理。"));
    const error = el("div", { class: "field-error", role: "alert", hidden: true });
    const status = el("div", { role: "status", hidden: true, class: "notice" });
    const cancel = button("保留來源", () => dialog.close());
    const remove = button("確認刪除來源與記憶", async () => {
      remove.disabled = true; cancel.disabled = true; error.hidden = true; status.hidden = false; dialogBusy(true); status.replaceChildren(el("span", { class: "spinner", "aria-hidden": "true" }), " 正在停止相關記憶的使用並清理內容…");
      try {
        const outcome = await api("/api/sources/" + encodeURIComponent(source.id), { method: "DELETE" });
        const deleted = outcome.source || outcome;
        if (deleted.status && deleted.status !== "deleted") throw new Error("清理尚未全部完成。來源狀態：" + deleted.status + "。請重新載入檢查。");
        dialogBusy(false); if (dialog.open && body.isConnected) dialog.close();
        notify("來源及相關記憶已刪除，歷史實驗數據保留。");
        await refreshCounts();
        route();
      } catch (failure) { error.textContent = failure.message; error.hidden = false; status.hidden = true; }
      finally { remove.disabled = false; cancel.disabled = false; dialogBusy(false); }
    }, "danger primary");
    preview.replaceChildren(...[el("h3", { class: "break-anywhere" }, source.title || "此知識來源"), countRows,
      counts.unattributed_legacy_api_count > 0 ? notice("另有 " + counts.unattributed_legacy_api_count + " 筆舊 API 回應缺少來源關聯，將保守清除其文字（無法精確歸屬）。", "warning") : null,
      notice("歷史成交、淨值與回撤數據會保留。追溯鏈會顯示「來源已刪除」，相關內容無法再次打開。", "warning"), el("p", { class: "hint" }, "此操作無法直接復原。之後重新上傳，會建立新的來源與記憶。"), error, status, el("div", { class: "dialog-actions" }, cancel, remove)].filter(child => child !== null && child !== undefined));
  } catch (error) { if (body.isConnected) preview.replaceChildren(errorBox(error, () => showDeleteDialog(source))); }
}
async function showEvidenceDialog(memoryId) {
  const body = openDialog("關聯回測證據", "這是事後註記，不代表該實驗當時使用了這條記憶。請依已有回測結果描述支持、反例或不確定之處。");
  const placeholder = loading("正在載入可關聯的實驗…"); body.append(placeholder);
  try {
    const items = await experiments();
    if (!body.isConnected) return;
    if (!items.length) { placeholder.replaceWith(notice("尚無可關聯的回測結果。先保存實驗結果後再加入證據。", "warning")); return; }
    const experiment = el("select", { id: "evidence-experiment", required: true }, items.map(item => el("option", { value: item.id }, item.label || item.id)));
    const verdict = el("select", { id: "evidence-verdict" }, el("option", { value: "inconclusive" }, "證據不足／尚無法判定"), el("option", { value: "support" }, "提供支持"), el("option", { value: "counter" }, "提供反例"));
    const summary = el("textarea", { id: "evidence-summary", required: true, maxLength: 5000, placeholder: "哪些實際結果支持或反對這條記憶？適用條件與限制是甚麼？" });
    const error = el("div", { class: "field-error", role: "alert", hidden: true });
    const submit = el("button", { type: "submit", class: "button primary" }, "保存證據註記");
    const form = el("form", {}, el("div", { class: "field" }, el("label", { htmlFor: "evidence-experiment" }, "實驗"), experiment), el("div", { class: "field" }, el("label", { htmlFor: "evidence-verdict" }, "證據狀態"), verdict), el("div", { class: "field" }, el("label", { htmlFor: "evidence-summary" }, "說明"), summary), error, el("div", { class: "dialog-actions" }, button("取消", () => dialog.close()), submit));
    form.addEventListener("submit", async event => { event.preventDefault(); if (!summary.value.trim()) { summary.focus(); return; } submit.disabled = true; error.hidden = true; try { await api("/api/memories/" + memoryId + "/evidence", { method: "POST", body: JSON.stringify({ experiment_id: experiment.value, verdict: verdict.value, summary: summary.value.trim() }) }); if (dialog.open) dialog.close(); notify("回測證據註記已保存。"); route(); } catch (failure) { error.textContent = failure.message; error.hidden = false; } finally { submit.disabled = false; } });
    placeholder.replaceWith(form); experiment.focus();
  } catch (error) { if (body.isConnected) placeholder.replaceWith(errorBox(error, () => showEvidenceDialog(memoryId))); }
}

async function route() {
  const request = ++state.route;
  const [routePath, routeQuery = ""] = location.hash.slice(1).split("?");
  const routeParts = routePath.split("/");
  const params = new URLSearchParams(routeQuery);
  const area = Object.hasOwn(labels, routeParts[0]) ? routeParts[0] : "sources";
  let id;
  try { id = routeParts.length > 1 ? decodeURIComponent(routeParts.slice(1).join("/")) : undefined; }
  catch (_) { id = undefined; }
  document.querySelectorAll("[data-nav]").forEach(item => { if (item.dataset.nav === area) item.setAttribute("aria-current", "page"); else item.removeAttribute("aria-current"); });
  document.getElementById("breadcrumb").textContent = labels[area];
  document.title = labels[area] + " · Early Winter";
  main.replaceChildren(loading());
  try {
    const page = area === "sources" ? await (id ? sourcePage(id, params.get("memory")) : sourcesPage()) : area === "memories" ? await (id ? memoryPage(id) : memoriesPage()) : await (id ? experimentPage(id) : experimentsPage());
    if (request === state.route) { main.replaceChildren(page); window.scrollTo({ top: 0, behavior: "instant" }); }
  } catch (error) { if (request === state.route) main.replaceChildren(header(labels[area], "請檢查服務狀態後重試。"), errorBox(error)); }
}
window.addEventListener("hashchange", route);
async function boot() {
  try { const result = await api("/api/bootstrap"); state.token = result.csrf_token; if (Number.isFinite(result.max_upload_bytes) && result.max_upload_bytes > 0) state.maxUploadBytes = result.max_upload_bytes; if (!state.token) throw new Error("缺少工作區驗證資訊，請重新啟動本機服務。"); await Promise.all([route(), refreshCounts()]); }
  catch (error) { main.replaceChildren(errorBox(error, boot)); }
}
boot();
