import { locale, t } from "./i18n.js";

/* 任务：启动、停止、进度卡、SSE。
 *
 * 事件流用原生 EventSource，但**断线后自己重连**而不是交给它自动重连：
 * 自动重连会用同一个 URL 重发，也就带着连上那一刻的 since，于是断开期间的行
 * 会被再推一遍，日志里出现重复段落。自己重连时拿到当前已收行数，只补新的。
 */

import { $, $$, setDisabled, setHidden, setText } from "./dom.js";
import { api } from "./api.js";
import { fmtTime } from "./format.js";
import { canStartSearch, state } from "./store.js";
import { appendLines, logError, logText, writeLog } from "./log.js";
import { toast } from "./ui.js";
import {
  loadResults, refreshSearchResults, renderSearchOutcome, setSearchProgress, updateExportRecordButton,
} from "./results.js";
import { addNotice, formatFailure } from "./notices.js";

export const STATE_TEXT = {
  working: "进行中",
  found: "已读到候选",
  done: "已完成",
  empty: "没有结果",
  blocked: "被拦住",
  failed: "失败",
};

/* ── 运行状态 ───────────────────────────────────────────────────────── */

export function updateQueryButton() {
  const button = $("search-btn");
  setDisabled(button, !canStartSearch($("topic").value.trim()));
  setText(button, t("检索"));
}

export function updateSearchButton() {
  updateQueryButton();
  updateExportRecordButton();
  renderSearchOutcome();
  for (const example of $$("[data-help-example], [data-history-query]")) {
    setDisabled(example, !canStartSearch(example.textContent.trim()));
  }
}

export function setRunning(running, job) {
  state.browserJobRunning = running;
  updateSearchButton();
  setHidden($("elapsed-pill"), !running);
  if (running) setHidden($("search-results-section"), false);
  if (!state.apiSearchRunning && $("search-status")) {
    setSearchProgress(running ? "正在搜索…" : "");
  }

  clearInterval(state.timer);
  state.timer = null;
  if (!running) return;
  const started = job?.started_at || Date.now() / 1000;
  const tick = () => setText($("elapsed-text"), fmtTime(Date.now() / 1000 - started));
  tick();
  state.timer = setInterval(tick, 1000);
}

export function updateConnectionLabel() {
  setText($("conn-text"), t($("conn-pill")?.dataset.state === "live" ? "已连接" : "连接中"));
  setText($("service-disconnected-text"), t("本地服务已断开"));
  setText($("service-reconnect"), t("重新连接"));
}

function setConnection(name) {
  const pill = $("conn-pill");
  if (pill) pill.dataset.state = name;
  updateConnectionLabel();
}

/* ── SSE ────────────────────────────────────────────────────────────── */

let retries = 0;
let reconnectTimer;
let jobLines = 0;
const serviceLines = new Map();
let pageId = "";
let pageActive = true;

export function serviceDisconnected() {
  state.connected = false;
  state.serviceUnavailable = true;
  setConnection("connecting");
  setHidden($("service-disconnected"), false);
  updateSearchButton();
  if (!reconnectTimer) {
    const delay = Math.min(1000 * 2 ** retries++, 5000);
    reconnectTimer = setTimeout(connect, delay);
  }
}

export function openPageConnection() {
  $("service-reconnect").addEventListener("click", connect);
  const desktopPage = window.scholarSpiderWindowId;
  pageId = desktopPage || crypto.randomUUID();
  window.addEventListener("pagehide", () => {
    pageActive = false;
    if (!desktopPage) {
      navigator.sendBeacon("/api/page/close",
        new Blob([JSON.stringify({ page: pageId })], { type: "application/json" }));
    }
    disconnect();
  });
  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    pageId = desktopPage || crypto.randomUUID();
    pageActive = true;
    connect();
  });
  connect();
}

