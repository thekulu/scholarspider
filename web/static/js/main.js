import { bindPageLanguage, locale, setLanguage, t } from "./i18n.js";

/* 组装点。
 *
 * 这是唯一一个知道所有模块的地方——别处都只依赖自己需要的少数几个。所以
 * 「谁调谁」在这里一眼看得完，而各模块之间没有循环依赖（check_js.mjs 会验证）。
 */

import { $, $$, clear, el } from "./dom.js";
import { html, render } from "./html.js";
import { api, post } from "./api.js";
import { applyTheme, preferredTheme, searchRunning, state } from "./store.js";
import { readSearchView } from "./search-session.js";
import { toast, isDialogOpen } from "./ui.js";
import { wireLog, clearLog, logError, renderSearchLog, writeLog } from "./log.js";
import {
  startJob, resumeRunningJob, openPageConnection, updateSearchButton, updateConnectionLabel,
  renderServiceLog,
} from "./job.js";
import {
  wireResults, resetResults, refreshSearchResults, openPaperDetail, renderResults,
  defaultResultLanguage, searchYears, flushSearchResults, downloadText, exportRis, focusResultFilter,
  renderSearchOutcome, restoreResultView,
  setSearchProgress,
} from "./results.js";
import { addNotice, clearNotices, formatFailure, renderNotices } from "./notices.js";
import {
  listLibrary, listSearches, loadCollections, refreshLibraryButton, removeEntry, removeSearch,
  recordSearch, createBackup, restoreBackup,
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
    clearTimeout(suggestTimer);
    const term = input.value.trim();
    if (term.length < 1) {
      hideSuggestions();
      return;
    }
    suggestTimer = setTimeout(() => requestSuggestions(term), 180);
  });
  input.addEventListener("focus", () => {
    if (input.value.trim()) requestSuggestions(input.value.trim());
  });
  input.addEventListener("keydown", (event) => {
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
  return sources.filter((name) => ["openalex", "crossref"].includes(name));
}

function browserSitesFor(topic, sites) {
  return isDoiQuery(topic) || topicLanguage(topic) === "en" ? [] : sites;
}

let activeSearchController = null;
const SOURCE_SEARCH_TIMEOUT = 40000;

async function runApiSourcesLive(search) {
  const { query: topic, sources, years } = search;
  const [year_from, year_to] = years;
  const exactDoi = search.exactDoi;
  const setStatus = (message) => {
    setSearchProgress(exactDoi && message ? t("按 DOI 精确查找 · {0}", message) : message);
  };
  const controller = new AbortController();
  const searchId = crypto.randomUUID().replaceAll("-", "");
  controller.signal.addEventListener("abort", () => {
    void post("/api/topic/cancel", { search_id: searchId }).catch(() => {});
  }, { once: true });
  activeSearchController = controller;
  state.apiSearchRunning = true;
  updateSearchButton();
  setStatus(t("正在检索 {0} 个来源…", sources.length));

  let done = 0;
  let rendering;
  let renderError;
  function queueResults() {
    const pending = refreshSearchResults(search);
    if (pending !== rendering) {
      rendering = pending;
      pending.catch(error => { renderError = error; });
    }
  }
  function reportSource(source, status, detail, logDetail) {
    search.sourceStatus[source] = status;
    search.sourceErrors[source] = detail;
    renderSearchOutcome();
    const partial = status === "partial";
    addNotice(formatFailure(source, detail), partial ? "warn" : "err");
    if (partial) writeLog("WARNING [{0}] 仅返回部分结果。{1}", source, logDetail);
    else writeLog("ERROR [{0}] {1}", source, logDetail);
  }
  try {
    await Promise.all(sources.map(async (source, sourceIndex) => {
      let page = source === "openalex" && !exactDoi ? 1 : null;
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(SOURCE_SEARCH_TIMEOUT)]);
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
          if (page > 1) writeLog("INFO [{0}] 第 {1} 页 · {2} 条", source, page, count);
          else writeLog("INFO [{0}] {1} 条", source, count);
          if (data.source_errors?.[source]) {
            const detail = data.source_errors[source];
            const english = data.source_errors_en?.[source];
            const sourceStatus = search.sourceCounts[source] ? "partial" : data.source_status?.[source] || "failed";
            reportSource(source, sourceStatus, locale() === "en" ? english || detail : detail,
              { text: detail, en: english });
          }
          page = data.next_page ?? null;
        } while (page !== null);
        search.sourceStatus[source] ??= "complete";
      } catch (error) {
        if (activeSearchController !== controller || error?.name === "AbortError" || error?.aborted) return;
        const timedOut = error?.name === "TimeoutError";
        const timeoutMessage = "来源响应超时，请稍后再试";
        const detail = timedOut ? t(timeoutMessage) : String(error.message || "");
        reportSource(source, search.sourceCounts[source] ? "partial" : "failed",
          detail, timedOut ? { message: timeoutMessage } : logError(error));
      } finally {
        search.timing.sourceMs[source] = performance.now() - start;
        done += 1;
        if (activeSearchController === controller && done < sources.length) {
          setStatus(t("已处理 {0}/{1} 个来源 · 继续等待…", done, sources.length));
        }
      }
    }));
    if (activeSearchController !== controller) return;
    flushSearchResults(search);
    if (!rendering) queueResults();
    await rendering?.catch(() => {});
    if (activeSearchController !== controller) return;
    if (renderError) {
      addNotice(formatFailure("ScholarSpider", renderError.message), "warn");
      writeLog("WARNING [ScholarSpider] {0}", logError(renderError));
    }

    const rows = state.results?.rows || [];
    const found = rows.length;
    if (found) {
      setStatus(t("找到 {0} 条论文 · {1} 条有 PDF", found, rows.filter(row => row.pdf_url).length));
    } else if (state.browserJobRunning || state.browserJobPending) {
      setStatus(t("浏览器来源检索中…"));
    } else {
      setStatus("");
    }
    writeLog("INFO 完成：{0} 条清单（未下载 PDF）", found);
  } finally {
    if (activeSearchController === controller) {
      activeSearchController = null;
      state.apiSearchRunning = false;
      updateSearchButton();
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
    saveSearchHistory(search);
    if (search.sources.length) void runApiSourcesLive(search);
    else renderResults();
  }, 180);
}

