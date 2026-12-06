import { locale, t } from "./i18n.js";

export class ApiError extends Error {
  constructor(message, status = 0, body = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
  get aborted() {
    return this.name === "AbortError";
  }
}

export async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    if (options.signal?.aborted) throw options.signal.reason;
    if (error?.name === "AbortError") throw error;
    throw new ApiError(t("连不上本地服务，它还在跑吗？"), 0, {
      error: "连不上本地服务，它还在跑吗？",
      error_en: "Could not connect to the local service.",
    });
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    if (options.signal?.aborted) throw options.signal.reason;
    // HTTP 层可能返回非 JSON 错误。
  }
  if (!response.ok) {
    const message = (body?.error && (locale() === "en"
      ? t(body.error_en || body.error) : body.error)) || t("请求失败（HTTP {0}）", response.status);
    throw new ApiError(message, response.status, body);
  }
  return body;
}

export function post(path, body, options = {}) {
  return api(path, {
    ...options,
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
}

/** 一个可取消的请求槽：新请求进来就掐掉上一个。 */
export function latest() {
  let controller = null;
  return {
    async run(path, options = {}) {
      if (controller) controller.abort();
      controller = new AbortController();
      const signal = controller.signal;
      try {
        const result = await api(path, { ...options, signal });
        if (signal.aborted) throw Object.assign(new Error("aborted"), { name: "AbortError" });
        return result;
      } finally {
        if (controller && controller.signal === signal) controller = null;
      }
    },
  };
}