export function renderServiceLog(lines = []) {
  for (const line of lines) serviceLines.set(line.id, line);
  const sorted = [...serviceLines.values()].sort((a, b) => a.id - b.id);
  for (const line of sorted.splice(0, Math.max(0, sorted.length - 500))) serviceLines.delete(line.id);
  const node = $("service-log");
  node.textContent = sorted.map((line) =>
    `${new Date(line.t * 1000).toLocaleTimeString(locale())} ${logText(line)}`).join("\n");
  node.scrollTop = node.scrollHeight;
}

export function disconnect() {
  clearTimeout(reconnectTimer);
  reconnectTimer = null;
  if (state.source) state.source.close();
  state.source = null;
}

export function connect() {
  if (!pageActive) return;
  disconnect();
  // 只补没收到的那些行，重连不会把断开期间的日志再念一遍。
  const since = state.jobId ? jobLines : 0;
  const source = new EventSource(
    `/api/stream?page=1&page_id=${pageId}&job=${encodeURIComponent(state.jobId ?? "")}&since=${since}`,
  );
  state.source = source;

  source.onopen = () => {
    retries = 0;
    state.connected = true;
    state.serviceUnavailable = false;
    setConnection("live");
    setHidden($("service-disconnected"), true);
    updateSearchButton();
  };
  source.onmessage = (event) => {
    try {
      handleEvent(JSON.parse(event.data));
    } catch {
      // 坏帧不该让整条流停掉。
    }
  };
  source.onerror = () => {
    if (state.source !== source) return;
    source.close();
    state.source = null;
    serviceDisconnected();
  };
}

export function handleEvent(event) {
  if (event.type === "service-history") return renderServiceLog(event.lines);
  if (event.type === "service-log") return renderServiceLog([event.line]);
  if (event.type === "job" && event.job_state) return applyJobState(event.job_state);
  if (event.type === "log" && event.line && event.job === state.jobId) {
    const index = event.index ?? jobLines;
    if (index < jobLines) return undefined;
    jobLines = index + 1;
    return appendLines([event.line]);
  }
  if (event.type === "site") {
    if (["blocked", "failed"].includes(event.state?.state)) {
      addNotice(formatFailure(
        event.site,
        event.state.detail || STATE_TEXT[event.state.state] || t("失败")), "err");
    }
    return undefined;
  }
  if (event.type === "finished" && event.job === state.jobId) return finish(event.status);
  return undefined;
}

function applyJobState(job) {
  if (state.mergeMode && state.searchMeta) {
    const search = state.searchMeta;
    for (const [site, result] of Object.entries(job.sites || {})) {
      search.sourceCounts[site] = result.candidates ?? null;
      search.sourceStatus[site] = result.state === "failed" || result.state === "blocked"
        ? (result.candidates ? "partial" : "failed")
        : job.status === "done" ? "complete" : result.state;
      if (["failed", "blocked"].includes(result.state) && result.detail) {
        search.sourceErrors[site] = result.detail;
      }
    }
  }
  if (state.jobId !== job.id) jobLines = 0;
  state.jobId = job.id;
  state.resultsDir = job.output;
  if (job.lines?.length) {
    // The final "job" event carries the whole log again; the stream already
    // delivered what we have.  Append only what starts after `received`.
    const from = Number(job.lines_from || 0);
    const fresh = job.lines.slice(Math.max(0, jobLines - from));
    if (fresh.length) appendLines(fresh);
    jobLines = Math.max(jobLines, from + job.lines.length);
  }
  if (job.error) addNotice(t("浏览器任务：{0}", job.error), "err");
  const running = job.status === "running";
  setRunning(running, job);
  if (!running) {
    setText($("elapsed-text"), fmtTime(job.elapsed || 0));
    setHidden($("elapsed-pill"), true);
  }
}

let finishedJobId = null;