function chosenBrowserSites() {
  return [...document.querySelectorAll("#browser-sources input[type=checkbox]:checked")]
    .map((box) => box.dataset.site)
    .filter(Boolean);
}

function saveSearchHistory(search) {
  void recordSearch(search).then((saved) => {
    if (!saved) addNotice(t("无法保存这条历史记录"), "warn");
    else if ($("search-history").open) renderHistory();
  });
}

function submitQuick(saved) {
  if (searchRunning()) return;

  const input = $("topic");
  const topic = input.value.trim();
  if (!topic) {
    toast(t("请先输入研究主题"), "err");
    input.focus();
    return;
  }
  const language = topicLanguage(topic);
  const selectedSources = saved?.sources?.length || saved?.browserSites?.length
    ? saved.sources : chosenSources();
  const selectedBrowser = saved?.browserSites ?? chosenBrowserSites();
  const years = saved?.years ?? ["", ""];
  const sources = apiSourcesFor(topic, selectedSources);
  const browserSites = browserSitesFor(topic, selectedBrowser);
  if (saved?.sources?.length || saved?.browserSites?.length) restoreSourceSelection(sources, browserSites);
  if (!sources.length && !browserSites.length) {
    toast(language === "zh" ? t("中文主题请选择 OpenAlex/Crossref 或中文库")
                            : t("请至少勾选一个开放接口来源"), "err");
    return;
  }
  state.mergeMode = false;
  const search = makeSearch(topic, sources, years, browserSites);
  state.searchMeta = search;
  hideSuggestions();
  resetResults(years);
  clearLog();
  clearNotices();
  saveSearchHistory(search);
  setSearchProgress("");
  if ($("current-query")) $("current-query").textContent = topic;
  const skipped = selectedSources.filter((name) => !sources.includes(name));
  const ignoredSites = selectedBrowser.filter((name) => !browserSites.includes(name));
  if (language === "zh" && skipped.length) {
    writeLog("INFO 中文主题：跳过 {0} 个英文接口", skipped.length);
  }
  if (language === "en" && !isDoiQuery(topic) && ignoredSites.length) {
    writeLog("INFO 英文主题：跳过中文浏览器站点");
  }
  if (browserSites.length) {
    // Browser sites and open APIs run at the same time.  The API list paints
    // first; the browser rows are merged when the job finishes.
    state.browserJobPending = true;
    updateSearchButton();
    void startJob("/api/run", {
      keywords: [topic], sites: browserSites, limit: 10, year_from: years[0], year_to: years[1],
    },
      t("检索"), { merge: true }).finally(() => {
      state.browserJobPending = false;
      updateSearchButton();
    });
  }
  if (sources.length) {
    void runApiSourcesLive(search);
  }
}

