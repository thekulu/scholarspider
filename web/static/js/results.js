import venueCatalog from "./venue-catalog.json" with { type: "json" };
import venueMetrics from "./venue-metrics.json" with { type: "json" };
import { locale, t } from "./i18n.js";

/* 检索结果、论文详情和 RIS 导出。 */

import { $, $$, clear, el, setDisabled, setText } from "./dom.js";
import { html, render } from "./html.js";
import { latest, post } from "./api.js";
import { yearOf } from "./format.js";
import { logText } from "./log.js";
import { searchRunning, state } from "./store.js";
import { saveSearchView } from "./search-session.js";
import {
  compareSortValues, compareTitles, defaultSortDirection, deferResultUpdate, flushResultUpdates, holdResultUpdates,
  confirmDeletion, showSortDirection, toast, wireSortControl,
  titleSortKey,
} from "./ui.js";
import {
  isSaved, removeCollectionEntries, rowKey, saveEntry,
} from "./library.js";

const resultRequests = latest();
const normalise = (value) => String(value || "").trim().toLowerCase();
let venuePack = "default";
const venueKey = value => normalise(value).replace(/[^\p{L}\p{N}]+/gu, " ").trim();
const venueIdByName = new Map(Object.entries(venueCatalog.venues)
  .flatMap(([id, { title, label }]) => [title, label].map(name => [venueKey(name), id])));
const journalImpacts = new Map(Object.entries(venueMetrics.journalImpact)
  .map(([id, metric]) => [venueKey(venueCatalog.venues[id].title), { ...metric, journal: venueCatalog.venues[id].title }]));

export function journalImpact(row) {
  if (!["journal-article", "review", "editorial", "letter", "unknown"].includes(publicationType(row.type))) return null;
  const name = row.venue || venueCatalog.venues[row.site]?.title;
  const canonical = venueCatalog.venues[venueIdByName.get(venueKey(name))]?.title ?? name;
  return journalImpacts.get(venueKey(canonical)) ?? null;
}

function impactLabel(impact) {
  return t("{0} 年 JIF {1}", impact.year, impact.value.toFixed(1));
}

function matchingVenue(row, id) {
  const venue = venueCatalog.venues[id];
  if (!venue) return venueKey(row.venue) === id;
  const name = venueKey(row.venue);
  return row.site === id || [venue.title, venue.label].some(value => {
    const key = venueKey(value);
    return key && (name === key || (key.length > 3 && (` ${name} `).includes(` ${key} `) && /proceedings|conference|symposium/.test(name)));
  });
}

export function setVenuePack(pack) {
  venuePack = pack;
  fillResultFacets();
}

export function renderMath(node) {
  if (!globalThis.temml || !node.textContent) return;
  const pattern = /(\$\$[^$]+\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+\$)/g;
  const text = node.textContent;
  if (!pattern.test(text)) return;
  clear(node);
  for (const part of text.split(pattern)) {
    if (!part) continue;
    if (!part.startsWith("$") && !part.startsWith("\\(") && !part.startsWith("\\[")) { node.append(part); continue; }
    const display = part.startsWith("$$") || part.startsWith("\\[");
    const size = part.startsWith("$$") || part.startsWith("\\") ? 2 : 1;
    const math = el("span", { class: "math-formula" });
    try { globalThis.temml.render(part.slice(size, -size), math, { displayMode: display, trust: false, throwOnError: true }); }
    catch { math.textContent = part; }
    node.append(math);
  }
}

export function paperMetadata(row) {
  const citation = row.citation_count == null ? t("被引数据：来源未提供") : t("{0} 次被引", Number(row.citation_count).toLocaleString(locale()));
  const type = row.type && typeLabel(row.type);
  const venue = row.venue || venueCatalog.venues[row.site]?.title;
  const publication = [type, venue].filter(Boolean).join(locale() === "en" ? ": " : "：");
  const fields = [yearOf(row.date), publication, citation].filter(Boolean);
  const impact = journalImpact(row);
  const metric = impact && el("a", { class: "paper-jif", href: impact.url, target: "_blank",
    rel: "noopener noreferrer", text: impactLabel(impact),
    "aria-label": t("{0} 的期刊影响因子：{1}", impact.journal, impactLabel(impact)) });
  return el("div", { class: "paper-metadata" },
    el("p", { class: "result-authors", text: authorList(row) || t("未标注") }),
    el("p", { class: "result-meta" }, fields.map(text => el("span", { text })), metric && el("span", {}, metric)),
    el("p", { class: "result-origin" }, el("span", { text: `${t("来源")} · ${siteLabel(row.site || "") || t("未标注")}` }), el("span", { text: t("获取方式：{0}", accessLabel(row)) })));
}

