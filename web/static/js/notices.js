import { t } from "./i18n.js";

/* 异常提示条。
 *
 * 搜索失败不再只埋在折叠日志里：每个来源/浏览器站点只留一条，重复的跳过。
 * 这是提示，不打断结果；没有异常时整条隐藏。
 */

import { $, clear, el } from "./dom.js";
import { logText } from "./log.js";
import { siteLabel } from "./results.js";
import { searchRunning, state } from "./store.js";
import { deferResultUpdate } from "./ui.js";

const INTERNATIONAL_SOURCES = new Set([
  "arxiv", "pubmed", "europepmc", "openreview", "hal", "zenodo",
  "nber", "inspire", "ads", "doaj", "openaire", "zbmath",
]);

/** 返回 {level, reason, action}；level 只决定颜色，不决定是否显示。 */
export function classifyFailure(source, message) {
  const text = String(message || "");
  const lower = text.toLowerCase();
  if (String(source).startsWith("venue:")) source = "venue";
  if (/429|too many requests|rate.?limit/.test(lower)) {
    return {
      level: "warn",
      reason: t("请求被限流（429）"),
      action: t("稍后重试，或换其他来源"),
    };
  }
  if (/401|403|unauthorized|forbidden|api.?key|invalid.?key|api.?token|access.?token|missing.*token|ads_api_token/.test(lower)) {
    return {
      level: "err",
      reason: t("未授权或 API key 无效"),
      action: t("检查对应 key / 机构权限，不要反复重试"),
    };
  }
  if (/412|cloudflare|waf|blocked|access restricted|fault filter|precondition/.test(lower)) {
    return {
      level: "err",
      reason: t("站点 WAF / 拒绝访问"),
      action: t("降低频率，稍后重试，或换其他来源；不要尝试绕过"),
    };
  }
  if (/captcha|verification|slider|验证码|滑块|安全验证/.test(lower)) {
    return {
      level: "warn",
      reason: t("需要人工验证"),
      action: t("在打开的浏览器里手动完成滑块/验证码后重试"),
    };
  }
  if (/login|登录|institution|subscription|paywall|订阅|机构/.test(lower)) {
    return {
      level: "err",
      reason: t("需要登录或机构订阅"),
      action: t("完成机构登录；无权限时改用开放副本或文献传递"),
    };
  }
  if (/no such column|no module named|sqlite|database is locked|index.*(missing|fail)/.test(lower)) {
    return {
      level: "err",
      reason: t("本地索引读取失败"),
      action: t("稍后重试；若持续出现，检查 out/index 下的索引文件"),
    };
  }
  if (/no space|permission|winerror 32|eacces|denied/.test(lower)) {
    return {
      level: "err",
      reason: t("文件写入失败"),
      action: t("关闭占用文件的程序，换输出目录，或检查磁盘空间"),
    };
  }
  if (/webdriver|session not created|edge.*(fail|error)|driver.*(fail|error)/.test(lower)) {
    return {
      level: "err",
      reason: t("浏览器启动失败"),
      action: t("关闭其他浏览器窗口后重试"),
    };
  }
  if (/timeout|timed out|超时/.test(lower)) {
    return {
      level: "warn",
      reason: t("来源响应超时"),
      action: t("稍后重试，或换其他来源"),
    };
  }
  if (/connection|network|dns|ssl|eof|远程|unreachable/.test(lower)) {
    return {
      level: "err",
      reason: t("网络不可达或超时"),
      action: INTERNATIONAL_SOURCES.has(source)
        ? t("检查 VPN/代理（使用机构允许的合规网络），或改查中文库")
        : t("检查 VPN/代理或目标站点是否可达"),
    };
  }
  if (/5\d\d|service unavailable|bad gateway|internal server/.test(lower)) {
    return {
      level: "warn",
      reason: t("上游服务暂时不可用"),
      action: t("稍后重试，或换其他来源"),
    };
  }
  if (/json|parse|unexpected token|expecting value|格式/.test(lower)) {
    return {
      level: "warn",
      reason: t("返回格式异常（可能是站点改版）"),
      action: t("重试；若持续出现，记录来源和时间供排查"),
    };
  }
  return {
    level: INTERNATIONAL_SOURCES.has(source) ? "err" : "warn",
    reason: INTERNATIONAL_SOURCES.has(source)
      ? t("VPN/代理或站点暂时不可用")
      : t("来源暂时不可用"),
    action: t("稍后重试，或换其他来源"),
  };
}

export function formatFailure(source, message) {
  const raw = String(message || "")
    .replace(new RegExp(`^${source}\\s*[:：]\\s*`, "i"), "")
    .trim();
  const label = siteLabel(source);
  if (!raw) return t("{0}：未知错误", label);
  if (/\b429\b|too many requests|rate.?limit/i.test(raw)) {
    return t("{0}：请求被限流（429），请稍后重试。", label);
  }
  const { reason, action } = classifyFailure(source, raw);
  return t("{0}：{1}（原因：{2} · 处理：{3}）", label, raw, reason, action);
}

export function clearNotices() {
  state.notices = [];
  renderNotices();
}

export function addNotice(text, kind = "warn") {
  const message = String(text || "").trim();
  if (!message) return;
  if (!state.notices) state.notices = [];
  if (state.notices.some((item) => item.text === message)) return;
  state.notices.push({ text: message, kind });
  renderNotices();
}

export function renderNotices() {
  if (deferResultUpdate(renderNotices)) return;
  const host = $("notice-bar");
  if (!host) return;
  clear(host);
  const search = state.searchMeta;
  const sourceIssues = (search?.sources || []).flatMap(source => {
    const detail = search.sourceErrors[source];
    if (!detail) return [];
    return [{
      text: formatFailure(source, typeof detail === "string" ? detail : logText(detail)),
      kind: search.sourceStatus[source] === "partial" ? "warn" : "err",
      retry: search.sourceStatus[source] === "failed" ? source : null,
    }];
  });
  const items = [...sourceIssues, ...state.notices];
  host.hidden = items.length === 0;
  if (!items.length) return;
  const hasIssue = items.some((item) => item.kind !== "info");
  host.append(el("span", {
    class: "notice-label", text: hasIssue ? t("本次检索异常") : t("本次检索提示"),
  }));
  const list = el("div", { class: "notice-items" });
  host.append(list);
  for (const item of items) {
    const label = el("span", {
      class: `notice ${item.kind === "err" ? "err" : item.kind === "info" ? "info" : "warn"}`,
      text: item.text,
      title: item.text,
    });
    if (!item.retry) {
      list.append(el("div", { class: "notice-with-action" }, label));
      continue;
    }
    const button = el("button", {
      class: "btn subtle notice-retry", type: "button", text: t("重试"),
      disabled: searchRunning(), dataset: { retrySource: item.retry },
    });
    button.setAttribute("aria-label", t("重试来源 {0}", siteLabel(item.retry)));
    list.append(el("div", { class: "notice-with-action" }, label, button));
  }
}
