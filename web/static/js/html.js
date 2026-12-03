/* 模板与转义。
 *
 * 原来每个 innerHTML 都手工写 escapeHtml(...)，30 处。这种写法的问题不是难看，
 * 是**漏一处不会报错**——它只会在某个论文标题带尖括号时变成注入。所以改成默认
 * 转义：html`...${value}...` 里的插值一律先转义，只有显式 raw() 过的才按 HTML 走。
 *
 * 这是 lit-html / htm / 各家的共同做法，这里是它的最小版本。
 */

const ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ENTITIES[ch]);
}

/** 已被转义或被我们生成的 HTML 片段。带上这个类型才允许原样进入模板。 */
export class TrustedHtml {
  constructor(markup) {
    this.value = String(markup);
  }
  toString() {
    return this.value;
  }
}

/** 声明「这段 HTML 是我自己拼的，别再转义」。只应该用在没有外部数据的地方。 */
export function raw(markup) {
  return markup instanceof TrustedHtml ? markup : new TrustedHtml(markup);
}

function piece(value) {
  if (value instanceof TrustedHtml) return value.value;
  // 数组自动拼接，省掉满处的 .map(...).join("")。
  if (Array.isArray(value)) return value.map(piece).join("");
  if (value === null || value === undefined || value === false) return "";
  return escape(value);
}

/** 标签模板：插值默认转义，TrustedHtml 与数组按原样展开。 */
export function html(strings, ...values) {
  let out = strings[0];
  for (let i = 0; i < values.length; i += 1) {
    out += piece(values[i]);
    out += strings[i + 1];
  }
  return new TrustedHtml(out);
}

/** 把模板写进一个元素。模板必须是 html`` 的产物，防住「不小心传了个原始字符串」。 */
export function render(node, template) {
  if (!(template instanceof TrustedHtml)) {
    throw new TypeError("render() 只接受 html`` 的结果，不接受裸字符串");
  }
  node.innerHTML = template.value;
  return node;
}

/** 在已转义的文本里把关键词包进 <mark>。输入必须是 escape() 过的文本。 */
export function mark(escapedText, term) {
  const needle = String(term ?? "").trim();
  if (!needle) return raw(escapedText);
  const pattern = new RegExp(`(${needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")})`, "gi");
  return raw(String(escapedText).replace(pattern, "<mark>$1</mark>"));
}
