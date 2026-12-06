import { $, el } from "./dom.js";
import { locale, t } from "./i18n.js";

const deleteConfirmationKey = "scholarspider.skip-delete-confirmation";
let skipDeleteConfirmation = false;

function setDeleteConfirmationSkipped(skipped) {
  skipDeleteConfirmation = skipped;
  $("restore-delete-confirmation").hidden = !skipped;
}

function saveDeleteConfirmationSkipped(skipped) {
  try {
    if (skipped) localStorage.setItem(deleteConfirmationKey, "yes");
    else localStorage.removeItem(deleteConfirmationKey);
  } catch {
    toast(t("无法保存删除确认设置"), "warn");
    return false;
  }
  setDeleteConfirmationSkipped(skipped);
  return true;
}

export function wireDeleteConfirmation() {
  try {
    setDeleteConfirmationSkipped(localStorage.getItem(deleteConfirmationKey) === "yes");
  } catch { /* Keep confirmations enabled when storage is unavailable. */ }
  $("restore-delete-confirmation").addEventListener("click", () => {
    if (saveDeleteConfirmationSkipped(false)) {
      $("restore-delete-confirmation").closest(".help-page").querySelector("h4").focus();
      toast(t("已恢复删除确认"), "ok");
    }
  });
  window.addEventListener("storage", event => {
    if (event.storageArea === localStorage && (event.key === deleteConfirmationKey || event.key === null)) {
      setDeleteConfirmationSkipped(event.newValue === "yes");
    }
  });
}

export async function confirmDeletion(message) {
  if (skipDeleteConfirmation) return true;
  const dialog = $("collection-delete-dialog");
  if (dialog.open) return false;
  const skipOption = $("skip-delete-confirmation");
  skipOption.checked = false;
  $("collection-delete-title").textContent = message;
  dialog.returnValue = "";
  const closed = new Promise(resolve => dialog.addEventListener("close", resolve, { once: true }));
  dialog.showModal();
  await closed;
  if (dialog.returnValue !== "delete") return false;
  if (skipOption.checked) saveDeleteConfirmationSkipped(true);
  return true;
}

export function wireRecentSearches(input) {
  const key = `scholarspider.recent-search.${input.id}`;
  const list = el("datalist", { id: `${input.id}-recent` });
  let recent = [];
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (Array.isArray(saved)) recent = saved.filter(value => typeof value === "string");
  } catch { /* Use this page's history when storage is unavailable. */ }
  input.after(list);
  input.setAttribute("list", list.id);
  input.autocomplete = "off";
  const render = () => list.replaceChildren(...recent.map(value => el("option", { value })));
  const remember = () => {
    const value = input.value.trim();
    if (!value || value === recent[0]) return;
    recent = [value, ...recent.filter(item => item.toLowerCase() !== value.toLowerCase())].slice(0, 8);
    render();
    try { localStorage.setItem(key, JSON.stringify(recent)); } catch { /* Keep this page's history. */ }
  };
  render();
  input.addEventListener("change", remember);
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229) remember();
  });
}

export function defaultSortDirection(field) {
  return field === "title" ? "asc" : "desc";
}

export function showSortDirection(button, direction = button.dataset.direction) {
  const ascending = direction === "asc";
  const label = t(ascending ? "当前升序，切换为降序" : "当前降序，切换为升序");
  button.dataset.direction = ascending ? "asc" : "desc";
  button.textContent = t(ascending ? "↑ 升序" : "↓ 降序");
  button.setAttribute("aria-label", label);
  button.title = label;
}

export function wireSortControl(id, render) {
  const button = $(`${id}-direction`);
  $(id).addEventListener("change", render);
  button.addEventListener("click", () => {
    showSortDirection(button, button.dataset.direction === "asc" ? "desc" : "asc");
    render();
  });
}

export function compareSortValues(a, b, direction) {
  const missingA = a == null || a === "";
  const missingB = b == null || b === "";
  if (missingA || missingB) return Number(missingA) - Number(missingB);
  const order = typeof a === "number" ? a - b : String(a).localeCompare(String(b));
  return direction === "asc" ? order : -order;
}

const titleCollators = new Map();

export function titleSortKey(value) {
  return String(value ?? "").normalize("NFKD").replace(/\p{M}/gu, "")
    .replace(/[\p{P}\p{S}\s]+/gu, " ").trim();
}

export function compareTitles(a, b, direction = "asc") {
  if (!a || !b) return Number(!a) - Number(!b);
  const language = locale();
  if (!titleCollators.has(language)) {
    titleCollators.set(language, new Intl.Collator(language, { sensitivity: "base", numeric: true }));
  }
  const order = titleCollators.get(language).compare(a, b);
  return direction === "asc" ? order : -order;
}

let deferredUpdates = null;

export function holdResultUpdates() {
  deferredUpdates ??= new Set();
}

export function deferResultUpdate(callback) {
  if (!deferredUpdates) return false;
  deferredUpdates.add(callback);
  return true;
}

export function flushResultUpdates() {
  const updates = deferredUpdates;
  deferredUpdates = null;
  for (const update of updates || []) update();
}

export function toast(message, kind = "") {
  const dialogHost = document.querySelector("dialog[open] [data-toast-host]");
  const host = dialogHost || $("toasts");
  if (!host) return;
  const node = el("div", { class: `toast${kind ? ` ${kind}` : ""}`, text: message });
  if (dialogHost) host.replaceChildren(node);
  else host.append(node);
  const life = kind === "err" ? 7000 : 4000;
  setTimeout(() => {
    node.style.transition = "opacity 200ms";
    node.style.opacity = "0";
    setTimeout(() => node.remove(), 220);
  }, life);
}

export function isDialogOpen() {
  return Boolean(document.querySelector("dialog[open]"));
}
