import { english } from "./messages-en.js";

let language = "en";

export function locale() {
  return language;
}

export function setLanguage(value) {
  language = value === "zh-CN" ? "zh-CN" : "en";
}

export function t(message, ...values) {
  const translated = language === "en" && Object.hasOwn(english, message)
    ? english[message] : message;
  return values.length ? translated.replace(/\{(\d+)\}/g, (_, index) => String(values[index])) : translated;
}

const normalize = (text) => text.trim().replace(/\s+/g, " ");

// Capture the app's own static copy before anything renders external data.
// Keep its text nodes and controls in place when the interface language changes.
export function bindPageLanguage(doc) {
  const update = [];
  const bind = (get, set) => {
    const original = get();
    const message = normalize(original);
    if (!Object.hasOwn(english, message)) return;
    let previous = original;
    update.push(() => {
      if (get() !== previous) return; // The application now owns this node's contents.
      let next = original;
      if (language === "en") {
        next = t(message);
        if (/^\s/.test(original) && !/^[.,]/.test(next)) next = " " + next;
        if (/\s$/.test(original)) next += " ";
      }
      set(next);
      previous = next;
    });
  };
  const nodes = doc.createTreeWalker(doc.documentElement, NodeFilter.SHOW_TEXT);
  while (nodes.nextNode()) {
    const node = nodes.currentNode;
    if (!node.parentElement.closest("script, style, [data-original-text]")) {
      bind(() => node.data, (value) => { node.data = value; });
    }
  }
  for (const attr of ["title", "aria-label", "placeholder", "alt"]) {
    for (const node of doc.querySelectorAll(`[${attr}]`)) {
      bind(() => node.getAttribute(attr), (value) => node.setAttribute(attr, value));
    }
  }
  return () => {
    doc.documentElement.lang = language;
    for (const apply of update) apply();
  };
}
