import { locale, t } from "./i18n.js";

/* 检索结果、论文详情和 RIS 导出。 */

import { $, $$, clear, el, setDisabled, setText } from "./dom.js";
import { html, render } from "./html.js";
import { latest, post } from "./api.js";
import { yearOf } from "./format.js";
import { searchRunning, state } from "./store.js";
import { saveSearchView } from "./search-session.js";
import { deferResultUpdate, flushResultUpdates, holdResultUpdates, toast } from "./ui.js";
import {
  isSaved, rowKey, toggleSaved,
} from "./library.js";

const resultRequests = latest();
const normalise = (value) => String(value || "").trim().toLowerCase();
let resultSort = "relevance";


export async function loadResults(dir) {
  try {
    const data = await resultRequests.run(
      `/api/results${dir ? `?dir=${encodeURIComponent(dir)}` : ""}`,
    );
    state.results = data;
    state.resultsDir = data.output || state.resultsDir;
    renderResults();
  } catch (error) {
    if (error?.name === "AbortError") return;   // 被更新的一次取代了，不是错误
    toast(t("读取结果失败：{0}", error.message), "err");
  }
}

/** Combine nearby arrivals and keep only one merge request in flight per search. */
export function refreshSearchResults(search) {
  search.resultsDirty = true;
  search.rendering ??= (async () => {
    while (search === state.searchMeta && search.resultsDirty) {
      if (!search.resultsFinal) {
        await new Promise(resolve => {
          const timer = setTimeout(resolve, state.results?.rows?.length ? 120 : 0);
          search.flushResults = () => {
            clearTimeout(timer);
            resolve();
          };
        });
        search.flushResults = null;
      }
      if (search !== state.searchMeta) return;
      search.resultsDirty = false;
      const batches = [...search.sourceBatches.flat(), search.browser.rows].filter(batch => batch.length);
      const start = performance.now();
      const rows = batches.length > 1
        ? (await post("/api/topic/merge", { batches })).rows
        : batches[0] || [];
      if (search !== state.searchMeta) return;
      search.timing.mergeMs += performance.now() - start;
      if (batches.length > 1) search.timing.merges += 1;
      if (search.resultsDirty) continue;
      state.results = { rows: rows.map((row, index) => ({ ...row, topic_rank: index })) };
      search.resultMergeFailed = false;
      const renderStart = performance.now();
      renderResults({ live: true });
      search.timing.renderMs += performance.now() - renderStart;
      search.timing.renders += 1;
    }
  })().catch(error => {
    search.resultMergeFailed = true;
    throw error;
  }).finally(() => { search.rendering = null; });
  return search.rendering;
}

export function flushSearchResults(search) {
  search.resultsFinal = true;
  search.flushResults?.();
}

export function searchYears() {
  const from = $("result-year-from").value;
  const to = $("result-year-to").value;
  return from && to && from > to ? [to, from] : [from, to];
}

export function resetResults(years = ["", ""]) {
  state.results = null;
  clearFilters($("result-language").value);
  $("filter-toggle").setAttribute("aria-expanded", "false");
  $("result-year-from").value = years[0];
  $("result-year-to").value = years[1];
  renderResults();
}

export function visibleRows({ language = $("result-language").value } = {}) {
  const term = normalise($("quick-filter").value);
  const onlyPdf = $("only-oa").checked;
  const [from, to] = searchYears().map(Number);
  const rows = (state.results?.rows || []).filter((row) => {
    if (language && rowLanguage(row) !== language) return false;
    if (onlyPdf && !row.pdf_url) return false;
    const year = Number(yearOf(row.date));
    if ((from && year < from) || (to && (!year || year > to))) return false;
    return !term || normalise(
      [row.title, row.authors, row.venue, row.abstract].filter(Boolean).join(" ")
    ).includes(term);
  });
  const byTitle = (a, b) => String(a.title || "").localeCompare(String(b.title || ""));
  const byCitations = (a, b) => (b.citation_count || 0) - (a.citation_count || 0);
  const byDate = (a, b) => yearOf(b.date).localeCompare(yearOf(a.date));
  const comparators = {
    relevance: (a, b) => {
      if (a.topic_rank != null && b.topic_rank != null) return a.topic_rank - b.topic_rank;
      return (Number(b.relevance) || 0) - (Number(a.relevance) || 0) || byCitations(a, b);
    },
    date: byDate,
    cited: byCitations,
  };
  const order = comparators[resultSort];
  rows.sort((a, b) => order(a, b) || byTitle(a, b));
  return { rows };
}

