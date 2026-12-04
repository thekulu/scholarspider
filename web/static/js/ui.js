import { $, el } from "./dom.js";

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
