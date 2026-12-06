import venueCatalog from "./venue-catalog.json" with { type: "json" };
import { bindPageLanguage, locale, setLanguage, t } from "./i18n.js";

/* 组装点。
 *
 * 这是唯一一个知道所有模块的地方——别处都只依赖自己需要的少数几个。所以
 * 「谁调谁」在这里一眼看得完，而各模块之间没有循环依赖（check_js.mjs 会验证）。
 */

import { $, $$, clear, el } from "./dom.js";
import { html, render } from "./html.js";
import { ApiError, api, post } from "./api.js";
import { applyTheme, canStartSearch, preferredTheme, state } from "./store.js";
import { readSearchView } from "./search-session.js";
import {
  compareSortValues, compareTitles, confirmDeletion, isDialogOpen, showSortDirection, titleSortKey, toast,
  wireDeleteConfirmation, wireRecentSearches, wireSortControl,
} from "./ui.js";
import { wireLog, clearLog, logError, renderSearchLog, writeLog } from "./log.js";
import {
  resumeRunningJob, openPageConnection, updateQueryButton, updateSearchButton, updateConnectionLabel,
  renderServiceLog, serviceDisconnected,
} from "./job.js";
import {
  wireResults, resetResults, refreshSearchResults, openPaperDetail, renderResults,
  papersByLanguage, searchYears, flushSearchResults, downloadText, exportRis, focusResultFilter,
  renderSearchOutcome, restoreResultView,
  setSearchProgress, siteLabel, setVenuePack, journalImpact, paperMetadata, renderMath,
} from "./results.js";
import { addNotice, clearNotices, formatFailure, renderNotices } from "./notices.js";
import {
  listLibrary, listSearches, loadCollections, refreshLibraryButton, removeCollectionEntries,
  recordSearch, createBackup, restoreBackup, saveEntry,
  organizeLibrary,
} from "./library.js";

/* ── 搜索补全 ─────────────────────────────────────────────────────── */

let suggestTimer = null;
let suggestSeq = 0;
let suggestItems = [];
let suggestIndex = -1;

function hideSuggestions() {
  const box = $("suggestions");
  if (!box) return;
  suggestSeq += 1;
  clearTimeout(suggestTimer);
  box.hidden = true;
  box.replaceChildren();
  $("topic")?.setAttribute("aria-expanded", "false");
  suggestItems = [];
  suggestIndex = -1;
}

function chooseSuggestion(index) {
  const item = suggestItems[index];
  if (!item) return;
  $("topic").value = item.text;
  updateQueryButton();
  hideSuggestions();
  $("topic").focus();
}

function renderSuggestions(items) {
  const box = $("suggestions");
  if (!box) return;
  suggestItems = items.slice(0, 8);
  suggestIndex = -1;
  if (!suggestItems.length) {
    hideSuggestions();
    return;
  }
  render(box, html`${suggestItems.map((item, index) => html`
    <button type="button" class="suggestion" data-index="${index}" role="option">
      ${item.text}
      ${item.hint ? html`<span class="suggestion-hint">${item.hint}</span>` : null}
    </button>`)}`);
  box.hidden = false;
  $("topic").setAttribute("aria-expanded", "true");
  box.querySelectorAll(".suggestion").forEach((button) => {
    button.addEventListener("click", () => chooseSuggestion(Number(button.dataset.index)));
  });
}

async function requestSuggestions(term) {
  const seq = ++suggestSeq;
  const local = listSearches().map(({ query }) => query)
    .filter((item) => item.toLowerCase().includes(term.toLowerCase()))
    .slice(0, 8)
    .map((text) => ({ text, hint: t("最近检索") }));
  let remote = [];
  if (term.length >= 2) {
    try {
      const data = await api(`/api/suggest?q=${encodeURIComponent(term)}`);
      remote = Array.isArray(data.items) ? data.items : [];
    } catch {
      remote = [];
    }
  }
  if (seq !== suggestSeq) return;
  const seen = new Set();
  const merged = [];
  for (const item of [...local, ...remote]) {
    const key = String(item.text || "").toLowerCase();
    if (key && !seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }
  renderSuggestions(merged);
}

function wireSuggestions() {
  const input = $("topic");
  const box = $("suggestions");
  if (!input || !box) return;
  input.addEventListener("input", () => {
    hideSuggestions();
    const term = input.value.trim();
    if (!term) {
      void requestSuggestions("");
      return;
    }
    suggestTimer = setTimeout(() => requestSuggestions(term), 180);
  });
  input.addEventListener("focus", () => {
    void requestSuggestions(input.value.trim());
  });
  input.addEventListener("keydown", (event) => {
    if (event.isComposing || event.keyCode === 229) return;
    const open = !box.hidden && suggestItems.length > 0;
    if (event.key === "Tab" && open) {
      event.preventDefault();
      chooseSuggestion(suggestIndex >= 0 ? suggestIndex : 0);
      return;
    }
    if (!open) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const delta = event.key === "ArrowDown" ? 1 : -1;
      suggestIndex = (suggestIndex + delta + suggestItems.length) % suggestItems.length;
      box.querySelectorAll(".suggestion").forEach((button, index) =>
        button.classList.toggle("active", index === suggestIndex));
    } else if (event.key === "Escape") {
      hideSuggestions();
    }
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".search-input-wrap")) hideSuggestions();
  });
}

function chosenSources() {
  return [...new Set(
    $$("#source-picker input[data-source]:checked").map((box) => box.dataset.source),
  )];
}

const CHINESE_TOPIC = /[\u3400-\u9fff]/;
const DOI_LINK = String.raw`https?://(?:dx\.)?doi\.org/`;
const DOI_TOKEN = String.raw`(10\.[0-9]{4,9}(?:/|%2f)[^\s。；，）］】」』”’]+)`;
const MARKED_DOI = new RegExp(String.raw`(${DOI_LINK}|\bdoi\s*[:：]\s*)${DOI_TOKEN}`, "gi");
const BARE_DOI = new RegExp(`^${DOI_TOKEN}$`, "i");
const DOI_CLOSERS = { ")": "(", "]": "[", "}": "{" };