const emptyRows = [];
let facetRows, facetPack, facetLocale;
const facetGroups = {};
const renderedFacets = new WeakMap();

function venueName(id) {
  const { title, label } = venueCatalog.venues[id];
  if (venueMetrics.names[id]) return venueMetrics.names[id];
  return /^[A-Z][A-Z-]{1,7}$/.test(label) && !title.includes(label) ? `${title} (${label})` : title;
}

function subjectVenueGroups() {
  const packs = venuePack === "all" ? Object.keys(venueCatalog.packs).filter(pack => pack !== "default") : [venuePack];
  return packs.map(pack => ({
    label: pack === "default" ? t("综合期刊") : document.querySelector(`[data-preset="${pack}"]`)?.textContent.trim(),
    entries: (pack === "default" ? ["venue:nature", "venue:science"] : venueCatalog.packs[pack] || [])
      .filter(id => locale() !== "en" || venueCatalog.venues[id].language !== "zh")
      .map(id => ({ id, label: venueName(id) })),
  })).filter(group => group.entries.length);
}

function setFacetOptions(kind, allLabel, groups) {
  const select = $(`result-${kind}`);
  const previous = select.value;
  const all = { id: "", label: t(allLabel) };
  facetGroups[kind] = [{ entries: [all] }, ...groups];
  const labels = new Map(facetGroups[kind].flatMap(group => group.entries.map(entry => [entry.id, entry.label])));
  select.replaceChildren(...Array.from(labels, ([value, text]) => el("option", { value, text })));
  select.value = labels.has(previous) ? previous : "";
  syncFacet(kind);
}

function filterVenueOptions() {
  const query = normalise($("venue-option-search").value);
  let matches = 0;
  for (const section of $("venue-filter-options").children) {
    let visible = false;
    for (const button of section.querySelectorAll("button")) {
      button.hidden = Boolean(button.value && !normalise(button.textContent).includes(query));
      if (!button.hidden) {
        visible = true;
        if (button.value) matches++;
      }
    }
    section.hidden = !visible;
  }
  $("venue-option-empty").hidden = matches > 0;
}

function syncFacet(kind) {
  const select = $(`result-${kind}`);
  const label = $(`${kind}-filter-label`);
  const selected = select.selectedOptions[0];
  label.hidden = !selected?.value;
  label.textContent = label.hidden ? "" : selected.textContent;
  label.title = label.textContent;
  const dropdown = $(`${kind}-filter`);
  if (!dropdown.open || !facetGroups[kind]) return;
  const host = $(`${kind}-filter-options`);
  if (renderedFacets.get(host) !== facetGroups[kind]) {
    const sections = facetGroups[kind].map(({ label, entries }) => {
      const section = el("div");
      if (label) section.append(el("h3", { text: label }));
      for (const entry of entries) {
        const option = el("button", { type: "button", value: entry.id, text: entry.label,
          onclick: () => {
            select.value = entry.id;
            dropdown.open = false;
            select.dispatchEvent(new Event("change"));
            dropdown.querySelector("summary").focus({ preventScroll: true });
          } });
        section.append(option);
      }
      return section;
    });
    host.replaceChildren(...sections);
    renderedFacets.set(host, facetGroups[kind]);
  }
  if (kind === "venue") filterVenueOptions();
  for (const option of host.querySelectorAll("button")) option.setAttribute("aria-pressed", String(option.value === select.value));
}