function wireButtons() {
  $("theme-btn").addEventListener("click", () => {
    applyTheme(state.theme === "dark" ? "light" : "dark");
  });
  $("search-btn").addEventListener("click", () => submitQuick());
  $("topic").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      submitQuick();
    }
  });
}

const PACK_VENUES = {
  default: [],
  all: ["cvpr", "iccv", "eccv", "neurips", "icml", "iclr", "acl", "eric",
        "pubmed", "europepmc", "inspire", "nber", "zbmath"],
  cs: ["cvpr", "iccv", "eccv", "neurips", "icml", "iclr", "acl"],
  ai: ["cvpr", "neurips", "icml", "iclr", "acl"],
  math: ["zbmath"],
  medicine: ["pubmed", "europepmc"],
  life: ["pubmed", "europepmc"],
  psychology: ["pubmed"],
  agriculture: [],
  physics: ["inspire"],
  chemistry: [],
  materials: [],
  earth: [],
  econ: ["nber"],
  business: ["nber"],
  social: [],
  education: ["eric"],
  law: [],
  humanities: [],
  chinese: [],
};

const VENUE_LABELS = {
  cvpr: "CVPR", iccv: "ICCV", eccv: "ECCV", neurips: "NeurIPS",
  icml: "ICML", iclr: "ICLR", acl: "ACL",
  nature: "Nature", science: "Science", cell: "Cell",
  nejm: "NEJM", lancet: "Lancet", jama: "JAMA",
  prl: "PRL", aer: "AER",
  eric: "ERIC", doaj: "DOAJ",
  pubmed: "PubMed", europepmc: "Europe PMC", arxiv: "arXiv",
  inspire: "INSPIRE", ads: "ADS", nber: "NBER",
  openaire: "OpenAIRE", zbmath: "zbMATH",
};
const VENUE_KIND = {
  cvpr: "官网索引", iccv: "官网索引", eccv: "官网索引",
  neurips: "OpenReview", iclr: "OpenReview",
  icml: "官网索引", acl: "官网索引",
  nature: "Crossref", science: "Crossref", cell: "Crossref",
  nejm: "Crossref", lancet: "Crossref", jama: "Crossref",
  prl: "Crossref", aer: "Crossref",
  eric: "教育索引", doaj: "开放期刊",
};
const DIRECT_PACK_SOURCES = new Set([
  "eric", "pubmed", "europepmc", "inspire", "ads", "nber", "zbmath",
]);

function packVenueLabel(key, active) {
  const source = DIRECT_PACK_SOURCES.has(key) ? key : `venue:${key}`;
  const name = `${VENUE_LABELS[key]}${VENUE_KIND[key] === "Crossref" ? " · Crossref" : ""}`;
  const checkbox = el("input", {
    type: "checkbox", checked: active, dataset: active ? { source } : null,
  });
  return el("label", { class: "pack-venue" }, checkbox, name);
}

function renderPackVenues(pack) {
  $("pack-venues").replaceChildren(...PACK_VENUES[pack].map((key) => packVenueLabel(key, true)));
}

function setSelectedSources(names) {
  for (const box of $$("#source-picker input[data-source]")) {
    box.checked = names.includes(box.dataset.source);
  }
}

const ALL_API_SOURCES = [
  "openalex", "crossref", "arxiv", "openreview",
  "semantic-scholar", "hal", "zenodo", "doaj", "openaire",
];