export function updateExportRecordButton() {
  setDisabled($("export-record"), !state.searchMeta || !state.results || searchRunning());
}

let heldPointer = null;
const pendingSaves = new Set();
const resultControls = [".result-paper-title", ".action-save", ".action-pdf, .action-original"];
const renderLiveResults = () => renderResults({ live: true });

export function renderResults({ live = false } = {}) {
  if (live && deferResultUpdate(renderLiveResults)) return;
  const host = $("results");
  const focused = document.activeElement;
  const entry = host.contains(focused) ? focused.closest(".result-entry") : null;
  const control = entry && resultControls.find(selector => focused.matches(selector));
  const top = control ? focused.getBoundingClientRect().top : null;
  clear(host);
  const data = state.results;
  const allRows = data?.rows || [];
  $("search-results-section").classList.toggle("has-results", Boolean(data));
  $("result-sort").hidden = !allRows.length;
  $("result-export").hidden = !data;
  if (!data) $("result-export").open = false;
  renderFilterSummary();
  setDisabled($("export-btn"), true);
  updateExportRecordButton();
  const count = $("filter-count");
  setText(count, "");
  const { rows } = visibleRows();
  renderSearchOutcome(rows.length);
  if (!data) return;

  setDisabled($("export-btn"), !rows.length);
  if (rows.length !== allRows.length) {
    setText(count, t("显示 {0} / {1} 篇论文", rows.length, allRows.length));
  }
  if (live && control) {
    const index = rows.findIndex(row => resultKey(row) === entry.dataset.paperKey);
    if (index >= 0) resultPage = Math.floor(index / PAGE_SIZE);
  }
  if (rows.length) host.append(rowsGroup(rows));
  if (control) {
    const match = [...host.querySelectorAll(".result-entry")]
      .find(row => row.dataset.paperKey === entry.dataset.paperKey);
    const target = match?.querySelector(control) || match?.querySelector(resultControls[0]);
    if (target) {
      target.focus({ preventScroll: true });
      if (live) window.scrollBy(0, target.getBoundingClientRect().top - top);
    }
  }
}

let searchProgress = "";

function renderSearchProgress() {
  setText($("search-status"), searchProgress);
}

export function setSearchProgress(text) {
  searchProgress = text;
  if (!deferResultUpdate(renderSearchProgress)) renderSearchProgress();
}

export function renderSearchOutcome(shown) {
  queueSearchViewSave();
  if (deferResultUpdate(renderSearchOutcome)) return;
  const search = state.searchMeta;
  const sources = Object.entries(search?.sourceStatus || {});
  const issues = sources.flatMap(([source, status]) => {
    if (status === "partial") return [t("{0} 仅返回部分结果", siteLabel(source))];
    if (["failed", "blocked", "stopped"].includes(status)) return [t("{0} 未完成", siteLabel(source))];
    return [];
  });
  if (search?.resultMergeFailed) issues.push(t("部分论文未能加入结果。"));
  const sourceStatus = $("result-source-status");
  const sourceText = issues.join(" · ");
  if (sourceStatus.textContent !== sourceText) setText(sourceStatus, sourceText);
  sourceStatus.hidden = !sourceText;

  const empty = $("result-empty");
  const rowCount = state.results?.rows?.length || 0;
  const running = searchRunning();
  if (shown === undefined) shown = rowCount ? visibleRows().rows.length : 0;
  $("jump-results").hidden = !search || !(rowCount || (!running && (state.results || issues.length)));
  empty.hidden = !search || Boolean(shown) || (!rowCount && (running || (!state.results && !issues.length)));
  if (empty.hidden) return;

  const language = $("result-language").value;
  const languageOnly = rowCount && language && visibleRows({ language: "" }).rows.length;
  const action = $("result-empty-action");
  let title = t("没有找到论文");
  let detail = t("试试缩短检索词、换个同义词，或选择更多来源。");
  let label = t("修改检索词");
  let operation = "query";
  if (rowCount) {
    title = t("没有符合筛选的条目");
    detail = languageOnly ? t("这批结果包含其他语言的论文。") : t("可以调整语言、年份、关键词或 PDF 筛选。");
    label = languageOnly ? t("显示全部语言") : t("调整筛选");
    operation = languageOnly ? "language" : "filters";
  } else if (issues.length) {
    title = !search.resultMergeFailed && sources.some(([, status]) => status === "complete")
      ? t("已完成的来源没有命中") : t("检索未完成");
    detail = t("稍后重试，或选择其他来源。");
  } else if (search.exactDoi) {
    detail = t("未找到这个 DOI，请核对编号。");
  }
  setText($("result-empty-title"), title);
  setText($("result-empty-detail"), detail);
  setText(action, label);
  action.dataset.operation = operation;
}

