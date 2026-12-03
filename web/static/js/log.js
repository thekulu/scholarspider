import { locale, t } from "./i18n.js";

/* 实时日志。
 *
 * 一次抓取几分钟、几百到几千行，而浏览器的节点不是免费的：原来每来一行就
 * 往 <pre> 里塞一个节点、永不回收，长任务跑完页面会明显变卡，而这一点在短
 * 测试里看不出来。
 *
 * 所以分两层：
 *   records  完整数据（有上限），供导出
 *   DOM      最多保留最近 MAX_DOM 行，只负责显示
 * 被挤出 DOM 的行会在顶部留一句说明——静默丢行比丢行本身更糟。
 */

import { $, $$, clear, el } from "./dom.js";
import { fmtHms } from "./format.js";

const MAX_DOM = 1500;
const MAX_RECORDS = 20000;
const LEVEL = /\b(DEBUG|INFO|WARNING|ERROR)\b/;
// 子进程的 logging 已经带 HH:MM:SS，页面自己画时间栏，所以文本里那个要去掉，
// 否则每行都是「19:28:38 19:28:38 INFO ...」。
const LEADING_STAMP = /^\d{2}:\d{2}:\d{2}\s+/;

export const log = {
  records: [],
  received: 0,
  dropped: 0,
  trimmed: 0,   // 被挤出 DOM 的行数
};

function normalize(entry) {
  const text = String(entry?.text ?? "").replace(LEADING_STAMP, "");
  const match = LEVEL.exec(entry?.message || text);
  return {
    ...entry,
    t: entry?.t || 0,
    text,
    level: match ? match[1] : (/^——/.test(text) ? "sys" : "INFO"),
  };
}

export function logText(record) {
  if (record.message) {
    const args = (record.args || []).map((arg) => arg && typeof arg === "object" ? logText(arg) : arg);
    return t(record.message, ...args);
  }
  return (locale() === "en" ? record.en ?? record.text : record.text) || "";
}

export function logError(error) {
  return error.body?.error
    ? { text: error.body.error, en: error.body.error_en }
    : { text: error.message, en: error.english };
}

function lineNode(record) {
  return el(
    "span",
    { class: "l" },
    el("span", { class: "t", text: record.t ? fmtHms(record.t) : "" }),
    el("span", { class: record.level, text: logText(record).replace(LEADING_STAMP, "") }),
  );
}

function trimMarker() {
  const node = el("span", {
    class: "l more",
    text: t("……较早的 {0} 行已从视图里省略（导出仍包含，最多 {1} 行）", log.trimmed, MAX_RECORDS),
  });
  node.dataset.marker = "1";
  return node;
}

/** 追加一批行。重放历史时会一次给很多条，所以批量走一个 fragment。 */
export function appendLines(entries) {
  const pre = $("log");
  if (!pre || !entries?.length) return;

  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 40;
  const batch = [];
  for (const entry of entries) {
    const record = normalize(entry);
    log.records.push(record);
    log.received += 1;
    batch.push(record);
  }
  if (log.records.length > MAX_RECORDS) {
    const excess = log.records.length - MAX_RECORDS;
    log.records.splice(0, excess);
    log.dropped += excess;
  }

  const fragment = document.createDocumentFragment();
  for (const record of batch) fragment.append(lineNode(record));
  pre.append(fragment);

  // 丢掉最老的行，同时数清丢了多少。
  const lines = $$(".l", pre).filter((node) => !node.dataset.marker);
  const excessDom = lines.length - MAX_DOM;
  if (excessDom > 0) {
    for (let i = 0; i < excessDom; i += 1) lines[i].remove();
    log.trimmed += excessDom;
    const old = $$("[data-marker]", pre);
    for (const node of old) node.remove();
    if (log.trimmed > 0) pre.prepend(trimMarker());
  }

  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

export function writeLog(message, ...args) {
  appendLines([{ t: Date.now() / 1000, message, args }]);
}

export function renderSearchLog() {
  const pre = $("log");
  const scrollTop = pre.scrollTop;
  const atBottom = scrollTop + pre.clientHeight >= pre.scrollHeight - 40;
  const fragment = document.createDocumentFragment();
  if (log.trimmed) fragment.append(trimMarker());
  for (const record of log.records.slice(-MAX_DOM)) fragment.append(lineNode(record));
  pre.replaceChildren(fragment);
  pre.scrollTop = atBottom ? pre.scrollHeight : scrollTop;
}

export function clearLog() {
  const pre = $("log");
  if (pre) clear(pre);
  log.records = [];
  log.received = 0;
  log.dropped = 0;
  log.trimmed = 0;
}

export function logAsText() {
  return log.records.map((record) => logText(record).replace(LEADING_STAMP, "")).join("\n");
}

export function downloadLog() {
  const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
  const blob = new Blob([logAsText()], { type: "text/plain;charset=utf-8" });
  const link = el("a", { href: URL.createObjectURL(blob), download: `scholarspider-${stamp}.log` });
  link.click();
  URL.revokeObjectURL(link.href);
}

export function wireLog() {
  $("log-download").addEventListener("click", downloadLog);
}