const SOURCE_PRESETS = {
  default: $$("#api-sources input").filter((input) => input.defaultChecked)
    .map((input) => input.dataset.source),
  all: [...ALL_API_SOURCES],
  cs: ["openalex", "crossref", "arxiv", "openreview", "semantic-scholar"],
  ai: ["openalex", "crossref", "arxiv", "openreview", "semantic-scholar", "zenodo"],
  math: ["openalex", "crossref", "arxiv", "zenodo"],
  medicine: ["openalex", "crossref", "pubmed", "europepmc"],
  life: ["openalex", "crossref", "pubmed", "europepmc", "zenodo"],
  psychology: ["openalex", "crossref", "pubmed", "europepmc", "semantic-scholar"],
  agriculture: ["openalex", "crossref", "pubmed", "europepmc", "doaj", "zenodo"],
  physics: ["openalex", "crossref", "arxiv", "inspire", "hal", "zenodo"],
  chemistry: ["openalex", "crossref", "pubmed", "europepmc", "doaj", "zenodo"],
  materials: ["openalex", "crossref", "arxiv", "doaj", "semantic-scholar", "zenodo"],
  earth: ["openalex", "crossref", "arxiv", "doaj", "zenodo"],
  econ: ["openalex", "crossref", "nber", "semantic-scholar", "hal", "zenodo"],
  business: ["openalex", "crossref", "nber", "doaj", "semantic-scholar"],
  social: ["openalex", "crossref", "doaj", "semantic-scholar", "hal", "zenodo"],
  education: ["openalex", "crossref", "doaj", "hal", "zenodo"],
  law: ["openalex", "crossref", "doaj", "hal", "zenodo"],
  humanities: ["openalex", "crossref", "doaj", "hal", "zenodo"],
  chinese: ["openalex", "crossref"],
};

function applyPack(pack, label) {
  const names = SOURCE_PRESETS[pack] || [];
  setSelectedSources(names);
  renderPackVenues(pack);
  const summary = $("preset-menu")?.querySelector("summary");
  if (summary) summary.title = t("当前学科包：{0}", label || pack);
}

function restoreSourceSelection(sources, browserSites) {
  const wanted = new Set(sources);
  const keys = [...new Set(Object.values(PACK_VENUES).flat())];
  $("pack-venues").replaceChildren(...keys.filter(key =>
    wanted.has(DIRECT_PACK_SOURCES.has(key) ? key : `venue:${key}`),
  ).map(key => packVenueLabel(key, true)));
  setSelectedSources(sources);
  for (const box of $$("#browser-sources input[data-site]")) box.checked = browserSites.includes(box.dataset.site);
  $("preset-menu").querySelector("summary").removeAttribute("title");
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
      applyPack(button.dataset.preset, button.textContent.trim());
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

function renderLibrary() {
  const body = $("library-body");
  if (!body) return;
  clear(body);
  $("library-backup").disabled = Boolean(collectionsReadError);
  if (collectionsReadError) {
    $("library-export").disabled = true;
    body.append(el("p", { class: "library-empty", role: "alert", text: collectionsReadError }));
    return;
  }
  const items = listLibrary();
  $("library-export").disabled = !items.length;
  if (!items.length) {
    body.append(el("p", { class: "library-empty", text: t("尚无收藏。点论文旁的「收藏」即可添加。") }));
    return;
  }
  for (const entry of items) {
    const row = entry.row || {};
    const item = el("div", { class: "library-item" });
    item.append(el("strong", { text: row.title || entry.key }));
    item.append(el("div", {
      class: "hint",
      text: [row.authors, row.venue, row.date, row.doi].filter(Boolean).join(" · "),
    }));
    if (entry.tags?.length) {
      item.append(el("div", { class: "hint", text: t("标签：{0}", entry.tags.join("、")) }));
    }
    if (entry.note) item.append(el("div", { class: "library-note", text: entry.note }));
    const actions = el("div", { class: "paper-links" });
    actions.append(el("button", {
      class: "btn subtle small", text: t("详情"),
      onclick: () => openPaperDetail(row),
    }));
    actions.append(el("button", {
      class: "btn subtle small", text: t("取消收藏"),
      onclick: async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        if (!await removeEntry(entry.key)) {
          button.disabled = false;
          toast(t("收藏删除失败，请检查本机数据目录"), "err");
          return;
        }
        renderLibrary();
        renderResults();
      },
    }));
    item.append(actions);
    body.append(item);
  }
}