const resultFilters = ["quick-filter", "result-language", "result-year-from", "result-year-to", "result-sort"];
let viewSavePending = false;

function queueSearchViewSave() {
  if (!state.searchMeta || viewSavePending) return;
  viewSavePending = true;
  queueMicrotask(() => {
    viewSavePending = false;
    const { query, sources, years, browserSites, browser, startedAt, sourceCounts, sourceStatus,
      sourceErrors, timing, resultMergeFailed } = state.searchMeta;
    void saveSearchView({
      search: { query, sources, years, browserSites, browser, startedAt, sourceCounts, sourceStatus,
        sourceErrors, timing, resultMergeFailed },
      results: state.results,
      browserJobId: state.mergeMode ? state.jobId : null,
      filters: Object.fromEntries(resultFilters.map(id => [id, $(id).value])),
      onlyPdf: $("only-oa").checked,
      expanded: $("filter-toggle").getAttribute("aria-expanded"),
      page: resultPage,
    });
  });
}

export function restoreResultView(view) {
  for (const id of resultFilters) $(id).value = view.filters[id];
  $("only-oa").checked = view.onlyPdf;
  $("filter-toggle").setAttribute("aria-expanded", view.expanded);
  resultSort = $("result-sort").value || "relevance";
  resultPage = view.page;
  renderResults();
}

function renderFilterSummary() {
  const language = $("result-language");
  const query = $("quick-filter").value.trim();
  const [from, to] = searchYears();
  let years = "";
  if (from && to) years = from === to ? from : `${from}–${to}`;
  else if (from) years = t("{0} 年起", from);
  else if (to) years = t("截至 {0} 年", to);
  const summary = [
    language.value ? language.selectedOptions[0].textContent : "",
    years,
    $("only-oa").checked ? t("仅看有 PDF") : "",
    query ? `“${query}”` : "",
  ].filter(Boolean).join(" · ");
  const node = $("filter-summary");
  node.textContent = summary;
  node.title = summary;
}

export function focusResultFilter() {
  $("filter-toggle").setAttribute("aria-expanded", "true");
  const input = $("quick-filter");
  input.focus();
  input.select();
}

const PAGE_SIZE = 100;
let resultPage = 0;

function paperUrl(value) {
  if (typeof value !== "string") return "";
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

function resultKey(row) {
  const key = rowKey(row);
  return row.doi ? key : JSON.stringify([key, row.url || "", yearOf(row.date), authorList(row)]);
}

function doiUrl(doi) {
  const identifier = String(doi).trim().replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/i, "");
  return `https://doi.org/${identifier}`;
}

function rowLanguage(row) {
  const reported = String(row.language || "").trim().toLowerCase().split(/[-_]/)[0];
  if (reported === "eng") return "en";
  if (["zho", "chi", "cmn", "yue"].includes(reported)) return "zh";
  if (reported && !["und", "mul", "unknown"].includes(reported)) return reported;
  const title = String(row.title || "");
  if (/[\u3400-\u9fff]/.test(title)) return "zh";
  if (/[A-Za-z]/.test(title)) return "en";
  const text = `${row.abstract || ""} ${row.authors || ""}`;
  if (/[\u3400-\u9fff]/.test(text)) return "zh";
  if (/[A-Za-z]/.test(text)) return "en";
  return "en";
}