async function finish(status) {
  const jobId = state.jobId;
  if (jobId === finishedJobId) return;
  finishedJobId = jobId;
  const browser = state.searchMeta?.browser;
  setRunning(false, null);
  if (status !== "done") {
    const titles = { stopped: t("已停止"), failed: t("任务失败") };
    addNotice(t("浏览器任务：{0}", titles[status] || status), "err");
    toast(titles[status] || t("任务结束：{0}", status), status === "failed" ? "err" : "");
    setSearchProgress(titles[status] || t("任务结束"));
  }
  if (state.mergeMode) {
    let readingResults = true;
    try {
      const data = await api(`/api/results${state.resultsDir ? `?dir=${encodeURIComponent(state.resultsDir)}` : ""}`);
      if (!browser || state.jobId !== jobId || state.searchMeta?.browser !== browser) return;
      if (data.error) throw new Error(data.error);
      browser.rows = data.rows || [];
      readingResults = false;
      const search = state.searchMeta;
      for (const site of search.browserSites) {
        const count = browser.rows.filter(row => row.site === site).length;
        search.sourceCounts[site] = count;
        const sourceStatus = search.sourceStatus[site];
        if (["done", "empty"].includes(sourceStatus)) {
          search.sourceStatus[site] = "complete";
        } else if (status !== "done" && sourceStatus !== "complete") {
          search.sourceStatus[site] = count ? "partial" : "failed";
        } else {
          search.sourceStatus[site] ??= "complete";
        }
      }
      await refreshSearchResults(state.searchMeta);
      if (state.searchMeta?.browser !== browser || state.jobId !== jobId) return;
      if (status === "done" && !state.apiSearchRunning) {
        const rows = state.results?.rows || [];
        const pdfs = rows.filter((row) => row.pdf_url).length;
        setSearchProgress(rows.length ? "找到 {0} 条论文 · {1} 条有 PDF" : "", rows.length, pdfs);
      }
    } catch (error) {
      if (state.searchMeta?.browser !== browser || state.jobId !== jobId) return;
      if (readingResults) {
        const search = state.searchMeta;
        for (const site of search.browserSites) {
          search.sourceStatus[site] = "failed";
          search.sourceErrors[site] = error.message;
        }
      }
      toast(t("浏览器站点结果读取失败：{0}", error.message), "err");
      writeLog("ERROR [浏览器任务] {0}", logError(error));
    } finally {
      if (state.searchMeta?.browser === browser && state.jobId === jobId) {
        state.mergeMode = false;
        updateSearchButton();
      }
    }
  } else if (!state.searchMeta) {
    loadResults(state.resultsDir);
  }
}

/* ── 启动 ───────────────────────────────────────────────────────────── */

export async function startJob(path, body, label, { merge = false } = {}) {
  if (merge) state.mergeMode = true;
  try {
    const data = await api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    });
    applyJobState(data.job);
    if (finishedJobId !== data.job.id) setRunning(data.job.status === "running", data.job);
    if (!state.source) connect();
    if (data.job.status !== "running") void finish(data.job.status);
    toast(t("{0}已启动", label));
    return data;
  } catch (error) {
    if (merge) {
      const search = state.searchMeta;
      for (const site of search.browserSites) {
        search.sourceStatus[site] = "failed";
        search.sourceErrors[site] = error.message;
      }
      state.mergeMode = false;
    }
    addNotice(t("浏览器任务：{0}", error.message), "err");
    writeLog("ERROR [浏览器任务] {0}", logError(error));
    toast(error.message, "err");
    return null;
  }
}

/** 打开页面时接上正在跑（或刚结束）的那个任务。 */
export async function resumeRunningJob(savedJobId) {
  const snapshot = await api("/api/state");
  const job = snapshot.current;
  if (!job) return false;
  state.jobId = job.id;
  state.resultsDir = job.output;
  if (savedJobId === job.id && state.searchMeta) {
    state.mergeMode = true;
    state.searchMeta.sourceBatches = [state.results?.rows?.length ? [state.results.rows] : []];
    applyJobState(job);
    if (!snapshot.running) await finish(job.status);
    return true;
  }
  if (snapshot.running) {
    setRunning(true, job);
  } else {
    setRunning(false, job);
    setText($("elapsed-text"), fmtTime(job.elapsed || 0));
  }
  return true;
}
