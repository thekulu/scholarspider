import { test } from "node:test";
import assert from "node:assert/strict";
import { stage } from "./_stage.mjs";

const mod = await stage().then((s) => s.load("api.js"));
const { ApiError, api, latest } = mod;

test("ApiError 带上 HTTP 状态，并自报是不是取消", () => {
  const error = new ApiError("有任务在跑", 409, { error: "有任务在跑" });
  assert.equal(error.status, 409);
  assert.equal(error.name, "ApiError");
  assert.equal(error.aborted, false);
  assert.ok(error instanceof Error);
});

test("读取响应正文期间超时仍会报告超时", async () => {
  const original = globalThis.fetch;
  const controller = new AbortController();
  const timeout = new DOMException("Source timed out", "TimeoutError");
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => {
      controller.abort(timeout);
      throw new DOMException("Response closed", "AbortError");
    },
  });
  try {
    await assert.rejects(api("/api/topic", { signal: controller.signal }), error => error === timeout);
  } finally {
    globalThis.fetch = original;
  }
});

test("latest 会用新请求取消上一个", async () => {
  const seen = [];
  const original = globalThis.fetch;
  globalThis.fetch = (path, options) => new Promise((resolve, reject) => {
    seen.push(path);
    options.signal.addEventListener("abort", () => {
      reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
    });
    if (path === "/slow") return;                     // 永不完成，等被取消
    resolve({ ok: true, json: async () => ({ path }) });
  });

  try {
    const slot = latest();
    const slow = slot.run("/slow");
    const fast = slot.run("/fast");
    await assert.rejects(slow, (error) => error.name === "AbortError");
    assert.deepEqual(await fast, { path: "/fast" });
    assert.deepEqual(seen, ["/slow", "/fast"]);
  } finally {
    globalThis.fetch = original;
  }
});

test("latest 连续三次只保留最后一次的结果", async () => {
  const original = globalThis.fetch;
  const resolveLast = [];
  globalThis.fetch = (path, options) => new Promise((resolve, reject) => {
    options.signal.addEventListener("abort", () => {
      reject(Object.assign(new Error("aborted"), { name: "AbortError" }));
    });
    resolveLast.push(() => resolve({ ok: true, json: async () => ({ path }) }));
    if (path === "/3") resolveLast[2]();
  });
  try {
    const slot = latest();
    const first = slot.run("/1");
    const second = slot.run("/2");
    const third = slot.run("/3");
    await assert.rejects(first, (e) => e.name === "AbortError");
    await assert.rejects(second, (e) => e.name === "AbortError");
    assert.deepEqual(await third, { path: "/3" });
  } finally {
    globalThis.fetch = original;
  }
});
