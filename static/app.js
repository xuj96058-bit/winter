"use strict";

const byId = (id) => document.getElementById(id);
const state = { events: [], loaded: false, activeId: "", search: "", searchResults: null, searchSequence: 0, sequence: 0 };
const details = new Map();
const pages = {
  feed: ["市場快訊", "按事件閱讀金融新聞，核對來源和研究線索。"],
  handoffs: ["研究交接", "查看哪些新聞觸及已登記的研究條件，並回到原文核對。"],
  intake: ["新增來源", "輸入原文、出處與發布時間，建立一條可追溯的事件紀錄。"],
};
const sourceLabels = { primary: "一手資料", report: "媒體報道", repost: "轉載" };
const modeLabels = { extractive: "原文摘錄", ai: "AI 分析", historical_example: "歷史案例 · 人工節錄" };
const kindLabels = { invalidation: "論點失效條件", thesis_update: "論點更新", new_opportunity: "新研究機會" };
const revisionLabels = { opened: "建立事件", source_added: "加入新來源", source_amended: "原有來源修訂" };

function node(tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (value !== null && value !== undefined) element.textContent = String(value);
  return element;
}

function safeUrl(value) {
  if (!value) return null;
  try {
    const url = new URL(String(value));
    return ["https:", "http:"].includes(url.protocol) ? url : null;
  } catch {
    return null;
  }
}

function sourceLink(label, value) {
  const url = safeUrl(value);
  if (!url) return node("span", "", label);
  const link = node("a", "", label);
  link.href = url.href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function localLink(label, href, className = "text-link") {
  const link = node("a", className, label);
  link.href = href;
  return link;
}

function button(label, className, callback) {
  const element = node("button", className, label);
  element.type = "button";
  element.addEventListener("click", callback);
  return element;
}

function statusMessage(message = "", error = false) {
  const notice = byId("notice");
  notice.textContent = message;
  notice.hidden = !message;
  notice.classList.toggle("error", error);
}

function errorMessage(error) {
  return error instanceof Error ? error.message : String(error);
}

async function api(path, body) {
  const options = { headers: { Accept: "application/json" } };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const reason = payload.error || payload.detail || payload.message;
    throw new Error(typeof reason === "string" ? reason : "服務回應錯誤（" + response.status + "）");
  }
  return payload;
}

function asList(value) {
  return Array.isArray(value) ? value : [];
}

function formatDate(value, full = false) {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value);
  const options = { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    hourCycle: "h23", timeZone: "Asia/Hong_Kong" };
  if (full) options.year = "numeric";
  return new Intl.DateTimeFormat("zh-HK", options).format(parsed);
}

function eventId(item) {
  return String(item?.id || item?.event_id || "");
}

function eventUrl(id) {
  return "#feed/" + encodeURIComponent(id);
}

function eventTime(item) {
  return item?.published_at || item?.latest_published_at || item?.updated_at || item?.created_at || "";
}

function eventSource(item) {
  const sources = asList(item.sources);
  const lead = sources.find((source) => source.id === item.lead_source_id);
  return item.publisher || lead?.publisher || sources[0]?.publisher || item.source?.publisher || "";
}

function routeInfo() {
  const [rawView, rawId = ""] = location.hash.slice(1).split("/");
  let id = "";
  try { id = decodeURIComponent(rawId); } catch { /* unusable fragment */ }
  return { view: Object.hasOwn(pages, rawView) ? rawView : "feed", id };
}