const VENUE_SITE_LABELS = {
  "openalex": "OpenAlex",
  "crossref": "Crossref",
  "arxiv": "arXiv",
  "pubmed": "PubMed",
  "semantic-scholar": "Semantic Scholar",
  "cnki": "知网",
  "wanfang": "万方",
  "cqvip": "维普",
  "venue:nature": "Nature",
  "venue:science": "Science",
  "venue:cell": "Cell",
  "venue:nejm": "NEJM",
  "venue:lancet": "Lancet",
  "venue:jama": "JAMA",
  "venue:prl": "PRL",
  "venue:aer": "AER",
  "venue:cvpr": "CVPR",
  "venue:iccv": "ICCV",
  "venue:eccv": "ECCV",
  "venue:neurips": "NeurIPS",
  "venue:icml": "ICML",
  "venue:iclr": "ICLR",
  "venue:acl": "ACL",
  "acl-index": "ACL 索引",
  "cvf-index": "CVF 索引",
  "pmlr-index": "PMLR 索引",
  "eric": "ERIC",
  "doaj": "DOAJ",
  "openaire": "OpenAIRE",
  "zbmath": "zbMATH",
};

function siteLabel(site) {
  return t(VENUE_SITE_LABELS[site] || site);
}

function typeLabel(value) {
  const type = String(value || "").toLowerCase();
  if (type.includes("review")) return t("综述");
  if (type.includes("preprint") || type === "posted-content") return t("预印本");
  if (type.includes("proceedings")) return t("会议论文");
  if (type === "book" || type.includes("book-chapter")) return t("图书/章节");
  if (type.includes("dataset")) return t("数据集");
  if (type === "article" || type.includes("journal")) return t("期刊论文");
  return value || t("未标注");
}

function accessLabel(row) {
  if (row.pdf_url) return "PDF";
  if (row.access === "institution") return t("需机构访问");
  if (row.doi || row.url) return t("原文");
  return t("仅摘要");
}

export function fillYearOptions() {
  const now = new Date().getFullYear();
  for (const id of ["result-year-from", "result-year-to"]) {
    const select = $(id);
    if (!select) continue;
    clear(select);
    select.append(el("option", { value: "", text: id.endsWith("from") ? t("不限起始年") : t("不限结束年") }));
    for (let year = now; year >= 1900; year -= 1) {
      select.append(el("option", { value: String(year), text: String(year) }));
    }
  }
}

export function defaultResultLanguage() {
  return locale() === "en" ? "en" : "";
}

function clearFilters(language = defaultResultLanguage()) {
  for (const id of ["quick-filter", "result-year-from", "result-year-to"]) {
    $(id).value = "";
  }
  $("result-language").value = language;
  $("only-oa").checked = false;
  resultPage = 0;
}

function resetFilters() {
  clearFilters();
  renderResults();
}

export function openPaperDetail(row) {
  const dialog = $("paper-detail");
  const body = $("paper-detail-body");
  if (!dialog || !body) return;
  $("paper-detail-title").textContent = row.title || t("论文详情");
  clear(body);

  const meta = [
    authorList(row),
    row.venue,
    yearOf(row.date),
    siteLabel(row.site || ""),
    typeLabel(row.type),
    row.citation_count === null || row.citation_count === undefined
      ? "" : t("{0} 次被引", Number(row.citation_count) || 0),
  ].filter(Boolean).join(" · ");
  if (meta) body.append(el("p", { class: "paper-meta", text: meta }));

  body.append(el("p", {
    class: "paper-access",
    text: t("获取方式：{0}", accessLabel(row)),
  }));
  if (row.abstract) {
    body.append(el("p", { class: "paper-abstract", text: row.abstract }));
  }

  body.append(el("h4", { class: "paper-subhead", text: t("全文与来源") }));
  const links = [];
  if (row.pdf_url) links.push(["PDF", row.pdf_url]);
  if (row.doi) links.push(["DOI", doiUrl(row.doi)]);
  if (row.url) links.push([t("原文"), String(row.url)]);
  const seen = new Set();
  const list = el("div", { class: "paper-links" });
  for (const [label, value] of links) {
    const url = paperUrl(value);
    if (!url || seen.has(url)) continue;
    seen.add(url);
    list.append(el("a", {
      class: "btn subtle small", href: url, target: "_blank", rel: "noopener",
      text: label,
    }));
  }
  if (!list.childNodes.length) {
    list.append(el("span", {
      class: "hint",
      text: t("暂无原文链接。"),
    }));
  }
  body.append(list);

  if (!dialog.open) dialog.showModal();
}

