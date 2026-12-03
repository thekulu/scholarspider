import { test } from "node:test";
import assert from "node:assert/strict";
import { stage } from "./_stage.mjs";

const { escape, html, raw, mark, render, TrustedHtml } = await stage().then((s) => s.load("html.js"));

test("escape 覆盖五个有特殊含义的字符", () => {
  assert.equal(escape("&<>\"'"), "&amp;&lt;&gt;&quot;&#39;");
});

test("escape 对 null 与 undefined 给空串", () => {
  assert.equal(escape(null), "");
  assert.equal(escape(undefined), "");
  assert.equal(escape(0), "0");
  assert.equal(escape(false), "false");
});

test("html 默认转义插值", () => {
  const out = html`<span title="${"a\"b"}">${"<b>x</b>"}</span>`;
  assert.equal(out.value, '<span title="a&quot;b">&lt;b&gt;x&lt;/b&gt;</span>');
});

test("一个带尖括号的标题不会变成标签", () => {
  // 这就是这个模块存在的理由：论文标题里出现 <script> 不该执行它。
  const title = '<script>alert(1)</script>';
  const out = html`<td>${title}</td>`;
  assert.ok(!out.value.includes("<script>"));
  assert.ok(out.value.includes("&lt;script&gt;"));
});

test("属性里注入不出来", () => {
  const evil = '" onmouseover="alert(1)';
  const out = html`<td title="${evil}">x</td>`;
  assert.ok(!out.value.includes('onmouseover="alert'));
});

test("raw 过的片段按原样保留", () => {
  const inner = raw("<em>ok</em>");
  assert.equal(html`<p>${inner}</p>`.value, "<p><em>ok</em></p>");
});

test("html 的产物还能再嵌进 html", () => {
  const inner = html`<b>${"<i>"}</b>`;
  assert.equal(html`<div>${inner}</div>`.value, "<div><b>&lt;i&gt;</b></div>");
});

test("数组逐项展开，每一项单独转义", () => {
  const out = html`${["<a>", "<b>"]}`;
  assert.equal(out.value, "&lt;a&gt;&lt;b&gt;");
});

test("数组里混着 raw 片段时只放行那一个", () => {
  const out = html`${[raw("<hr>"), "<b>"]}`;
  assert.equal(out.value, "<hr>&lt;b&gt;");
});

test("空值不产生 undefined 字样", () => {
  assert.equal(html`[${null}${undefined}${false}]`.value, "[]");
});

test("html 返回的是可信类型，不是裸字符串", () => {
  assert.ok(html`x` instanceof TrustedHtml);
  assert.equal(typeof html`x`.value, "string");
});

test("render 拒绝裸字符串", () => {
  // 这一条是防自己：哪天有人图省事直接把拼好的字符串交给 render，
  // 就等于把整个模块的默认转义绕过去了。
  const fake = { innerHTML: "" };
  assert.throws(() => render(fake, "<b>raw</b>"), TypeError);
  assert.throws(() => render(fake, null), TypeError);
});

test("render 写入 html 的产物", () => {
  const fake = { innerHTML: "" };
  render(fake, html`<i>${"<x>"}</i>`);
  assert.equal(fake.innerHTML, "<i>&lt;x&gt;</i>");
});

test("mark 把关键词包进 mark", () => {
  assert.equal(mark("the cat sat", "cat").value, "the <mark>cat</mark> sat");
});

test("mark 匹配大小写但保留原文大小写", () => {
  assert.equal(mark("The CAT sat", "cat").value, "The <mark>CAT</mark> sat");
});

test("mark 的关键词按字面量处理，不当正则", () => {
  // 搜索框里输入 a(b 不该抛异常，也不该匹配到 ab。
  const out = mark("a(b)c and abc", "a(b)");
  assert.equal(out.value, "<mark>a(b)</mark>c and abc");
});

test("mark 遇到空关键词原样返回", () => {
  assert.equal(mark("abc", "").value, "abc");
  assert.equal(mark("abc", "   ").value, "abc");
});

test("mark 的结果是可信类型，能直接进模板", () => {
  assert.ok(mark("x", "x") instanceof TrustedHtml);
  assert.equal(html`<p>${mark("a cat", "cat")}</p>`.value, "<p>a <mark>cat</mark></p>");
});

test("mark 不会把已经转义的实体再破坏掉", () => {
  const escaped = escape("a & b cat");
  const out = mark(escaped, "cat");
  assert.ok(out.value.includes("a &amp; b"));
  assert.ok(out.value.includes("<mark>cat</mark>"));
});