function renderEventList() {
  const list = byId("event-list");
  const needle = state.search.trim().toLocaleLowerCase();
  const candidates = needle && state.searchResults ? state.searchResults : state.events;
  const matches = candidates.filter((item) => {
    const fields = [item.title, item.ticker, item.topic, item.summary, eventSource(item),
      ...asList(item.sources).map((source) => source.publisher)];
    return fields.join(" ").toLocaleLowerCase().includes(needle);
  });
  byId("event-count").textContent = needle ? "找到 " + matches.length + " 項" : String(matches.length);
  list.replaceChildren();
  list.setAttribute("aria-busy", "false");
  if (!matches.length) {
    list.append(node("p", "list-empty", needle ? "沒有符合搜尋的事件。" : "尚未收錄事件。"));
    return;
  }
  for (const item of matches) {
    const id = eventId(item);
    const row = button("", "event", () => {
      location.hash = eventUrl(id);
      if (window.matchMedia("(max-width:580px)").matches) byId("article").scrollIntoView({ block: "start" });
    });
    row.classList.toggle("selected", id === state.activeId);
    row.setAttribute("aria-pressed", String(id === state.activeId));
    const meta = node("span", "event-meta");
    if (item.ticker) meta.append(node("span", "ticker", item.ticker));
    const when = formatDate(eventTime(item));
    if (when) meta.append(node("time", "date", when));
    row.append(meta, node("strong", "", item.title || "未命名事件"));
    const caption = [item.sampled ? "歷史案例" : "", eventSource(item), item.revision ? "修訂 " + item.revision : ""].filter(Boolean).join(" · ");
    if (caption) row.append(node("small", "", caption));
    list.append(row);
  }
}

function emptyBox(title, message) {
  const empty = node("div", "empty");
  empty.append(node("h2", "", title), node("p", "", message));
  return empty;
}

async function loadDemo(control) {
  control.disabled = true;
  statusMessage("正在載入 NVDA 存檔案例…");
  try {
    const example = await api("/api/demo", {});
    if (eventId(example)) history.replaceState(null, "", eventUrl(eventId(example)));
    state.loaded = false;
    details.clear();
    await route();
    statusMessage("已載入 NVDA 存檔案例。");
  } catch (error) { statusMessage("載入失敗：" + errorMessage(error), true); }
  finally { control.disabled = false; }
}

function emptyFeed() {
  const box = emptyBox("尚未收錄新聞", "先載入一宗 NVDA 存檔案例，或加入自己的新聞來源。");
  const actions = node("div", "empty-actions");
  const demo = button("載入 NVDA 存檔案例", "button primary", (event) => loadDemo(event.currentTarget));
  actions.append(demo, localLink("新增來源", "#intake", "button"));
  box.append(actions);
  byId("article").replaceChildren(box);
}

function section(title) {
  const sectionNode = node("section", "article-section");
  sectionNode.append(node("h3", "", title));
  return sectionNode;
}

function textItem(item) {
  if (typeof item === "string" || typeof item === "number") return String(item);
  return item?.text || item?.quote || item?.statement || item?.description || "";
}

function addItems(article, title, values) {
  const items = asList(values).map(textItem).filter(Boolean);
  if (!items.length) return;
  const block = section(title);
  const list = node("ul");
  for (const value of items) list.append(node("li", "", value));
  block.append(list);
  article.append(block);
}

function sourceSection(sources, sampled = false) {
  const block = section("來源與引證");
  if (!sources.length) {
    block.append(node("p", "", "這項紀錄未附來源。"));
    return block;
  }
  for (const source of sources) {
    const row = node("div", "source-row");
    const line = node("div", "source-title");
    const host = safeUrl(source.url)?.hostname;
    line.append(sourceLink(source.source_title || source.title || source.publisher || host || "來源", source.url));
    const meta = node("div", "metadata");
    for (const value of [source.publisher, sourceLabels[source.kind] || source.kind, formatDate(source.published_at, true)]) {
      if (value) meta.append(node("span", "", value));
    }
    if (safeUrl(source.origin_url) && source.origin_url !== source.url) meta.append(sourceLink("最初出處", source.origin_url));
    row.append(line, meta);
    if (source.quote) row.append(node("p", "", source.quote));
    if (source.body) {
      const disclosure = node("details", "proof");
      disclosure.append(node("summary", "", sampled ? "查看已保存的案例節錄" : "核對保存的原文"), node("p", "", source.body));
      row.append(disclosure);
    }
    block.append(row);
  }
  return block;
}

function evidenceDisclosure(id) {
  const disclosure = node("details", "proof");
  const content = node("div");
  disclosure.append(node("summary", "", "核對此版本的證據"), content);
  let loading = false;
  let complete = false;
  disclosure.addEventListener("toggle", async () => {
    if (!disclosure.open || complete || loading) return;
    loading = true;
    content.replaceChildren(node("p", "", "讀取封存證據中…"));
    try {
      const proof = await api("/api/evidence/" + encodeURIComponent(id));
      content.replaceChildren(sourceLink(proof.source_title || proof.publisher || "查看來源", proof.url), node("p", "", proof.body || "未保存原文。"));
      complete = true;
    } catch (error) { content.replaceChildren(node("p", "", "證據暫不可用：" + errorMessage(error))); }
    finally { loading = false; }
  });
  return disclosure;
}

