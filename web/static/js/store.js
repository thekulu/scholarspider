import { t } from "./i18n.js";

/* 当前搜索状态与界面主题。 */

export const state = {
  jobId: null,
  browserJobRunning: false,
  browserJobPending: false,
  apiSearchRunning: false,
  mergeMode: false,
  source: null,
  timer: null,
  resultsDir: null,
  connected: false,
  serviceUnavailable: false,
  results: null,
  notices: [],
  searchMeta: null,
  theme: "dark",
};

export function searchRunning() {
  return state.apiSearchRunning || state.browserJobRunning || state.browserJobPending || state.mergeMode;
}

export function canStartSearch(topic) {
  if (state.serviceUnavailable) return false;
  if (state.browserJobRunning || state.browserJobPending || state.mergeMode) return false;
  return !state.apiSearchRunning || Boolean(topic && topic !== state.searchMeta?.query);
}

const THEME_KEY = "scholarspider.theme";

export function storedTheme() {
  try {
    return localStorage.getItem(THEME_KEY);
  } catch {
    return null;
  }
}

/** 没存过就跟随系统。页面在 <head> 里已经设过一次，这里只是把状态对齐。 */
export function preferredTheme() {
  const stored = storedTheme();
  if (stored === "dark" || stored === "light") return stored;
  return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

export function applyTheme(theme) {
  state.theme = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = state.theme;
  try {
    localStorage.setItem(THEME_KEY, state.theme);
  } catch {
    // 同上。
  }
  const button = document.getElementById("theme-btn");
  if (button) {
    const next = state.theme === "dark" ? t("浅色") : t("深色");
    button.title = t("切到{0}（Ctrl+D）", next);
    button.setAttribute("aria-label", t("切换到{0}主题", next));
  }
}

export const toggleTheme = () => applyTheme(state.theme === "dark" ? "light" : "dark");