function rowsGroup(rows) {
  const pageCount = Math.ceil(rows.length / PAGE_SIZE);
  resultPage = Math.min(resultPage, pageCount - 1);
  const shown = rows.slice(resultPage * PAGE_SIZE, (resultPage + 1) * PAGE_SIZE);
  const wrap = document.createDocumentFragment();
  const list = el("ul", { class: "result-list", role: "list" });
  render(list, html`${shown.map((row) => {
    const citation = row.citation_count == null ? "" :
      t("{0} 次被引", Number(row.citation_count).toLocaleString(locale()));
    const metadata = [authorList(row), row.venue || siteLabel(row.site || ""), yearOf(row.date), citation]
      .filter(Boolean).join(" · ");
    return html`
      <li class="result-entry">
        <div class="result-paper">
          <h3><button type="button" class="result-paper-title">${row.title || t("（无标题）")}</button></h3>
          ${metadata ? html`<p class="result-meta">${metadata}</p>` : null}
          ${row.abstract ? html`<p class="row-abstract">${row.abstract}</p>` : null}
        </div>
        <div class="result-paper-actions"></div>
      </li>`;
  })}`);
  wrap.append(list);

  $$(".result-entry", list).forEach((entry, index) => {
    const row = shown[index];
    const key = rowKey(row);
    entry.dataset.paperKey = resultKey(row);
    const actions = entry.querySelector(".result-paper-actions");
    entry.querySelector(".result-paper-title").addEventListener("click", () => openPaperDetail(row));
    const pdf = paperUrl(row.pdf_url);
    const original = paperUrl(row.url) || (row.doi ? paperUrl(doiUrl(row.doi)) : "");
    if (pdf || original) actions.append(el("a", {
      class: `btn subtle small ${pdf ? "action-pdf" : "action-original"}`,
      href: pdf || original,
      target: "_blank",
      rel: "noopener",
      text: pdf ? "PDF" : t("原文"),
      title: pdf ? t("在新标签打开全文；浏览器的 PDF 阅读器可直接保存") : t("打开来源页面"),
    }));
    actions.append(el("button", {
      class: "btn subtle small action-save",
      text: isSaved(row) ? t("已收藏") : t("收藏"),
      "aria-pressed": String(isSaved(row)),
      "aria-disabled": String(pendingSaves.has(key)),
      onclick: async () => {
        if (pendingSaves.has(key)) return;
        pendingSaves.add(key);
        const button = actions.querySelector(".action-save");
        button.setAttribute("aria-disabled", "true");
        const saved = await toggleSaved(row);
        pendingSaves.delete(key);
        renderResults({ live: true });
        if (saved === null) {
          toast(t("收藏写入失败，请检查本机数据目录"), "err");
        }
      },
    }));
  });

  const node = wrap;
  if (pageCount > 1) {
    const nav = el("nav", { class: "paper-links", "aria-label": t("结果分页") });
    for (const [offset, label] of [[-1, t("上一页")], [1, t("下一页")]]) {
      const target = resultPage + offset;
      const button = el("button", { class: "btn subtle small", text: label, onclick: () => {
        resultPage = target;
        renderResults();
        const first = $("results").querySelector(".result-paper-title");
        first?.focus({ preventScroll: true });
        $("results").querySelector(".result-list")?.scrollIntoView({ block: "start" });
      } });
      button.disabled = target < 0 || target >= pageCount;
      nav.append(button);
    }
    nav.append(el("span", { class: "hint", text: t("第 {0} / {1} 页", resultPage + 1, pageCount) }));
    node.append(nav);
  }
  return node;
}