function historySection(history) {
  const block = section("修訂紀錄");
  for (const version of history) {
    const row = node("details", "history-row");
    const heading = [
      version.revision ? "修訂 " + version.revision : "",
      formatDate(version.created_at || version.updated_at || version.published_at, true),
      revisionLabels[version.reason] || version.title,
    ].filter(Boolean).join(" · ");
    row.append(node("summary", "", heading || "已保存的修訂"));
    const body = version.summary || version.change || version.publisher || "";
    if (body) row.append(node("p", "", body));
    else if (version.sources?.length) row.append(sourceSection(asList(version.sources)));
    else row.append(node("p", "", "此版本已登記，未附額外摘要。"));
    if (version.evidence_id) row.append(evidenceDisclosure(version.evidence_id));
    block.append(row);
  }
  return block;
}

function handoffCard(record, includeLink = false) {
  const item = record.handoff || record;
  const card = node("div", "handoff-card");
  const meta = node("div", "handoff-top");
  const ticker = record.ticker || item.ticker;
  if (ticker) meta.append(node("span", "ticker", ticker));
  if (item.kind) meta.append(node("span", "version", kindLabels[item.kind] || item.kind));
  card.append(meta, node("h3", "", item.question || record.title || "研究跟進"));
  if (item.trigger) card.append(node("p", "", textItem(item.trigger)));
  if (item.reference) card.append(node("p", "metadata", "研究參照 · " + textItem(item.reference)));
  if (item.evidence_id) card.append(evidenceDisclosure(item.evidence_id));
  const id = record.event_id || item.event_id || (record.handoff ? eventId(record) : "");
  if (includeLink && id) card.append(localLink(record.title ? "閱讀事件 · " + record.title : "閱讀相關事件", eventUrl(id)));
  return card;
}

function renderArticle(item) {
  const article = byId("article");
  const header = node("div", "article-meta");
  const chips = node("div", "chips");
  if (item.ticker) chips.append(node("span", "ticker", item.ticker));
  const when = formatDate(eventTime(item), true);
  if (when) chips.append(node("time", "date", when + " 香港時間"));
  header.append(chips);
  if (item.revision) header.append(node("span", "version", "修訂 " + item.revision));
  article.replaceChildren(header, node("h2", "", item.title || "未命名事件"));
  const mode = item.sampled ? modeLabels.historical_example : modeLabels[item.analysis_mode] || item.analysis_mode;
  const meta = [eventSource(item), mode].filter(Boolean);
  if (meta.length) article.append(node("div", "metadata", meta.join(" · ")));
  if (item.summary) article.append(node("p", "article-summary", item.summary));
  addItems(article, "已知事實", asList(item.facts).filter((fact) => textItem(fact) !== item.summary));
  if (item.analysis) {
    const reasoning = section("分析判斷");
    reasoning.append(node("p", "", item.analysis));
    article.append(reasoning);
  }
  addItems(article, "仍待核實", item.caveats);
  article.append(sourceSection(asList(item.sources).length ? item.sources : item.source ? [item.source] : [], item.sampled));
  if (item.handoff) {
    const handoff = section(item.sampled ? "歷史案例中的研究交接" : "交予研究跟進");
    handoff.append(handoffCard(item));
    article.append(handoff);
  }
  if (asList(item.history).length) article.append(historySection(item.history));
  const key = item.event_key || eventId(item);
  if (key) article.append(node("p", "metadata article-footer", "事件識別碼 · " + key));
}

async function loadFeed(id, sequence) {
  if (!state.loaded) {
    const result = await api("/api/events");
    if (sequence !== state.sequence) return;
    state.events = asList(result.events);
    state.searchResults = null;
    state.loaded = true;
  }
  state.activeId = id || eventId(state.events[0]);
  renderEventList();
  const article = byId("article");
  if (!state.activeId) {
    article.setAttribute("aria-busy", "false");
    emptyFeed();
    return;
  }
  article.setAttribute("aria-busy", "true");
  article.replaceChildren(node("p", "list-empty", "讀取事件中…"));
  const activeId = state.activeId;
  if (!details.has(activeId)) details.set(activeId, await api("/api/events/" + encodeURIComponent(activeId)));
  if (sequence !== state.sequence) return;
  renderArticle(details.get(activeId));
  article.setAttribute("aria-busy", "false");
}

