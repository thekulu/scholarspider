import assert from "node:assert/strict";
import test from "node:test";
import { stage } from "./_stage.mjs";

test("error classification is specific, not VPN-by-default", async () => {
  const modules = await stage();
  const { setLanguage } = await modules.load("i18n.js");
  const { classifyFailure } = await modules.load("notices.js");
  setLanguage("zh-CN");
  assert.equal(classifyFailure("crossref", "HTTP Error 429").reason, "请求被限流（429）");
  assert.equal(classifyFailure("arxiv", "The source timed out.").reason, "来源响应超时");
  assert.equal(classifyFailure("ads", "ADS 需要环境变量 ADS_API_TOKEN").reason, "未授权或 API key 无效");
  assert.equal(classifyFailure("venue:acl", "unexpected token <").reason, "返回格式异常（可能是站点改版）");
  assert.equal(classifyFailure("venue:acl", "no such column: p.pdf_url").reason, "本地索引读取失败");
});
