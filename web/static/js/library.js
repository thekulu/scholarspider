import { t } from "./i18n.js";

/* 本地收藏夹与检索历史。
 *
 * 收藏和历史写入应用的数据目录，旧版浏览器存储在读取时迁移。
 * 条目按 DOI 优先、标题指纹兜底去重。
 */

import { $ } from "./dom.js";
import { api, post } from "./api.js";

const LIB_KEY = "library";
const SEARCH_KEY = "searches";
const LEGACY_KEYS = {
  [LIB_KEY]: "scholarspider.library.v1",
  [SEARCH_KEY]: "scholarspider.searches.v1",
};
let collections = { library: [], searches: [] };
let writes = Promise.resolve();
const LEGACY_HISTORY = "scholarspider.queries";

function legacy(key) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

function read(key) {
  return collections[key];
}

function write(key, mode, entries) {
  const pending = writes.then(async () => {
    collections = await post("/api/collections", { collection: key, mode, entries });
    return true;
  }).catch(() => false);
  writes = pending;
  return pending;
}

export function loadCollections() {
  const loaded = writes.then(async () => {
    collections = await api("/api/collections");
    const oldQueries = legacy(LEGACY_HISTORY)
      .filter((query) => typeof query === "string" && query.trim())
      .map((query) => historyEntry(query, [], ""));
    for (const key of [LIB_KEY, SEARCH_KEY]) {
      const entries = legacy(LEGACY_KEYS[key]);
      if (key === SEARCH_KEY) entries.push(...oldQueries);
      if (entries.length) {
        collections = await post("/api/collections", { collection: key, mode: "merge", entries });
        try {
          localStorage.removeItem(LEGACY_KEYS[key]);
          if (key === SEARCH_KEY) localStorage.removeItem(LEGACY_HISTORY);
        } catch { /* 可在下次打开时重新合并。 */ }
      }
    }
    refreshLibraryButton();
  });
  writes = loaded.catch(() => {});
  return loaded;
}

export function rowKey(row) {
  const doi = String(row?.doi || "").replace(/^https?:\/\/(dx\.)?doi\.org\//i, "").trim();
  if (doi) return `doi:${doi.toLowerCase()}`;
  return `title:${String(row?.title || "").toLowerCase().replace(/[^\w\u3400-\u9fff]+/g, "")}`;
}

function snapshot(row) {
  return {
    title: row.title || "", authors: row.authors || "", venue: row.venue || "",
    site: row.site || "", date: row.date || "", type: row.type || "",
    doi: row.doi || "", url: row.url || "", pdf_url: row.pdf_url || "",
    abstract: row.abstract || "", citation_count: row.citation_count || 0,
    relevance: row.relevance, source_rank: row.source_rank,
  };
}

export function listLibrary() {
  return read(LIB_KEY);
}

export function libraryCount() {
  return listLibrary().length;
}

export function getEntry(row) {
  const key = rowKey(row);
  return listLibrary().find((entry) => entry.key === key) || null;
}

export function isSaved(row) {
  return Boolean(getEntry(row));
}

export async function saveEntry(row, { tags = [], note = "" } = {}) {
  const key = rowKey(row);
  if (!key || key === "title:") return false;
  const items = read(LIB_KEY);
  const index = items.findIndex((entry) => entry.key === key);
  const entry = {
    key,
    row: snapshot(row),
    tags: [...new Set(tags.map((tag) => String(tag).trim()).filter(Boolean))],
    note: String(note || "").trim(),
    savedAt: index >= 0 ? items[index].savedAt : new Date().toISOString(),
    updatedAt: new Date().toISOString(),
  };
  if (!await write(LIB_KEY, "save", [entry])) return false;
  refreshLibraryButton();
  return true;
}

export async function toggleSaved(row) {
  const key = rowKey(row);
  const items = read(LIB_KEY);
  const index = items.findIndex((entry) => entry.key === key);
  if (index >= 0) {
    if (!await write(LIB_KEY, "remove", [{ key }])) return null;
    refreshLibraryButton();
    return false;
  }
  return await saveEntry(row) ? true : null;
}

export async function removeEntry(key) {
  if (!await write(LIB_KEY, "remove", [{ key }])) return false;
  refreshLibraryButton();
  return true;
}

export function refreshLibraryButton() {
  const button = $("library-btn");
  if (button) button.textContent = t("收藏夹 ({0})", libraryCount());
}

function historyEntry(query, sources, savedAt) {
  const text = query.trim();
  return { key: `history:${text.toLowerCase()}`, query: text, sources, savedAt };
}

export function recordSearch({ query, sources, startedAt, years, browserSites }) {
  return write(SEARCH_KEY, "save", [{ ...historyEntry(query, sources, startedAt), years, browserSites }]);
}

export async function createBackup() {
  await writes;
  const data = await api("/api/collections");
  return { version: 1, ...data };
}

export function restoreBackup(backup) {
  const pending = writes.then(async () => {
    collections = await post("/api/collections", { backup });
    refreshLibraryButton();
  });
  writes = pending.catch(() => {});
  return pending;
}

export function listSearches() {
  const recent = [...read(SEARCH_KEY)].sort((a, b) =>
    String(b.savedAt || "").localeCompare(String(a.savedAt || "")));
  const unique = new Map();
  for (const entry of recent) {
    const query = entry.query?.trim();
    if (query && !unique.has(query.toLowerCase())) unique.set(query.toLowerCase(), entry);
  }
  return [...unique.values()];
}

export function removeSearch(query) {
  const text = query.trim().toLowerCase();
  const entries = read(SEARCH_KEY)
    .filter((entry) => entry.query?.trim().toLowerCase() === text)
    .map(({ key }) => ({ key }));
  return write(SEARCH_KEY, "remove", entries);
}