export function downloadText(filename, body, type) {
  const blob = new Blob([body], { type });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function exportDate() {
  const now = new Date();
  return now.toLocaleDateString("sv-SE");
}

function authorList(row) {
  const value = row.authors;
  if (Array.isArray(value)) return value.filter(Boolean).join("; ");
  return String(value || "").split(/\s*;\s*|\s+and\s+/i).filter(Boolean).join("; ");
}

function exportType(row) {
  const type = String(row.type || "").toLowerCase();
  if (type.includes("proceedings") || type === "conference-paper") return "CPAPER";
  if (type.includes("preprint") || type === "posted-content" || row.site === "arxiv") return "UNPB";
  if (type === "book") return "BOOK";
  if (type === "book-chapter") return "CHAP";
  if (type === "thesis" || type === "dissertation") return "THES";
  return "JOUR";
}

function exportStem(search) {
  return search ? `scholarspider-${search.startedAt.replace(/[:.]/g, "-")}` : `scholarspider-${exportDate()}`;
}

export function exportRis(rows, stem = "scholarspider-library") {
  if (!rows.length) {
    toast(t("当前没有可导出的条目"), "err");
    return;
  }
  const field = value => String(value ?? "").replace(/\s+/g, " ").trim();
  const chunks = rows.map((row) => {
    const lines = [
      `TY  - ${exportType(row)}`, `TI  - ${field(row.title)}`, `PY  - ${yearOf(row.date)}`,
      `JO  - ${field(row.venue || row.site)}`,
      `DO  - ${field(row.doi).replace(/^https?:\/\/(dx\.)?doi\.org\//i, "")}`,
      `UR  - ${field(row.pdf_url || row.url)}`, `AB  - ${field(row.abstract)}`,
      ...authorList(row).split(";").filter(Boolean).map(author => `AU  - ${field(author)}`),
      "ER  - ", "",
    ];
    return lines.join("\n");
  });
  downloadText(`${stem}.ris`, chunks.join("\n"), "application/x-research-info-systems;charset=utf-8");
  toast(t("已导出 {0} 条 RIS", rows.length), "ok");
}

function exportSearchRecord() {
  const search = state.searchMeta;
  if (!search || $("export-record").disabled) return;
  const { rows } = visibleRows();
  const record = {
    query: search.query,
    searchedAt: search.startedAt,
    exportedAt: new Date().toISOString(),
    years: searchYears(),
    filters: { language: $("result-language").value, text: $("quick-filter").value,
      openAccessOnly: $("only-oa").checked, order: resultSort },
    sources: Object.fromEntries([...search.sources, ...search.browserSites].map(source => [
      source, { status: search.sourceStatus[source] || "unknown",
        count: search.sourceCounts[source] ?? null, error: search.sourceErrors[source] ?? null },
    ])),
    exportedCount: rows.length,
    papers: rows.map(({ title, doi, date, site, url }) => ({ title, doi, year: yearOf(date), site, url })),
  };
  downloadText(`${exportStem(search)}.search.json`, JSON.stringify(record, null, 2), "application/json");
}

export function wireResults(onYearChange) {
  fillYearOptions();
  $("results").addEventListener("pointerdown", (event) => {
    const control = event.target.closest(".result-entry button, .result-entry a");
    if (!event.isPrimary || event.button !== 0 || !control) return;
    heldPointer = event.pointerId;
    holdResultUpdates();
  });
  const finishPointer = () => {
    heldPointer = null;
    flushResultUpdates();
  };
  const release = (event) => {
    if (event.pointerId !== heldPointer) return;
    setTimeout(() => {
      if (event.pointerId === heldPointer) finishPointer();
    }, 0);
  };
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
  window.addEventListener("blur", finishPointer);
  $("jump-results").addEventListener("click", (event) => {
    event.preventDefault();
    const heading = $("current-query");
    heading.focus({ preventScroll: true });
    heading.scrollIntoView({ block: "start" });
  });
  $("result-empty-action").addEventListener("click", (event) => {
    const operation = event.currentTarget.dataset.operation;
    if (operation === "language") {
      $("result-language").value = "";
      $("result-language").dispatchEvent(new Event("change"));
      $("current-query").focus({ preventScroll: true });
    } else if (operation === "filters") {
      focusResultFilter();
    } else {
      $("topic").focus();
      $("topic").select();
    }
  });
  $("result-sort").addEventListener("change", (event) => {
    resultSort = event.currentTarget.value;
    resultPage = 0;
    renderResults();
  });
  $("filter-toggle").addEventListener("click", (event) => {
    const button = event.currentTarget;
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
    queueSearchViewSave();
  });
  for (const id of ["quick-filter", "only-oa", "result-language",
                    "result-year-from", "result-year-to"]) {
    $(id).addEventListener(id === "quick-filter" ? "input" : "change", () => {
      resultPage = 0;
      renderResults();
      if (id.startsWith("result-year-")) onYearChange();
    });
  }
  $("reset-filters").addEventListener("click", () => {
    resetFilters();
    onYearChange();
  });
  $("export-btn").addEventListener("click", () => exportRis(visibleRows().rows, exportStem(state.searchMeta)));
  $("export-record").addEventListener("click", exportSearchRecord);
  const detail = $("paper-detail");
  if (detail) {
    $("paper-detail-close")?.addEventListener("click", () => detail.close());
    $("paper-detail-ok")?.addEventListener("click", () => detail.close());
    detail.addEventListener("click", (event) => {
      if (event.target === detail) detail.close();
    });
  }
}