function wireLibrary() {
  const dialog = $("library");
  if (!dialog) return;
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
    body.append(el("p", { role: "alert", text: collectionsReadError }));
    return;
  }
  const entries = listSearches();
  if (!entries.length) {
    body.append(el("p", { text: t("还没有检索记录。") }));
    return;
  }
  for (const entry of entries) {
    const { query, savedAt, years } = entry;
    const search = el("button", {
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
    if (years?.some(Boolean)) item.append(el("span", { class: "hint", text: years.join("–") }));
    if (Number.isFinite(timestamp)) {
      item.append(el("time", {
        class: "hint",
        datetime: savedAt,
        text: new Date(timestamp).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }),
      }));
    }
    item.append(el("button", {
      class: "btn subtle small", type: "button", text: t("删除"),
      "aria-label": t("删除检索记录 {0}", query),
      onclick: async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        if (!await removeSearch(query)) {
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
      summary.focus();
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
    setLanguage(value);
    markSelected(language, locale());
    showLanguage();
  };
  const applySize = (value) => {
    const size = value === "large" || value === "extra-large" ? value : "standard";
    markSelected(textSize, size);
    document.documentElement.dataset.textSize = size;
  };
  applyLanguage(read(languageKey));
  const resultLanguage = $("result-language");
  resultLanguage.value = defaultResultLanguage();
  applySize(read(sizeKey));
  language.addEventListener("click", (event) => {
    const option = event.target.closest("button[value]");
    if (!option) return;
    const followsDefault = resultLanguage.value === defaultResultLanguage();
    applyLanguage(option.value);
    if (followsDefault) resultLanguage.value = defaultResultLanguage();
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
  const closeTab = $("close-tab-dialog");
  const skipOption = $("skip-close-reminder");
  const restore = $("restore-close-reminder");
  const closeButton = $("close-page-btn");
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
    closeButton.addEventListener("click", () => {
      host.postMessage(usesPageDialog ? "request-close" : "close");
    });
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
      if (data === "show-close-dialog") showReminder();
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
  let closing = false;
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

  function leavePage() {
    closing = true;
    window.close();
    // Tabs opened by the user may require the browser's own close button.
    setTimeout(() => closeTab.showModal(), 250);
  }

  closeButton.addEventListener("click", () => {
    if (skipping) {
      leavePage();
      return;
    }
    showReminder();
  });
  dialog.addEventListener("close", () => {
    if (dialog.returnValue !== "close") return;
    if (skipOption.checked) saveSkipping(true);
    leavePage();
  });
  closeTab.addEventListener("close", () => { closing = false; });
  restore.addEventListener("click", () => saveSkipping(false));
  window.addEventListener("storage", (event) => {
    if (event.key === key) setSkipping(event.newValue === "yes");
  });

  window.addEventListener("beforeunload", (event) => {
    if (!skipping && !closing && navigator.userActivation?.hasBeenActive !== false) {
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
  wireDisplaySettings();
  wireDropdowns();
  applyTheme(preferredTheme());
  wireClosePage();
  wireHelp();
  wireLog();
  wireResults(refineSearchYears);
  wireButtons();
  wireSuggestions();
  // Reserve the height of the largest pack at the current width and font size.
  $("pack-venue-reserve").append(...PACK_VENUES.all.map((key) => packVenueLabel(key, false)));
  wireSourcePreset();
  wireLibrary();
  wireHistory();
  wireLegal();
  wireShortcuts();
  void refreshCollections();
  const view = await readSearchView();
  if (view) {
    const saved = view.search;
    state.searchMeta = { ...makeSearch(saved.query, saved.sources, saved.years, saved.browserSites), ...saved };
    state.results = view.results;
    $("topic").value = saved.query;
    $("current-query").textContent = saved.query;
    for (const source of [...saved.sources, ...saved.browserSites]) {
      if (!["complete", "failed", "partial", "blocked", "stopped"].includes(saved.sourceStatus[source])) {
        saved.sourceStatus[source] = saved.sourceCounts[source] > 0 ? "partial" : "stopped";
      }
    }
    restoreResultView(view);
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