async function loadHandoffs(sequence) {
  const list = byId("handoff-list");
  list.replaceChildren(node("p", "list-empty", "讀取交接中…"));
  const result = await api("/api/handoffs");
  if (sequence !== state.sequence) return;
  list.replaceChildren();
  const rows = asList(result.handoffs);
  if (!rows.length) {
    const empty = emptyBox("暫無研究交接", "一手披露觸及已登記的監測條件時，對應事件與原文依據會顯示在這裏。");
    empty.append(localLink("閱讀市場快訊", "#feed"));
    list.append(empty);
  } else for (const row of rows) list.append(handoffCard(row, true));
}

async function route() {
  const sequence = ++state.sequence;
  const { view, id } = routeInfo();
  byId("page-title").textContent = pages[view][0];
  byId("page-deck").textContent = pages[view][1];
  byId("header-actions").hidden = view !== "feed";
  for (const key of Object.keys(pages)) byId(key + "-view").hidden = key !== view;
  for (const link of document.querySelectorAll("[data-nav]")) {
    if (link.dataset.nav === view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.title = pages[view][0] + "｜Winter";
  statusMessage();
  try {
    if (view === "feed") await loadFeed(id, sequence);
    if (view === "handoffs") await loadHandoffs(sequence);
  } catch (error) {
    if (sequence !== state.sequence) return;
    statusMessage("讀取失敗：" + errorMessage(error), true);
    const panel = view === "feed" ? byId("article") : byId("handoff-list");
    const empty = emptyBox("暫時未能讀取", "請確認本機新聞服務已啟動，再重新載入。");
    empty.append(button("重新載入", "button", () => route()));
    panel.replaceChildren(empty);
    panel.setAttribute("aria-busy", "false");
    byId("event-list").setAttribute("aria-busy", "false");
  }
}

function intakePayload(form) {
  const values = new FormData(form);
  const read = (key) => String(values.get(key) || "").trim();
  const payload = {};
  for (const key of ["title", "body", "publisher", "url", "origin_url", "published_at", "ticker", "event_key", "kind", "mode"]) {
    const value = read(key);
    if (value) payload[key] = value;
  }
  if (!safeUrl(payload.url) || (payload.origin_url && !safeUrl(payload.origin_url))) throw new Error("來源網址須使用 http 或 https。");
  if (!/(Z|[+-]\d\d:\d\d)$/i.test(payload.published_at) || Number.isNaN(Date.parse(payload.published_at))) {
    throw new Error("發布時間請填入包含時區的 ISO 8601 時間。");
  }
  const monitorFields = ["reference", "metric", "unit", "threshold", "observation", "quote", "question"];
  if (monitorFields.some((key) => read(key))) {
    if (["reference", "metric", "unit", "threshold"].some((key) => !read(key))) {
      throw new Error("監測條件需要研究參照、指標、單位和門檻。");
    }
    payload.monitor = { reference: read("reference"), metric: read("metric"), unit: read("unit"),
      operator: read("operator"), threshold: Number(read("threshold")), kind: "invalidation" };
    if (read("question")) payload.monitor.question = read("question");
    if (read("observation") || read("quote")) {
      if (!read("observation") || !read("quote")) throw new Error("提交觀察值時請一併提供數值和原文引述。");
      payload.observations = [{ metric: read("metric"), unit: read("unit"), value: Number(read("observation")), quote: read("quote") }];
    }
  }
  return payload;
}

byId("intake-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const save = byId("save");
  save.disabled = true;
  try {
    const payload = intakePayload(form);
    statusMessage(payload.mode === "ai" ? "正在送交已設定的模型分析…" : "正在建立事件…");
    const item = await api("/api/events", payload);
    const id = eventId(item);
    state.loaded = false;
    details.clear();
    if (id) details.set(id, item);
    form.reset();
    updateModeHint();
    const hash = id ? eventUrl(id) : "#feed";
    history.replaceState(null, "", hash);
    await route();
    statusMessage("事件已保存。");
  } catch (error) { statusMessage("未能保存：" + errorMessage(error), true); byId("notice").scrollIntoView({ block: "nearest" }); }
  finally { save.disabled = false; }
});

byId("collect").addEventListener("click", async (event) => {
  const control = event.currentTarget;
  control.disabled = true;
  statusMessage("正在讀取已設定的 RSS 來源…");
  try {
    const result = await api("/api/collect", {});
    const failures = asList(result.failures);
    state.loaded = false;
    details.clear();
    await route();
    const counts = "RSS 已處理 " + (result.processed ?? 0) + " 項，新增 " + (result.added ?? 0) + " 項。";
    const more = failures.length ? " 有 " + failures.length + " 個來源未能完成。" : "";
    statusMessage(counts + more);
  } catch (error) { statusMessage("RSS 更新失敗：" + errorMessage(error), true); }
  finally { control.disabled = false; }
});

async function openWorkbench(event) {
  const control = event.currentTarget;
  control.disabled = true;
  const memory = control.id === "memory";
  statusMessage(memory ? "正在開啟記憶與理解…" : "正在開啟完整研究工作台…");
  try {
    const result = await api("/api/workbench", memory ? { view: "memory" } : {});
    const target = new URL(result.url, location.origin);
    const allowedHosts = [location.hostname, "localhost", "127.0.0.1", "[::1]"];
    if (!result.url || !["http:", "https:"].includes(target.protocol) || !allowedHosts.includes(target.hostname)) {
      throw new Error("服務回傳的工作台位置無效。");
    }
    location.assign(target.href);
  } catch (error) { statusMessage("無法開啟工作台：" + errorMessage(error), true); }
  finally { control.disabled = false; }
}
byId("workbench").addEventListener("click", openWorkbench);
byId("memory").addEventListener("click", openWorkbench);

function updateModeHint() {
  byId("mode-help").textContent = byId("analysis-mode").value === "ai"
    ? "提交時會使用已設定的模型服務，可能產生用量費用。"
    : "以原文建立事件，無需模型連線。";
}

function applyTheme(mode) {
  document.documentElement.dataset.theme = mode;
  byId("theme").textContent = mode === "dark" ? "切換淺色" : "切換深色";
}

let theme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
try {
  const saved = localStorage.getItem("winter-news-theme");
  if (saved === "light" || saved === "dark") theme = saved;
} catch { /* storage may be disabled */ }
applyTheme(theme);
byId("theme").addEventListener("click", () => {
  theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(theme);
  try { localStorage.setItem("winter-news-theme", theme); } catch { /* optional persistence */ }
});
byId("analysis-mode").addEventListener("change", updateModeHint);
let searchTimer;
byId("search").addEventListener("input", (event) => {
  state.search = event.target.value;
  state.searchResults = null;
  const term = state.search.trim();
  const sequence = ++state.searchSequence;
  clearTimeout(searchTimer);
  renderEventList();
  if (!term) return;
  searchTimer = setTimeout(async () => {
    try {
      const result = await api("/api/events?q=" + encodeURIComponent(term));
      if (sequence !== state.searchSequence) return;
      state.searchResults = asList(result.events);
      renderEventList();
    } catch (error) {
      if (sequence === state.searchSequence && routeInfo().view === "feed") statusMessage("完整搜尋暫不可用，現顯示已載入的結果：" + errorMessage(error), true);
    }
  }, 200);
});
byId("today").textContent = new Intl.DateTimeFormat("zh-HK", { year: "numeric", month: "long", day: "numeric", weekday: "short", timeZone: "Asia/Hong_Kong" }).format(new Date());
api("/api/health").then((result) => {
  if (result.service !== "winter-news") throw new Error("unexpected service");
  const health = byId("health");
  health.replaceChildren(node("span", "status-dot"), document.createTextNode("本機服務在線"));
  health.classList.add("online");
}).catch(() => {
  const health = byId("health");
  health.replaceChildren(node("span", "status-dot"), document.createTextNode("服務未連線"));
  health.classList.add("offline");
});
window.addEventListener("hashchange", route);
route();