function fillResultFacets() {
  const rows = state.results?.rows || emptyRows;
  const language = locale();
  if (facetRows === rows && facetPack === venuePack && facetLocale === language) return;
  facetRows = rows;
  facetPack = venuePack;
  facetLocale = language;
  const seen = new Set();
  const groups = subjectVenueGroups().map(({ label, entries }) => ({ label, entries: entries.filter(({ id }) => {
    if (seen.has(id) || !rows.some(row => matchingVenue(row, id))) return false;
    seen.add(id);
    return true;
  }) })).filter(group => group.entries.length);
  const recommended = [...seen];
  const observed = new Map();
  for (const row of rows) {
    if (!row.venue && !venueCatalog.venues[row.site]) continue;
    if (recommended.some(id => matchingVenue(row, id))) continue;
    const known = venueCatalog.venues[row.site] ? row.site : venueIdByName.get(venueKey(row.venue));
    const id = known || venueKey(row.venue);
    if (id && !observed.has(id)) {
      observed.set(id, { id, label: known ? venueName(id) : row.venue });
    }
  }
  const inResults = [...observed.values()].sort((a, b) => a.label.localeCompare(b.label, language));
  if (inResults.length) groups.push({ label: groups.length ? t("其他命中刊会") : "", entries: inResults });
  setFacetOptions("venue", "全部期刊和会议", groups);
  const types = [...new Set(rows.map(row => publicationType(row.type)))].map(id => ({ id, label: typeLabel(id) }));
  types.sort((a, b) => a.label.localeCompare(b.label, language));
  setFacetOptions("type", "全部文献类型", [{ entries: types }]);
}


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
      const batches = [...search.sourceBatches.flat(), search.restoredRows || [], search.browser.rows]
        .filter(batch => batch.length);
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

let filteredSource;
const filteredViews = new Map();
const rowSearchText = new WeakMap();

export function visibleRows({ language = $("result-language").value } = {}) {
  const term = normalise($("quick-filter").value);
  const onlyPdf = $("only-oa").checked;
  const venue = $("result-venue").value;
  const type = $("result-type").value;
  const resultSort = $("result-sort").value;
  const direction = $("result-sort-direction").dataset.direction;
  const [from, to] = searchYears().map(Number);
  const source = state.results?.rows || emptyRows;
  if (source !== filteredSource) {
    filteredSource = source;
    filteredViews.clear();
  }
  const key = JSON.stringify([locale(), language, term, onlyPdf, venue, type, from, to, resultSort, direction]);
  if (filteredViews.has(key)) return filteredViews.get(key);
  const rows = source.filter((row) => {
    if (language && rowLanguage(row) !== language) return false;
    if (onlyPdf && !row.pdf_url) return false;
    if (venue && !matchingVenue(row, venue)) return false;
    if (type && publicationType(row.type) !== type) return false;
    if (from || to) {
      const year = Number(yearOf(row.date));
      if ((from && year < from) || (to && (!year || year > to))) return false;
    }
    if (!term) return true;
    if (!rowSearchText.has(row)) {
      rowSearchText.set(row, normalise([row.title, row.authors, row.venue, row.abstract].filter(Boolean).join(" ")));
    }
    return rowSearchText.get(row).includes(term);
  });
  const titles = resultSort === "title" ? new Map(rows.map(row => [row, titleSortKey(row.title)])) : null;
  const byTitle = (a, b) => String(a.title || "").localeCompare(String(b.title || ""));
  const valueFor = {
    date: row => row.date,
    cited: row => row.citation_count == null ? null : Number(row.citation_count),
    jif: row => journalImpact(row)?.value,
  };
  const value = valueFor[resultSort];
  if (titles) {
    rows.sort((a, b) => compareTitles(titles.get(a), titles.get(b), direction));
  } else if (resultSort === "jif") {
    const impacts = new Map(rows.map(row => [row, value(row)]));
    rows.sort((a, b) => compareSortValues(impacts.get(a), impacts.get(b), direction));
  } else if (value) {
    rows.sort((a, b) => compareSortValues(value(a), value(b), direction) || byTitle(a, b));
  } else {
    const relevance = (a, b) => {
      if (a.topic_rank != null && b.topic_rank != null) return a.topic_rank - b.topic_rank;
      return (Number(b.relevance) || 0) - (Number(a.relevance) || 0)
        || (b.citation_count || 0) - (a.citation_count || 0);
    };
    rows.sort((a, b) => (direction === "asc" ? relevance(b, a) : relevance(a, b)) || byTitle(a, b));
  }
  if (filteredViews.size >= 4) filteredViews.delete(filteredViews.keys().next().value);
  const view = { rows: papersByLanguage(rows) };
  filteredViews.set(key, view);
  return view;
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
  renderSearchProgress();
  const host = $("results");
  const focused = document.activeElement;
  const pagination = focused?.closest(".results-pagination");
  const pageAction = pagination && focused.dataset.pageAction;
  const entry = host.contains(focused) ? focused.closest(".result-entry") : null;
  const control = entry && resultControls.find(selector => focused.matches(selector));
  const top = control ? focused.getBoundingClientRect().top : null;
  clear(host);
  const data = state.results;
  const allRows = data?.rows || [];
  $("search-results-section").classList.toggle("has-results", Boolean(data));
  $("result-sort-control").hidden = !allRows.length;
  $("result-export").hidden = !data;
  if (!data) $("result-export").open = false;
  fillResultFacets();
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
  if (pageAction) focusPagination(pagination.dataset.position, pageAction);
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

let searchProgress = { message: "" };

function renderSearchProgress() {
  const host = $("search-status");
  const text = logText(searchProgress);
  if (host.textContent !== text) setText(host, text);
}

export function setSearchProgress(message, ...args) {
  searchProgress = { message, args };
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

const resultFilters = ["quick-filter", "result-language", "result-year-from", "result-year-to",
  "result-sort", "result-venue", "result-type"];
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
      sortDirection: $("result-sort-direction").dataset.direction,
      onlyPdf: $("only-oa").checked,
      expanded: $("filter-toggle").getAttribute("aria-expanded"),
      page: resultPage,
    });
  });
}

