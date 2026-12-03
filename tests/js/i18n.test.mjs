import { test } from "node:test";
import assert from "node:assert/strict";
import { stage } from "./_stage.mjs";

test("UI language switches labels and messages while preserving inserted paper text", async () => {
  const { locale, setLanguage, t } = await (await stage()).load("i18n.js");
  const title = "研究者的原文标题 {1}";
  assert.equal(locale(), "en");
  assert.equal(t("检索"), "Search");
  assert.equal(t("保存检索「{0}」 · {1}", title, "Crossref"), `Saved search “${title}” · Crossref`);
  assert.equal(t(title), title);
  setLanguage("unrecognized");
  assert.equal(locale(), "en");
  setLanguage("zh-CN");
  assert.equal(locale(), "zh-CN");
  assert.equal(t("检索"), "检索");
});