function isDoiQuery(topic) {
  const matches = Array.from(topic.matchAll(MARKED_DOI));
  if (!matches.length) {
    const bare = BARE_DOI.exec(topic.replace(/^[\s(（\[［【{「『"“'‘]+|[\s。；，）］】」』”’]+$/g, ""));
    if (bare) matches.push([bare[0], "", bare[1]]);
  }
  const identifiers = new Set();
  for (const [, prefix, match] of matches) {
    let doi = match;
    if (/^https?:/i.test(prefix)) {
      doi = doi.split(/[?#]/, 1)[0];
      try {
        doi = decodeURIComponent(doi);
      } catch {
        // Keep a literal percent sign in a DOI.
      }
    }
    doi = doi.replace(/[.,;，。；"”'’]+$/, "");
    while (Object.hasOwn(DOI_CLOSERS, doi.at(-1))) {
      const closing = doi.at(-1);
      const opening = DOI_CLOSERS[closing];
      if (doi.split(closing).length <= doi.split(opening).length) break;
      doi = doi.slice(0, -1).replace(/[.,;]+$/, "");
    }
    if (/^10\.[0-9]{4,9}\/\S+$/.test(doi)) identifiers.add(doi.toLowerCase());
  }
  return identifiers.size === 1;
}

function topicLanguage(topic) {
  const cjk = CHINESE_TOPIC.test(topic);
  const latin = /[A-Za-z]/.test(topic);
  if (cjk && !latin) return "zh";
  if (latin && !cjk) return "en";
  return "mixed";
}

function apiSourcesFor(topic, sources) {
  if (isDoiQuery(topic)) {
    const indexes = ["openalex", "crossref"];
    const selected = sources.filter((name) => indexes.includes(name));
    return selected.length ? selected : indexes;
  }
  if (topicLanguage(topic) !== "zh") return sources;
  return sources.filter((name) => ["openalex", "crossref"].includes(name)
    || venueCatalog.venues[name]?.language === "zh");
}

let activeSearchController = null;
const SOURCE_SEARCH_TIMEOUT = 40000;
// Give the detailed Europe PMC request and its metadata fallback time to finish.
const EUROPE_PMC_SEARCH_TIMEOUT = 55000;

async function runApiSourcesLive(search, retrySource) {
  const { query: topic, years } = search;
  const sources = retrySource ? [retrySource] : search.sources;
  const [year_from, year_to] = years;
  const exactDoi = search.exactDoi;
  const setStatus = (message, ...args) => {
    if (exactDoi && message) setSearchProgress("按 DOI 精确查找 · {0}", { message, args });
    else setSearchProgress(message, ...args);
  };
  const controller = new AbortController();
  const activeSources = new Set();
  const cancelSource = searchId => post("/api/topic/cancel", { search_id: searchId }).catch(() => {});
  controller.signal.addEventListener("abort", () => {
    for (const searchId of activeSources) void cancelSource(searchId);
  }, { once: true });
  activeSearchController = controller;
  state.apiSearchRunning = true;
  if (retrySource) {
    delete search.sourceStatus[retrySource];
    delete search.sourceErrors[retrySource];
    delete search.timing.sourceMs[retrySource];
    search.resultsFinal = false;
  }
  updateSearchButton();
  renderNotices();
  if (retrySource) setStatus("正在重试 {0}…", siteLabel(retrySource));
  else setStatus("正在检索 {0} 个来源…", sources.length);

  let done = 0;
  let disconnected = false;
  const history = retrySource ? null : recordSearch(search);
  let rendering;
  let renderError;
  function queueResults() {
    const pending = refreshSearchResults(search);
    if (pending !== rendering) {
      rendering = pending;
      pending.catch(error => { renderError = error; });
    }
  }
  function reportSource(source, status, detail) {
    search.sourceStatus[source] = status;
    search.sourceErrors[source] = detail;
    renderSearchOutcome();
    const partial = status === "partial";
    renderNotices();
    if (partial) writeLog("WARNING [{0}] 仅返回部分结果。{1}", source, detail);
    else writeLog("ERROR [{0}] {1}", source, detail);
  }
  async function runSource(source, sourceIndex) {
      if (controller.signal.aborted) return;
      const searchId = crypto.randomUUID().replaceAll("-", "");
      activeSources.add(searchId);
      let page = source === "openalex" && !exactDoi ? 1 : null;
      const timeout = source === "europepmc" ? EUROPE_PMC_SEARCH_TIMEOUT : SOURCE_SEARCH_TIMEOUT;
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(timeout)]);
      const start = performance.now();
      try {
        do {
          const data = await post("/api/topic", {
            topic, sources: [source], search_id: searchId, year_from, year_to,
            ...(page === null ? {} : { openalex_page: page }),
          }, { signal });
          if (activeSearchController !== controller) return;
          const count = data.rows?.length || 0;
          if (count) {
            search.sourceBatches[sourceIndex].push(data.rows);
            search.sourceCounts[source] += count;
            queueResults();
          }
          const detail = data.source_errors?.[source];
          if (count || !detail) {
            if (page > 1) writeLog("INFO [{0}] 第 {1} 页 · {2} 条", source, page, count);
            else writeLog("INFO [{0}] {1} 条", source, count);
          }
          if (detail) {
            const english = data.source_errors_en?.[source];
            const sourceStatus = search.sourceCounts[source] ? "partial" : data.source_status?.[source] || "failed";
            reportSource(source, sourceStatus, { text: detail, en: english });
          }
          page = data.next_page ?? null;
        } while (page !== null);
        search.sourceStatus[source] ??= "complete";
      } catch (error) {
        if (activeSearchController !== controller || error?.name === "AbortError" || error?.aborted) return;
        if (error instanceof ApiError && error.status === 0) {
          disconnected = true;
          serviceDisconnected();
          controller.abort();
          return;
        }
        const timedOut = error?.name === "TimeoutError";
        if (timedOut) void cancelSource(searchId);
        const timeoutMessage = "来源响应超时，请稍后再试";
        reportSource(source, search.sourceCounts[source] ? "partial" : "failed",
          timedOut ? { message: timeoutMessage } : logError(error));
      } finally {
        activeSources.delete(searchId);
        search.timing.sourceMs[source] = performance.now() - start;
        done += 1;
        if (activeSearchController === controller && done === sources.length - 1) {
          const remaining = sources.find(name => !Object.hasOwn(search.timing.sourceMs, name));
          setStatus("已处理 {0}/{1} 个来源 · 等待 {2}…", done, sources.length, siteLabel(remaining));
        } else if (activeSearchController === controller && done < sources.length) {
          setStatus("已处理 {0}/{1} 个来源 · 继续等待…", done, sources.length);
        }
      }
  }

  const crossrefQueue = [];
  const requests = [];
  for (const source of sources) {
    const index = search.sources.indexOf(source);
    if (source === "crossref" || (source.startsWith("venue:") && venueCatalog.venues[source]?.provider !== "index")) {
      crossrefQueue.push([source, index]);
    } else {
      requests.push(runSource(source, index));
    }
  }
  async function runCrossrefQueue() {
    for (const [source, index] of crossrefQueue) {
      if (controller.signal.aborted) return;
      await runSource(source, index);
    }
  }
  try {
    await Promise.all([...requests, runCrossrefQueue()]);
    if (activeSearchController !== controller) return;
    flushSearchResults(search);
    if (!rendering) queueResults();
    await rendering?.catch(() => {});
    if (activeSearchController !== controller) return;
    if (disconnected) {
      setStatus("");
      return;
    }
    if (renderError) {
      addNotice(formatFailure("ScholarSpider", renderError.message), "warn");
      writeLog("WARNING [ScholarSpider] {0}", logError(renderError));
    }

    const rows = state.results?.rows || [];
    const found = rows.length;
    if (found) {
      setStatus("找到 {0} 条论文 · {1} 条有 PDF", found, rows.filter(row => row.pdf_url).length);
    } else if (state.browserJobRunning || state.browserJobPending) {
      setStatus("浏览器来源检索中…");
    } else {
      setStatus("");
    }
    writeLog("INFO 完成：{0} 条清单（未下载 PDF）", found);
  } finally {
    if (activeSearchController === controller) {
      activeSearchController = null;
      state.apiSearchRunning = false;
      updateSearchButton();
      renderNotices();
      if (history) void history.then(saved => showSearchHistoryOutcome(search, saved));
    }
  }
}

function makeSearch(query, sources, years, browserSites, browser = { rows: [] }) {
  return {
    query, sources, years, browserSites, browser, exactDoi: isDoiQuery(query), startedAt: new Date().toISOString(),
    sourceCounts: Object.fromEntries(sources.map(source => [source, 0])),
    sourceStatus: {},
    sourceErrors: {},
    sourceBatches: sources.map(() => []),
    timing: { sourceMs: {}, mergeMs: 0, merges: 0, renderMs: 0, renders: 0 },
  };
}

let yearSearchTimer;
function refineSearchYears() {
  clearTimeout(yearSearchTimer);
  const previous = state.searchMeta;
  if (!previous || isDoiQuery(previous.query)) return;
  yearSearchTimer = setTimeout(() => {
    if (previous !== state.searchMeta) return;
    const years = searchYears();
    if (years.every((year, index) => year === previous.years[index])) return;
    activeSearchController?.abort();
    const search = makeSearch(previous.query, previous.sources, years, previous.browserSites, previous.browser);
    for (const site of search.browserSites) {
      search.sourceStatus[site] = previous.sourceStatus[site];
      search.sourceCounts[site] = previous.sourceCounts[site];
      search.sourceErrors[site] = previous.sourceErrors[site];
    }
    state.searchMeta = search;
    clearNotices();
    if (search.sources.length) void runApiSourcesLive(search);
    else {
      saveSearchHistory(search);
      renderResults();
    }
  }, 180);
}

function saveSearchHistory(search) {
  void recordSearch(search).then(saved => showSearchHistoryOutcome(search, saved));
}

function showSearchHistoryOutcome(search, saved) {
  if (!saved && state.searchMeta === search && !state.serviceUnavailable) addNotice(t("无法保存这条历史记录"), "warn");
  else if (saved && $("search-history").open) renderHistory();
}

function submitQuick(saved) {
  const input = $("topic");
  const topic = input.value.trim();
  if (!canStartSearch(topic)) return;
  if (!topic) {
    toast(t("请先输入研究主题"), "err");
    input.focus();
    return;
  }
  const language = topicLanguage(topic);
  const savedSources = saved?.sources || [];
  const available = savedSources.filter(source => source !== "semantic-scholar");
  const retiredSources = Boolean(saved?.browserSites?.length) || available.length !== savedSources.length;
  const selectedSources = available.length ? available
    : retiredSources ? ["openalex", "crossref"] : chosenSources();
  const years = saved?.years ?? ["", ""];
  const sources = apiSourcesFor(topic, selectedSources);
  if (saved?.sources?.length || retiredSources) restoreSourceSelection(sources);
  if (!sources.length) {
    toast(language === "zh" ? t("中文主题请选择 OpenAlex 或 Crossref")
                            : t("请至少勾选一个开放接口来源"), "err");
    return;
  }
  activeSearchController?.abort();
  state.mergeMode = false;
  const search = makeSearch(topic, sources, years, []);
  state.searchMeta = search;
  hideSuggestions();
  resetResults(years);
  clearLog();
  clearNotices();
  if (retiredSources) addNotice(t("历史中的部分来源已停用，已改用可用的公开学术接口"), "info");
  setSearchProgress("");
  if ($("current-query")) $("current-query").textContent = topic;
  const skipped = selectedSources.filter((name) => !sources.includes(name));
  if (language === "zh" && skipped.length) {
    writeLog("INFO 中文主题：跳过 {0} 个英文接口", skipped.length);
  }
  void runApiSourcesLive(search);
}

function wireButtons() {
  $("theme-btn").addEventListener("click", () => {
    applyTheme(state.theme === "dark" ? "light" : "dark");
  });
  $("search-btn").addEventListener("click", () => submitQuick());
  $("notice-bar").addEventListener("click", (event) => {
    const source = event.target.closest("[data-retry-source]")?.dataset.retrySource;
    const search = state.searchMeta;
    if (!source || !search?.sources.includes(source) || search.sourceStatus[source] !== "failed"
        || state.apiSearchRunning || !canStartSearch(search.query)) return;
    void runApiSourcesLive(search, source);
    $("search-status").focus({ preventScroll: true });
  });
  $("topic").addEventListener("input", updateQueryButton);
  $("topic").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      submitQuick();
    }
  });
}

function sourceOption(source) {
  const label = siteLabel(source);
  const venue = venueCatalog.venues[source];
  const crossref = venue && venue.provider !== "index";
  const checkbox = el("input", { type: "checkbox", dataset: { source } });
  return el("label", {
    title: crossref ? `${label} · Crossref` : null,
  }, checkbox, label);
}

function renderSourceOptions() {
  const existingApis = new Set($$("#api-sources input").map(box => box.dataset.source));
  const subjectApis = new Set(Object.values(API_PRESETS).flat().filter(source => !existingApis.has(source)));
  $("api-sources").append(...[...subjectApis].map(sourceOption));
}

function sourceAvailable(source) {
  return locale() !== "en" || venueCatalog.venues[source]?.language !== "zh";
}

function renderVenueOptions() {
  const venues = Object.keys(venueCatalog.venues)
    .filter(sourceAvailable)
    .sort((a, b) => siteLabel(a).localeCompare(siteLabel(b), "en"));
  $("pack-venues").replaceChildren(...venues.map(sourceOption));
  SOURCE_PRESETS.all = $$("#source-picker input[data-source]").map(box => box.dataset.source);
}

function updateSourceSummary() {
  const names = chosenSources().map(siteLabel);
  const limit = names.length > 3 ? 2 : 3;
  const extra = Math.max(0, names.length - limit);
  const separator = locale() === "en" ? ", " : "、";
  const preview = names.slice(0, limit).join(separator) || t("未选择");
  $("source-preview").textContent = preview;
  $("source-preview").title = preview;
  const overflow = $("source-overflow");
  overflow.hidden = extra === 0;
  overflow.textContent = extra ? `+${extra}` : "";
  overflow.setAttribute("aria-label", t("另有 {0} 个来源", extra));
}

function setSelectedSources(names) {
  const wanted = new Set(names);
  for (const box of $$("#source-picker input[data-source]")) {
    box.checked = wanted.has(box.dataset.source);
  }
}

const API_PRESETS = {
  ...venueCatalog.apiPresets,
  default: $$("#api-sources input").filter((input) => input.defaultChecked)
    .map((input) => input.dataset.source),
};
const SOURCE_PRESETS = Object.fromEntries(Object.entries(venueCatalog.packs).map(([pack, venues]) => [
  pack, [...new Set([...API_PRESETS[pack], ...venues])],
]));

let activePack = "default";

function updatePresetLabel() {
  const menu = $("preset-menu");
  const shortLabelKey = locale() === "en" ? "shortLabelEn" : "shortLabelZh";
  let label = t("自选来源");
  let shortLabel;
  for (const button of $$("[data-preset]", menu)) {
    const selected = button.dataset.preset === activePack;
    button.setAttribute("aria-pressed", String(selected));
    if (selected) {
      label = button.textContent.trim();
      shortLabel = button.dataset[shortLabelKey];
    }
  }
  $("active-preset").textContent = shortLabel || label;
  const summary = menu.querySelector("summary");
  summary.title = label;
  summary.setAttribute("aria-label", t("当前学科包：{0}", label));
}

function applyPack(pack) {
  setSelectedSources(SOURCE_PRESETS[pack].filter(sourceAvailable));
  activePack = pack;
  setVenuePack(activePack);
  updatePresetLabel();
  updateSourceSummary();
}

function restoreSourceSelection(sources) {
  setSelectedSources(sources);
  // Older histories can contain source IDs that have no checkbox.
  updateSourceSelection(sources);
}

function updateSourceSelection(sources = chosenSources()) {
  const wanted = new Set(sources);
  activePack = Object.keys(SOURCE_PRESETS).find(pack => {
    const preset = SOURCE_PRESETS[pack].filter(sourceAvailable);
    return preset.length === wanted.size && preset.every(source => wanted.has(source));
  }) ?? null;
  setVenuePack(activePack);
  updatePresetLabel();
  updateSourceSummary();
}

function wireSourcePreset() {
  const menu = $("preset-menu");
  if (!menu) return;
  let packScrollY = 0;
  menu.querySelector("summary")?.addEventListener("pointerdown", () => {
    packScrollY = window.scrollY;
  });
  for (const button of $$("#preset-menu [data-preset]")) {
    button.addEventListener("click", () => {
      applyPack(button.dataset.preset);
      menu.open = false;
      menu.querySelector("summary").focus({ preventScroll: true });
      // Closing the menu can scroll the page when the focused button leaves
      // the viewport; keep the reading position fixed.
      requestAnimationFrame(() => window.scrollTo(0, packScrollY));
      setTimeout(() => window.scrollTo(0, packScrollY), 0);
    });
  }
  document.addEventListener("click", (event) => {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
}

let collectionsReadError = "";
const collectionSelection = { library: null, history: null };
let organizingLibrary = false;

function syncCollectionSelection(kind, all) {
  const selected = collectionSelection[kind];
  const toggle = $(`${kind}-select`);
  toggle.disabled = !all.length && !selected;
  $(`${kind}-clear`).disabled = !all.length;
  toggle.textContent = t(selected ? "结束选择" : "选择");
  toggle.setAttribute("aria-expanded", String(Boolean(selected)));
  $(`${kind}-selection`).hidden = !selected;
  if (selected) {
    const keys = new Set(all.map(entry => entry.key));
    for (const key of selected) if (!keys.has(key)) selected.delete(key);
    $(`${kind}-selected`).textContent = t("已选 {0} 项", selected.size);
    $(`${kind}-delete-selected`).disabled = !selected.size;
  }
  if (kind === "library") $("library-organize-fields").disabled = !selected?.size || organizingLibrary;
}

function collectionCheckbox(kind, all, key, label) {
  const selected = collectionSelection[kind];
  if (!selected) return null;
  const box = el("input", { type: "checkbox", class: "collection-check",
    "aria-label": t("选择 {0}", label), onchange: () => {
      if (box.checked) selected.add(key);
      else selected.delete(key);
      syncCollectionSelection(kind, all);
    } });
  box.checked = selected.has(key);
  return box;
}

function makeCollectionRowSelectable(item, box) {
  item.classList.add("collection-selectable");
  item.addEventListener("click", event => {
    if (event.target.closest("label, input, a, button") || !window.getSelection()?.isCollapsed) return;
    box.click();
  });
}

function wireCollectionSelection(kind, dialog, render) {
  const toggle = $(`${kind}-select`);
  toggle.onclick = () => {
    collectionSelection[kind] = collectionSelection[kind] ? null : new Set();
    render();
  };
  dialog.addEventListener("close", () => { collectionSelection[kind] = null; });

  const clearButton = $(`${kind}-clear`);
  const deleteSelected = $(`${kind}-delete-selected`);
  let deleting = false;
  async function remove(keys, message) {
    if (deleting || !await confirmDeletion(message)) return;
    deleting = true;
    deleteSelected.disabled = clearButton.disabled = true;
    const removed = await removeCollectionEntries(kind, keys);
    deleting = false;
    if (removed) collectionSelection[kind] = null;
    render();
    if (!removed) toast(t("删除失败，请检查本机数据目录"), "err");
    else {
      if (kind === "library") renderResults();
      if (dialog.open) (toggle.disabled ? $(`${kind}-close`) : toggle).focus();
    }
  }
  deleteSelected.onclick = () => {
    const keys = [...(collectionSelection[kind] || [])];
    if (keys.length) void remove(keys, t("删除所选的 {0} 项？", keys.length));
  };
  clearButton.onclick = () => remove(null, t(kind === "library" ? "删除全部收藏？" : "删除全部检索记录？"));
}

function renderLibrary() {
  const body = $("library-body");
  if (!body) return;
  clear(body);
  $("library-backup").disabled = Boolean(collectionsReadError);
  if (collectionsReadError) {
    syncCollectionSelection("library", []);
    $("library-export").disabled = true;
    body.append(el("p", { class: "library-empty", role: "alert", text: collectionsReadError }));
    return;
  }
  const all = listLibrary();
  syncCollectionSelection("library", all);
  const tag = $("library-tag");
  const chosen = tag.value;
  clear(tag);
  tag.append(el("option", { value: "", text: t("全部标签") }));
  for (const value of [...new Set(all.flatMap(entry => entry.tags || []))].sort()) tag.append(el("option", { value, text: value }));
  tag.value = [...tag.options].some(option => option.value === chosen) ? chosen : "";
  const group = $("library-group");
  const groupValue = group.value;
  clear(group);
  group.append(el("option", { value: "", text: t("全部分组") }));
  for (const value of [...new Set(all.map(entry => entry.group).filter(Boolean))].sort()) {
    group.append(el("option", { value, text: value }));
  }
  group.value = [...group.options].some(option => option.value === groupValue) ? groupValue : "";
  const query = $("library-search").value.trim().toLowerCase();
  const items = all.filter(entry => (!tag.value || entry.tags?.includes(tag.value)) &&
    (!group.value || entry.group === group.value) &&
    [entry.row?.title, entry.row?.authors, entry.row?.venue, entry.row?.abstract, entry.note, ...(entry.tags || [])].join(" ").toLowerCase().includes(query));
  const order = $("library-sort").value;
  const direction = $("library-sort-direction").dataset.direction;
  const value = {
    saved: entry => entry.savedAt,
    date: entry => entry.row?.date,
    cited: entry => entry.row?.citation_count == null ? null : Number(entry.row.citation_count),
    jif: entry => journalImpact(entry.row || {})?.value,
  }[order];
  if (order === "title") {
    items.sort((a, b) => compareTitles(titleSortKey(a.row?.title), titleSortKey(b.row?.title), direction));
  } else {
    items.sort((a, b) => compareSortValues(value(a), value(b), direction));
  }
  $("library-export").disabled = !all.length;
  if (!items.length) {
    body.append(el("p", { class: "library-empty", text: t(all.length ? "没有匹配的收藏" : "尚无收藏。点论文旁的「收藏」即可添加。") }));
    return;
  }
  for (const entry of papersByLanguage(items, entry => entry.row)) {
    const row = entry.row || {};
    const item = el("div", { class: "library-item" });
    const title = el("strong", { text: row.title || entry.key });
    renderMath(title);
    const box = collectionCheckbox("library", all, entry.key, row.title || entry.key);
    item.append(box ? el("label", { class: "collection-title" }, box, title) : title, paperMetadata(row));
    if (entry.group) item.append(el("div", { class: "hint", text: t("分组：{0}", entry.group) }));
    if (entry.tags?.length) {
      item.append(el("div", { class: "hint", text: t("标签：{0}", entry.tags.join("、")) }));
    }
    if (entry.note) item.append(el("div", { class: "library-note", text: entry.note }));
    body.append(item);
    if (box) {
      makeCollectionRowSelectable(item, box);
      continue;
    }
    const actions = el("div", { class: "paper-links" });
    actions.append(el("button", {
      class: "btn subtle small", text: t("详情"),
      onclick: () => openPaperDetail(row),
    }));
    const editor = el("details", { class: "library-editor" });
    const tags = el("input", { value: (entry.tags || []).join(", "), placeholder: t("标签（逗号分隔）"), "aria-label": t("标签（逗号分隔）") });
    const note = el("textarea", { value: entry.note || "", placeholder: t("笔记"), "aria-label": t("笔记"), rows: 3 });
    editor.append(el("summary", { class: "btn subtle small", text: t("编辑标签和笔记") }), tags, note, el("button", { class: "btn primary small", text: t("保存修改"), onclick: async event => {
      const button = event.currentTarget;
      button.disabled = true;
      if (await saveEntry(row, { tags: tags.value.split(/[,，]/), note: note.value })) renderLibrary();
      else { button.disabled = false; toast(t("收藏写入失败，请检查本机数据目录"), "err"); }
    }}));
    actions.append(el("button", {
      class: "btn subtle small", text: t("取消收藏"),
      onclick: async (event) => {
        const button = event.currentTarget;
        if (!await confirmDeletion(t("取消收藏这篇论文？"))) return;
        button.disabled = true;
        if (!await removeCollectionEntries("library", [entry.key])) {
          button.disabled = false;
          toast(t("收藏删除失败，请检查本机数据目录"), "err");
          return;
        }
        renderLibrary();
        renderResults();
        $("library-close").focus();
      },
    }));
    item.append(actions, editor);
  }
}

function wireLibrary() {
  const dialog = $("library");
  if (!dialog) return;
  wireCollectionSelection("library", dialog, renderLibrary);
  $("library-search").addEventListener("input", renderLibrary);
  wireSortControl("library-sort", renderLibrary);
  $("library-tag").addEventListener("change", renderLibrary);
  $("library-group").addEventListener("change", renderLibrary);
  const operation = $("library-operation");
  const value = $("library-organize-value");
  const updateField = () => {
    const label = t(operation.value === "group" ? "分组名称" : "标签（逗号分隔）");
    value.hidden = operation.value === "ungroup";
    value.required = !value.hidden;
    value.placeholder = label;
    value.setAttribute("aria-label", label);
  };
  operation.addEventListener("change", updateField);
  updateField();
  $("library-organize-form").addEventListener("submit", async event => {
    event.preventDefault();
    const selected = collectionSelection.library;
    if (!selected?.size || organizingLibrary) return;
    const text = value.value.trim();
    const mode = operation.value;
    const changes = mode === "group" ? { group: text } : mode === "ungroup"
      ? { group: "" } : { [mode]: text.split(/[,，]/).map(tag => tag.trim()).filter(Boolean) };
    if (mode !== "ungroup" && !(changes.group || changes[mode]?.length)) return;
    organizingLibrary = true;
    syncCollectionSelection("library", listLibrary());
    const ok = await organizeLibrary([...selected], changes);
    organizingLibrary = false;
    if (ok && collectionSelection.library === selected) value.value = "";
    renderLibrary();
    toast(t(ok ? "已更新收藏" : "收藏写入失败，请检查本机数据目录"), ok ? "ok" : "err");
  });
  $("library-btn")?.addEventListener("click", async () => {
    await refreshCollections();
    if (isDialogOpen()) return;
    renderLibrary();
    dialog.showModal();
  });
  $("library-close")?.addEventListener("click", () => dialog.close());
  $("library-export").addEventListener("click", () => exportRis(listLibrary().map(entry => entry.row)));
  $("library-backup").addEventListener("click", async () => {
    try {
      const data = await createBackup();
      downloadText("scholarspider-backup.json", JSON.stringify(data, null, 2), "application/json");
    } catch {
      toast(t("无法导出收藏和历史备份"), "err");
    }
  });
  const input = $("library-backup-file");
  $("library-restore").addEventListener("click", () => input.click());
  input.addEventListener("change", async () => {
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    try {
      await restoreBackup(JSON.parse(await file.text()));
      collectionsReadError = "";
      renderLibrary();
      renderResults();
      toast(t("已恢复备份，已存在的条目保留原内容"), "ok");
    } catch (error) {
      toast(error instanceof SyntaxError ? t("收藏备份格式无效") : error.message, "err");
    }
  });
  dialog.addEventListener("close", () => { $("library-actions").open = false; });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  refreshLibraryButton();
}

function renderHistory() {
  const dialog = $("search-history");
  const body = $("history-body");
  clear(body);
  if (collectionsReadError) {
    syncCollectionSelection("history", []);
    body.append(el("p", { role: "alert", text: collectionsReadError }));
    return;
  }
  const all = listSearches();
  syncCollectionSelection("history", all);
  const queryFilter = $("history-search").value.trim().toLowerCase();
  const entries = all.filter(entry => entry.query.toLowerCase().includes(queryFilter));
  const order = $("history-sort").value;
  const direction = $("history-sort-direction").dataset.direction;
  const field = order === "title" ? "query" : "savedAt";
  entries.sort(order === "title"
    ? (a, b) => compareTitles(titleSortKey(a.query), titleSortKey(b.query), direction)
    : (a, b) => compareSortValues(a[field], b[field], direction));
  if (!entries.length) {
    body.append(el("p", { text: t(all.length ? "没有匹配的历史记录" : "还没有检索记录。") }));
    return;
  }
  for (const entry of entries) {
    const { query, savedAt, years } = entry;
    const box = collectionCheckbox("history", all, entry.key, query);
    const search = box ? el("label", { class: "collection-title history-query" }, box, query) : el("button", {
      class: "btn subtle history-query",
      type: "button", text: query,
      dataset: { historyQuery: "" },
      onclick: () => {
        $("topic").value = query;
        dialog.close();
        submitQuick(entry);
      },
    });
    const timestamp = Date.parse(savedAt);
    const item = el("div", { class: "history-item" }, search);
    if (entry.sources?.length) item.append(el("span", { class: "history-sources", text: entry.sources.map(siteLabel).join(" · ") }));
    if (years?.some(Boolean)) item.append(el("span", { class: "hint", text: years.join("–") }));
    if (Number.isFinite(timestamp)) {
      item.append(el("time", {
        class: "hint",
        datetime: savedAt,
        text: new Date(timestamp).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }),
      }));
    }
    if (box) makeCollectionRowSelectable(item, box);
    else item.append(el("button", {
      class: "btn subtle small", type: "button", text: t("删除"),
      "aria-label": t("删除检索记录 {0}", query),
      onclick: async (event) => {
        const button = event.currentTarget;
        if (!await confirmDeletion(t("删除这条检索记录？"))) return;
        button.disabled = true;
        if (!await removeCollectionEntries("history", [entry.key])) {
          button.disabled = false;
          toast(t("无法删除这条历史记录"), "err");
          return;
        }
        renderHistory();
        $("history-close").focus();
      },
    }));
    body.append(item);
  }
  updateSearchButton();
}

function wireHistory() {
  const dialog = $("search-history");
  wireCollectionSelection("history", dialog, renderHistory);
  $("history-search").addEventListener("input", renderHistory);
  wireSortControl("history-sort", renderHistory);
  $("history-btn").addEventListener("click", async () => {
    await refreshCollections();
    if (isDialogOpen()) return;
    renderHistory();
    dialog.showModal();
  });
  $("history-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}

async function refreshCollections() {
  try {
    await loadCollections();
    collectionsReadError = "";
    if (state.results) renderResults();
  } catch (error) {
    collectionsReadError = error.message;
  }
}

function wireLegal() {  const dialog = $("legal");
  if (!dialog) return;
  const titles = {
    disclaimer: t("免责声明"), nonprofit: t("非盈利声明"), compliance: t("合法合规说明"),
  };
  const panels = $$("[data-legal-panel]");
  for (const button of $$("[data-legal]")) {
    button.addEventListener("click", () => {
      const name = button.dataset.legal;
      for (const panel of panels) panel.hidden = panel.dataset.legalPanel !== name;
      $("legal-title").textContent = titles[name] || t("声明");
      if (!dialog.open) dialog.showModal();
    });
  }
  $("legal-close").addEventListener("click", () => dialog.close());
  $("legal-ok").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}

function wireHelp() {
  const dialog = $("help");
  const content = dialog.querySelector(".help-content");
  const pages = $$(".help-page", content);
  const jump = $("help-jump");
  const previous = $("help-prev");
  const next = $("help-next");
  let current = 0;

  function showPage(index, focus = false) {
    pages[current].hidden = true;
    current = index;
    const page = pages[current];
    page.hidden = false;
    jump.value = String(current);
    previous.disabled = current === 0;
    next.disabled = current === pages.length - 1;
    $("help-page-number").textContent = t("第 {0} 页，共 {1} 页", current + 1, pages.length);
    content.scrollTop = 0;
    if (focus) page.querySelector("h4").focus({ preventScroll: true });
  }

  $("help-btn").addEventListener("click", () => {
    showPage(0);
    if (!dialog.open) dialog.showModal();
  });
  previous.addEventListener("click", () => showPage(current - 1, true));
  next.addEventListener("click", () => showPage(current + 1, true));
  jump.addEventListener("change", () => showPage(Number(jump.value), true));
  for (const example of $$("[data-help-example]", dialog)) {
    example.addEventListener("click", () => {
      const topic = $("topic");
      topic.value = example.textContent.trim();
      applyPack(example.closest("[data-example-subject]").dataset.exampleSubject);
      dialog.close();
      submitQuick();
      $("search-btn").scrollIntoView({ block: "nearest" });
    });
  }
  $("help-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}

function wireDropdowns() {
  const dropdowns = $$(".dropdown");
  for (const dropdown of dropdowns) {
    const summary = dropdown.querySelector("summary");
    const close = () => {
      dropdown.open = false;
      summary.focus({ preventScroll: true });
    };
    dropdown.addEventListener("click", (event) => {
      if (event.target.closest(".dropdown-panel button")) close();
    });
    dropdown.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !dropdown.open) return;
      event.preventDefault();
      close();
    });
  }
  document.addEventListener("pointerdown", (event) => {
    for (const dropdown of dropdowns) {
      if (!dropdown.contains(event.target)) dropdown.open = false;
    }
  });
}

function wireDisplaySettings() {
  const language = $("ui-language");
  const textSize = $("ui-text-size");
  const showLanguage = bindPageLanguage(document);
  const languageKey = "scholarspider.language";
  const sizeKey = "scholarspider.text-size";
  const read = (key) => {
    try { return localStorage.getItem(key); } catch { return null; }
  };
  const save = (key, value) => {
    try { localStorage.setItem(key, value); } catch { /* Keep the setting for this page. */ }
  };
  const markSelected = (menu, value) => {
    for (const option of $$("button[value]", menu)) {
      option.setAttribute("aria-pressed", String(option.value === value));
    }
  };
  const applyLanguage = (value) => {
    const sources = chosenSources();
    setLanguage(value);
    markSelected(language, locale());
    showLanguage();
    for (const button of $$(".sort-direction")) showSortDirection(button);
    renderVenueOptions();
    if (activePack) applyPack(activePack);
    else restoreSourceSelection(sources.filter(sourceAvailable));
  };
  const applySize = (value) => {
    const size = value === "large" || value === "extra-large" ? value : "standard";
    markSelected(textSize, size);
    document.documentElement.dataset.textSize = size;
  };
  applyLanguage(read(languageKey));
  applySize(read(sizeKey));
  language.addEventListener("click", (event) => {
    const option = event.target.closest("button[value]");
    if (!option) return;
    applyLanguage(option.value);
    save(languageKey, locale());
    applyTheme(state.theme);
    updateConnectionLabel();
    updateSearchButton();
    refreshLibraryButton();
    renderNotices();
    for (const [id, label] of [
      ["result-year-from", "不限起始年"],
      ["result-year-to", "不限结束年"],
    ]) {
      const first = $(id)?.options[0];
      if (first) first.textContent = t(label);
    }
    renderResults();
    if ($("library").open) renderLibrary();
    renderSearchLog();
    renderServiceLog();
    hideSuggestions();
  });
  textSize.addEventListener("click", (event) => {
    const option = event.target.closest("button[value]");
    if (!option) return;
    applySize(option.value);
    save(sizeKey, option.value);
  });
}

function wireClosePage() {
  const key = "scholarspider.skip-close-reminder";
  const dialog = $("close-page-dialog");
  const skipOption = $("skip-close-reminder");
  const restore = $("restore-close-reminder");
  const host = window.scholarSpiderWindowId ? window.chrome.webview : null;

  function showReminder() {
    if (dialog.open) return;
    dialog.returnValue = "";
    skipOption.checked = false;
    dialog.showModal();
  }

  if (host) {
    // An already-open window may still be using the previous launcher.
    const usesPageDialog = window.scholarSpiderCloseBridge;
    restore.hidden = !window.scholarSpiderSkipCloseReminder;
    restore.addEventListener("click", () => host.postMessage("restore-close-reminder"));
    // Send the native command during submission so a background window
    // does not have to wait for the dialog's queued close event.
    dialog.querySelector("form").addEventListener("submit", (event) => {
      if (event.submitter?.value !== "close") {
        host.postMessage("cancel-close");
      } else {
        host.postMessage(skipOption.checked ? "confirm-close-and-skip" : "confirm-close");
      }
    });
    dialog.addEventListener("cancel", () => host.postMessage("cancel-close"));
    host.addEventListener("message", ({ data }) => {
      if (data === "show-close-dialog") {
        showReminder();
        if (dialog.open) host.postMessage("close-dialog-shown");
      }
      if (data === "close-reminder-skipped") restore.hidden = false;
      if (data === "close-reminder-enabled" || data === "close-reminder-restored") {
        restore.hidden = true;
      }
      if (data === "close-reminder-save-failed") {
        toast(t("无法保存关闭提醒设置，请重试"), "warn");
      }
    });
    if (usesPageDialog) host.postMessage("close-dialog-ready");
    return;
  }

  let skipping = false;
  try {
    skipping = localStorage.getItem(key) === "yes";
  } catch {
    // Storage can be disabled by browser privacy settings.
  }
  restore.hidden = !skipping;

  function setSkipping(value) {
    skipping = value;
    restore.hidden = !value;
  }

  function saveSkipping(value) {
    try {
      localStorage.setItem(key, value ? "yes" : "no");
    } catch {
      toast(t("浏览器未能保存关闭提醒设置"), "warn");
      return;
    }
    setSkipping(value);
  }

  restore.addEventListener("click", () => saveSkipping(false));
  window.addEventListener("storage", (event) => {
    if (event.key === key) setSkipping(event.newValue === "yes");
  });

  window.addEventListener("beforeunload", (event) => {
    if (!skipping && navigator.userActivation?.hasBeenActive !== false) {
      // Browser-owned confirmation. Its message is controlled by the browser.
      event.preventDefault();
      event.returnValue = true;
    }
  });
}

const SHORTCUTS = {
  k: focusResultFilter,
  l: () => {
    $("log").closest("details").open = true;
    $("log").focus();
  },
  d: () => applyTheme(state.theme === "dark" ? "light" : "dark"),
};

function wireShortcuts() {
  document.addEventListener("keydown", (event) => {
    // Esc 归原生 <dialog> 自己管；它开着的时候不要抢它的按键。
    if (event.key === "Escape" || isDialogOpen()) return;
    if (!(event.ctrlKey || event.metaKey)) return;
    const handler = SHORTCUTS[event.key.toLowerCase()];
    if (!handler) return;
    event.preventDefault();
    handler();
  });
}

async function boot() {
  renderSourceOptions();
  wireDisplaySettings();
  wireDropdowns();
  applyTheme(preferredTheme());
  wireClosePage();
  wireDeleteConfirmation();
  wireHelp();
  wireLog();
  wireResults(refineSearchYears);
  wireButtons();
  wireSuggestions();
  for (const input of $$('input[type="search"]')) wireRecentSearches(input);
  $("source-picker").addEventListener("change", () => updateSourceSelection());
  wireSourcePreset();
  wireLibrary();
  wireHistory();
  wireLegal();
  wireShortcuts();
  void refreshCollections();
  const view = await readSearchView();
  if (view && !state.searchMeta) {
    const saved = view.search;
    const sources = saved.sources.filter(source => source !== "semantic-scholar");
    delete saved.sourceStatus["semantic-scholar"];
    delete saved.sourceErrors["semantic-scholar"];
    delete saved.sourceCounts["semantic-scholar"];
    state.searchMeta = { ...makeSearch(saved.query, sources, saved.years, saved.browserSites), ...saved, sources };
    state.results = view.results;
    state.searchMeta.restoredRows = view.results?.rows || [];
    $("topic").value = saved.query;
    $("current-query").textContent = saved.query;
    for (const source of [...sources, ...saved.browserSites]) {
      if (!["complete", "failed", "partial", "blocked", "stopped"].includes(saved.sourceStatus[source])) {
        saved.sourceStatus[source] = saved.sourceCounts[source] > 0 ? "partial" : "stopped";
      }
    }
    restoreResultView(view);
    renderNotices();
  } else {
    renderResults();
  }
  try {
    await resumeRunningJob(view?.browserJobId);
  } catch {
    // The event stream can still report the active browser job.
  } finally {
    openPageConnection();
  }
}

boot();