export function restoreResultView(view) {
  fillResultFacets();
  for (const id of resultFilters) {
    const value = view.filters[id] ?? "";
    $(id).value = id === "result-type" && value ? publicationType(value) : value;
  }
  $("only-oa").checked = view.onlyPdf;
  $("filter-toggle").setAttribute("aria-expanded", view.expanded);
  const field = $("result-sort");
  const legacyOldest = view.filters["result-sort"] === "oldest";
  field.value = legacyOldest ? "date" : field.value || "relevance";
  showSortDirection($("result-sort-direction"),
    view.sortDirection ?? (legacyOldest ? "asc" : defaultSortDirection(field.value)));
  resultPage = view.page;
  renderResults();
}

function renderFilterSummary() {
  syncFacet("venue");
  syncFacet("type");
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
    ...["result-venue", "result-type"].map(id => $(id).value ? $(id).selectedOptions[0]?.textContent : ""),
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

const inferredLanguages = new WeakMap();

function rowLanguage(row) {
  if (!row) return "";
  if (!inferredLanguages.has(row)) inferredLanguages.set(row, inferLanguage(row));
  return inferredLanguages.get(row);
}

function inferLanguage(row) {
  const reported = String(row.language || "").trim().toLowerCase().split(/[-_]/)[0];
  if (reported === "eng") return "en";
  if (["zho", "chi", "cmn", "yue"].includes(reported)) return "zh";
  if (reported && !["und", "mul", "zxx", "unknown"].includes(reported)) return reported;
  // With no reported language, use the title's script, then the abstract's.
  for (const text of [row.title, row.abstract]) {
    const letters = String(text || "").normalize("NFKC").match(/\p{L}/gu) || [];
    if (!letters.length) continue;
    let han = 0;
    let latin = 0;
    for (const letter of letters) {
      if (/[\u3040-\u30ff\u31f0-\u31ff\u1100-\u11ff\u3130-\u318f\uac00-\ud7ff]/u.test(letter)) return "";
      if (/[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u{20000}-\u{2ffff}\u{30000}-\u{323af}]/u.test(letter)) han++;
      else if (/\p{Script=Latin}/u.test(letter)) latin++;
    }
    if (letters.length - han - latin > Math.max(han, latin)) return "";
    return han ? "zh" : latin ? "en" : "";
  }
  return "";
}

export function papersByLanguage(items, paper = row => row) {
  const chinese = locale() === "zh-CN";
  const preferred = [];
  const other = [];
  for (const item of items) {
    const language = rowLanguage(paper(item));
    (language === "en" || (chinese && language === "zh") ? preferred : other).push(item);
  }
  return preferred.concat(other);
}

const VENUE_SITE_LABELS = {
  "openalex": "OpenAlex",
  "crossref": "Crossref",
  "arxiv": "arXiv",
  "openreview": "OpenReview",
  "hal": "HAL",
  "zenodo": "Zenodo",
  "pubmed": "PubMed",
  "europepmc": "Europe PMC",
  "inspire": "INSPIRE",
  "ads": "ADS",
  "nber": "NBER",
  "semantic-scholar": "Semantic Scholar",
  "cnki": "知网",
  "wanfang": "万方",
  "cqvip": "维普期刊库",
  "acl-index": "ACL 索引",
  "cvf-index": "CVF 索引",
  "pmlr-index": "PMLR 索引",
  "eric": "ERIC",
  "doaj": "DOAJ",
  "openaire": "OpenAIRE",
  "zbmath": "zbMATH",
};

export function siteLabel(site) {
  return t(venueCatalog.venues[site]?.label || VENUE_SITE_LABELS[site] || site);
}

function publicationType(value) {
  const type = normalise(value);
  const aliases = {
    article: "journal-article", "journal article": "journal-article",
    "conference article": "proceedings-article", "conference-paper": "proceedings-article",
    "conference paper": "proceedings-article", "posted-content": "preprint",
    "book chapter": "book-chapter", "working paper": "working-paper", "review-article": "review",
  };
  return (Object.hasOwn(aliases, type) ? aliases[type] : type) || "unknown";
}

function typeLabel(value) {
  const type = publicationType(value);
  const labels = {
    "journal-article": "期刊论文", "proceedings-article": "会议论文", review: "综述",
    preprint: "预印本", book: "图书", "book-chapter": "图书章节", "working-paper": "工作论文",
    dataset: "数据集", dissertation: "学位论文", report: "报告",
    editorial: "社论", letter: "通信", correction: "勘误", retraction: "撤稿",
    unknown: "未标注文献类型",
  };
  const label = Object.hasOwn(labels, type) ? labels[type] : "";
  return label ? t(label) : type.replaceAll("-", " ").replace(/^\p{L}/u, letter => letter.toUpperCase());
}

function accessLabel(row) {
  if (row.pdf_url) return "PDF";
  if (row.access === "institution") return t("需机构访问");
  if (row.doi || row.url) return t("原文");
  return t("仅摘要");
}

export function fillYearOptions() {
  const [first, latest] = document.documentElement.dataset.searchYears.split(":").map(Number);
  for (const id of ["result-year-from", "result-year-to"]) {
    const select = $(id);
    if (!select) continue;
    clear(select);
    select.append(el("option", { value: "", text: id.endsWith("from") ? t("不限起始年") : t("不限结束年") }));
    for (let year = latest; year >= first; year -= 1) {
      select.append(el("option", { value: String(year), text: String(year) }));
    }
  }
}

function clearFilters(language = "") {
  for (const id of ["quick-filter", "result-year-from", "result-year-to", "result-venue", "result-type"]) {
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
  renderMath($("paper-detail-title"));
  clear(body);

  body.append(paperMetadata(row));
  if (row.abstract) {
    const abstract = el("p", { class: "paper-abstract", text: row.abstract });
    renderMath(abstract);
    body.append(el("h4", { class: "paper-subhead", text: t("摘要") }), abstract);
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
      class: `btn subtle small paper-link-button${label === "PDF" ? " action-pdf" : ""}`, href: url, target: "_blank", rel: "noopener",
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

function focusPagination(position, action) {
  const nav = $("results").querySelector(`.results-pagination[data-position="${position}"]`);
  const button = nav?.querySelector(`[data-page-action="${action}"]:not(:disabled)`)
    || nav?.querySelector("button:not(:disabled)");
  button?.focus({ preventScroll: true });
}

function resultPagination(position, pageCount) {
  const nav = el("nav", {
    class: "results-pagination",
    dataset: { position },
    "aria-label": t(position === "top" ? "列表上方分页" : "列表下方分页"),
  });
  const status = el("span", { class: "hint", role: "status",
    text: t("第 {0} / {1} 页", resultPage + 1, pageCount) });
  const changePage = (offset) => {
    const top = nav.getBoundingClientRect().top;
    resultPage += offset;
    renderResults();
    const replacement = $("results").querySelector(`.results-pagination[data-position="${position}"]`);
    if (replacement) {
      window.scrollBy({ top: replacement.getBoundingClientRect().top - top, behavior: "instant" });
      focusPagination(position, offset < 0 ? "prev" : "next");
    }
  };
  const previous = el("button", { class: "btn subtle small", type: "button", text: t("上一页"),
    dataset: { pageAction: "prev" }, disabled: resultPage === 0, onclick: () => changePage(-1) });
  const next = el("button", { class: "btn subtle small", type: "button", text: t("下一页"),
    dataset: { pageAction: "next" }, disabled: resultPage + 1 >= pageCount, onclick: () => changePage(1) });
  nav.append(previous, status, next);
  return nav;
}

function rowsGroup(rows) {
  const pageCount = Math.ceil(rows.length / PAGE_SIZE);
  resultPage = Math.min(resultPage, pageCount - 1);
  const shown = rows.slice(resultPage * PAGE_SIZE, (resultPage + 1) * PAGE_SIZE);
  const wrap = document.createDocumentFragment();
  if (pageCount > 1) wrap.append(resultPagination("top", pageCount));
  const list = el("ul", { class: "result-list", role: "list" });
  render(list, html`${shown.map((row) => html`
      <li class="result-entry">
        <div class="result-paper">
          <h3><button type="button" class="result-paper-title">${row.title || t("（无标题）")}</button></h3>
          ${row.abstract ? html`<p class="row-abstract">${row.abstract}</p>` : null}
        </div>
        <div class="result-paper-actions"></div>
      </li>`)}`);
  wrap.append(list);

  $$(".result-entry", list).forEach((entry, index) => {
    const row = shown[index];
    const key = rowKey(row);
    entry.dataset.paperKey = resultKey(row);
    entry.querySelector(".result-paper h3").after(paperMetadata(row));
    renderMath(entry.querySelector(".result-paper-title"));
    const excerpt = entry.querySelector(".row-abstract");
    if (excerpt) renderMath(excerpt);
    const actions = entry.querySelector(".result-paper-actions");
    entry.querySelector(".result-paper-title").addEventListener("click", () => openPaperDetail(row));
    const pdf = paperUrl(row.pdf_url);
    const original = paperUrl(row.url) || (row.doi ? paperUrl(doiUrl(row.doi)) : "");
    if (pdf || original) actions.append(el("a", {
      class: `btn subtle small paper-link-button ${pdf ? "action-pdf" : "action-original"}`,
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
        const removing = isSaved(row);
        if (removing && !await confirmDeletion(t("取消收藏这篇论文？"))) {
          pendingSaves.delete(key);
          renderResults({ live: true });
          return;
        }
        const button = actions.querySelector(".action-save");
        button.setAttribute("aria-disabled", "true");
        const ok = await (removing ? removeCollectionEntries("library", [key]) : saveEntry(row));
        pendingSaves.delete(key);
        renderResults({ live: true });
        if (!ok) {
          toast(t("收藏写入失败，请检查本机数据目录"), "err");
        }
      },
    }));
  });

  if (pageCount > 1) {
    wrap.append(resultPagination("bottom", pageCount));
  }
  return wrap;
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
      openAccessOnly: $("only-oa").checked, order: $("result-sort").value,
      sortDirection: $("result-sort-direction").dataset.direction, venue: $("result-venue").value,
      type: $("result-type").value },
    sources: Object.fromEntries([...search.sources, ...search.browserSites].map(source => [
      source, { status: search.sourceStatus[source] || "unknown",
        count: search.sourceCounts[source] ?? null,
        error: typeof search.sourceErrors[source] === "object" && search.sourceErrors[source]
          ? logText(search.sourceErrors[source]) : search.sourceErrors[source] ?? null },
    ])),
    exportedCount: rows.length,
    papers: rows.map(row => {
      const { title, doi, date, site, url } = row;
      return { title, doi, year: yearOf(date), site, url, journalImpactFactor: journalImpact(row) };
    }),
  };
  downloadText(`${exportStem(search)}.search.json`, JSON.stringify(record, null, 2), "application/json");
}

export function wireResults(onYearChange) {
  fillYearOptions();
  for (const kind of ["venue", "type"]) {
    $(`${kind}-filter`).addEventListener("toggle", () => {
      if (kind === "venue") $("venue-option-search").value = "";
      syncFacet(kind);
    });
  }
  $("venue-option-search").addEventListener("input", filterVenueOptions);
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
  $("back-to-search").addEventListener("click", (event) => {
    event.preventDefault();
    $("topic").focus({ preventScroll: true });
    $("search-start").scrollIntoView({ block: "start" });
  });
  const searchVisibility = new IntersectionObserver(([entry]) => {
    $("back-to-search").hidden = entry.isIntersecting;
  });
  searchVisibility.observe($("topic"));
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
  wireSortControl("result-sort", () => {
    resultPage = 0;
    renderResults();
  });
  $("filter-toggle").addEventListener("click", (event) => {
    const button = event.currentTarget;
    button.setAttribute("aria-expanded", String(button.getAttribute("aria-expanded") !== "true"));
    queueSearchViewSave();
  });
  for (const id of ["quick-filter", "only-oa", "result-language",
                    "result-year-from", "result-year-to", "result-venue", "result-type"]) {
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
