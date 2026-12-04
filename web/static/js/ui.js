import { $, el } from "./dom.js";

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
