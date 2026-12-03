import { locale, t } from "./i18n.js";

/* 检索结果、论文详情和 RIS 导出。 */

import { $, $$, clear, el, setDisabled, setText } from "./dom.js";
import { html, render } from "./html.js";
import { latest, post } from "./api.js";
import { yearOf } from "./format.js";
import { state } from "./store.js";
import { toast } from "./ui.js";
import {
  isSaved, toggleSaved,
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
      const renderStart = performance.now();
      renderResults();
      search.timing.renderMs += performance.now() - renderStart;
      search.timing.renders += 1;
    }
  })().finally(() => { search.rendering = null; });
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
  $("result-year-from").value = years[0];
  $("result-year-to").value = years[1];
  renderResults();
}

export function visibleRows() {
  const term = normalise($("quick-filter").value);
  const language = $("result-language").value;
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
  setDisabled($("export-record"), !state.searchMeta || !state.results || state.mergeMode
    || state.apiSearchRunning || state.browserJobRunning || state.browserJobPending);
}

export function renderResults() {
  const host = $("results");
  clear(host);
  const data = state.results;
  const allRows = data?.rows || [];
  $("result-filters").hidden = !allRows.length && !state.searchMeta?.years?.some(Boolean);
  setDisabled($("export-btn"), true);
  updateExportRecordButton();
  const count = $("filter-count");
  setText(count, "");
  if (!data) return;

  const { rows } = visibleRows();
  setDisabled($("export-btn"), !rows.length);
  if (rows.length !== allRows.length) {
    setText(count, t("显示 {0} / {1} 篇论文", rows.length, allRows.length));
  }
  if (!rows.length && allRows.length) {
    render(host, emptyState(t("没有符合筛选的条目"), t("换个筛选条件，或者清空筛选框。")));
  }
  if (rows.length) host.append(rowsGroup(rows));
}

function emptyState(title, text) {
  return html`<div class="empty-state short">
    <div class="empty-glyph">◌</div>
    <h2>${title}</h2>
    <p>${text}</p>
  </div>`;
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

function openPdf(url) {
  const target = paperUrl(url);
  if (target) window.open(target, "_blank", "noopener");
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

  const comparableDoi = (value) => normalise(value)
    .replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/, "");
  body.append(el("h4", { class: "paper-subhead", text: t("全文与来源") }));
  const links = [];
  if (row.pdf_url) links.push(["PDF", row.pdf_url]);
  if (row.doi) links.push(["DOI", `https://doi.org/${comparableDoi(row.doi)}`]);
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
  const wrap = el("div", { style: "overflow-x:auto" });
  const table = el("table", { class: "row-table topic-results", role: "table" });
  render(table, html`
    <thead role="rowgroup"><tr role="row">
      <th scope="col" role="columnheader">${t("标题")}</th>
      <th scope="col" role="columnheader">${t("来源")}</th>
      <th scope="col" role="columnheader">${t("年份")}</th>
      <th scope="col" role="columnheader">${t("被引")}</th>
      <th scope="col" role="columnheader" aria-label="${t("操作")}"></th>
    </tr></thead>
    <tbody role="rowgroup">${shown.map((row) => html`
      <tr role="row">
        <td role="cell" class="row-title" title="${row.title || ""}">
          <span class="row-title-text">${row.title || t("（无标题）")}</span>
          ${row.abstract ? html`<span class="row-abstract">${row.abstract}</span>` : null}
        </td>
        <td role="cell" class="mono small">
          <span class="access-tag ${row.pdf_url ? "ok" : ((row.doi || row.url) ? "sub" : "meta")}"
                title="${row.pdf_url ? t("可直接打开开放全文") : t("来源可能需要机构登录或订阅")}">${accessLabel(row)}</span>
          ${siteLabel(row.site || "")}
          ${row.venue ? html`<span class="row-venue" title="${row.venue}">${row.venue}</span>` : null}
        </td>
        <td role="cell" class="num"><span class="compact-label" aria-hidden="true">${t("年份")}</span> ${yearOf(row.date)}</td>
        <td role="cell" class="num"><span class="compact-label" aria-hidden="true">${t("被引")}</span> ${row.citation_count ?? "—"}</td>
        <td role="cell"><span class="row-actions"></span></td>
      </tr>`)}</tbody>
  `);
  wrap.append(table);

  // 行内按钮要挂函数，模板里放不下，渲染完再补。
  $$("tbody tr", table).forEach((tr, index) => {
    const row = shown[index];
    const actions = tr.querySelector(".row-actions");
    if (row.pdf_url) {
      const pdf = el("button", {
        class: "btn primary small action-pdf",
        text: t("下载 PDF"),
        title: t("在新标签打开全文；浏览器的 PDF 阅读器可直接保存"),
      });
      pdf.addEventListener("click", () => openPdf(row.pdf_url));
      actions.append(pdf);
    }
    actions.append(el("button", {
      class: "btn subtle small action-save",
      text: isSaved(row) ? t("已收藏") : t("收藏"),
      "aria-pressed": String(isSaved(row)),
      onclick: async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        const saved = await toggleSaved(row);
        button.disabled = false;
        if (saved === null) {
          toast(t("收藏写入失败，请检查本机数据目录"), "err");
          return;
        }
        button.textContent = saved ? t("已收藏") : t("收藏");
        button.setAttribute("aria-pressed", String(saved));
      },
    }));
    actions.append(el("button", {
      class: "btn subtle small action-detail",
      text: t("详情"),
      onclick: () => openPaperDetail(row),
    }));
    const original = row.url || (row.doi ? `https://doi.org/${String(row.doi).replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, "")}` : "");
    if (original) {
      actions.append(el("button", {
        class: "btn subtle small action-original",
        text: t("原文"),
        title: t("打开来源页面"),
        onclick: () => openPdf(original),
      }));
    }
  });

  const node = wrap;
  if (pageCount > 1) {
    const nav = el("nav", { class: "paper-links", "aria-label": t("结果分页") });
    for (const [offset, label] of [[-1, t("上一页")], [1, t("下一页")]]) {
      const target = resultPage + offset;
      const button = el("button", { class: "btn subtle small", text: label, onclick: () => {
        resultPage = target;
        renderResults();
        $("results").querySelector(".row-table")?.scrollIntoView({ block: "start" });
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
  const sortButtons = $$("#sort-tabs button[data-sort]");
  for (const button of sortButtons) {
    button.addEventListener("click", () => {
      resultSort = button.dataset.sort;
      for (const option of sortButtons) {
        option.classList.toggle("active", option === button);
        option.setAttribute("aria-pressed", String(option === button));
      }
      resultPage = 0;
      renderResults();
    });
  }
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
