/* DOM 查询与小工具。
 *
 * 全部是函数，没有模块级的 document 访问——这样 node 能 import 这一整个模块
 * 只为了检查它语法正确、导出齐备，而不需要一个浏览器。
 */

export const $ = (id) => document.getElementById(id);

export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

/** 建元素：el("div", { class: "card" }, child1, "文本")。 */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : String(child));
  }
  return node;
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function setHidden(node, hidden) {
  if (node) node.hidden = Boolean(hidden);
  return node;
}

export function setText(node, text) {
  if (node) node.textContent = String(text ?? "");
  return node;
}

export function setDisabled(node, disabled) {
  if (node) node.disabled = Boolean(disabled);
  return node;
}

/** 防抖：筛选框每敲一个字就重排四百行表格很浪费。 */
export function debounce(fn, wait = 120) {
  let handle = 0;
  return (...args) => {
    clearTimeout(handle);
    handle = setTimeout(() => fn(...args), wait);
  };
}

/** 页面里所有可聚焦元素，供对话框判断焦点是否逃逸。 */
export function focusables(root) {
  return $$(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]),'
    + ' textarea:not([disabled]), iframe, [tabindex]:not([tabindex="-1"])',
    root,
  ).filter((node) => node.offsetParent !== null || node === document.activeElement);
}
