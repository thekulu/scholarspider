import { test } from "node:test";
import assert from "node:assert/strict";
import { stage } from "./_stage.mjs";

const { fmtTime, fmtHms, yearOf } =
  await stage().then((s) => s.load("format.js"));

test("fmtTime 是 分:秒，不进位到小时", () => {
  assert.equal(fmtTime(0), "0:00");
  assert.equal(fmtTime(59), "0:59");
  assert.equal(fmtTime(60), "1:00");
  assert.equal(fmtTime(3599), "59:59");
  assert.equal(fmtTime(3660), "61:00");
});

test("fmtTime 对负数与缺失值给 0:00 而不是 NaN", () => {
  assert.equal(fmtTime(-10), "0:00");
  assert.equal(fmtTime(null), "0:00");
  assert.equal(fmtTime("nonsense"), "0:00");
});

test("时间格式化对非法输入返回空串而不是 Invalid Date", () => {
  assert.equal(fmtHms("nonsense"), "");
  // epoch 0 是合法时间（1970-01-01），不是「没有值」，所以不在这里断言空串。
});

test("fmtHms 补零到秒", () => {
  const epoch = new Date(2024, 0, 2, 3, 4, 5).getTime() / 1000;
  assert.equal(fmtHms(epoch), "03:04:05");
});

test("yearOf 认得各家站点的日期写法", () => {
  assert.equal(yearOf("2026Oct11"), "2026");
  assert.equal(yearOf("2016-09-15"), "2016");
  assert.equal(yearOf("2021"), "2021");
  assert.equal(yearOf("1999"), "1999");
  assert.equal(yearOf("published 1899"), "1899");
});

test("yearOf 不会把被引数或卷号当成年份", () => {
  assert.equal(yearOf(""), "");
  assert.equal(yearOf("n.d."), "");
  assert.equal(yearOf("vol 7 no 3"), "");
  assert.equal(yearOf("1234"), "");
});
