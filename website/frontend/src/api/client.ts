/* 类型化 API 客户端：dev 走 vite proxy，prod 同源 /api/v1 */

import type {
  Changelog,
  Evalsets,
  FaqData,
  Leaderboard,
  Bank,
  PlaygroundOptions,
  ChatEvent,
} from "../types/dto";

const responses = new Map<string, { data: unknown; etag: string | null; checkedAt: number }>();
const inFlight = new Map<string, Promise<unknown>>();

async function get<T>(path: string, maxAge = 0): Promise<T> {
  const cached = responses.get(path);
  if (cached && Date.now() - cached.checkedAt < maxAge) return cached.data as T;
  const pending = inFlight.get(path);
  if (pending) return pending as Promise<T>;
  const headers: Record<string, string> = {};
  if (cached?.etag) headers["If-None-Match"] = cached.etag;
  const request = fetch(`/api/v1${path}`, { headers }).then(async (res) => {
    if (res.status === 304 && cached) {
      cached.checkedAt = Date.now();
      return cached.data as T;
    }
    if (!res.ok) throw new Error(`GET ${path} -> ${res.status}`);
    const data = await res.json() as T;
    const etag = res.headers.get("ETag");
    if (maxAge || etag) responses.set(path, { data, etag, checkedAt: Date.now() });
    else responses.delete(path);
    return data;
  });
  inFlight.set(path, request);
  try {
    return await request;
  } finally {
    inFlight.delete(path);
  }
}

export const api = {
  leaderboard: () => get<Leaderboard>("/leaderboard", 5000),
  evalsets: () => get<Evalsets>("/evalsets", 60_000),
  bank: () => get<Bank>("/playground/bank", 60_000),
  async playgroundOptions(force = false): Promise<PlaygroundOptions> {
    // 服务端已经选定裁判模型并返回已安装的 CLI。
    const result = await get<{
      model_status: string;
      models: { verify?: { model_id: string } };
      harnesses: Record<string, unknown>;
    }>(`/playground/probe${force ? "?force=1" : ""}`);
    return {
      model: result.models.verify?.model_id ?? null,
      harnesses: Object.keys(result.harnesses),
      unconfigured: result.model_status === "unconfigured",
    };
  },
  chatStream: async (
    payload: { question: string; model: string; harness: string },
    onEvent: (ev: ChatEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> => {
    const res = await fetch("/api/v1/playground/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    });
    if (!res.ok || !res.body) {
      const error = await res.json().catch(() => null);
      throw new Error(typeof error?.detail === "string" ? error.detail : `请求失败（${res.status}）`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop() ?? "";
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        try {
          onEvent(JSON.parse(line.slice(5).trim()) as ChatEvent);
        } catch {
          /* 忽略非 JSON 心跳 */
        }
      }
    }
  },
  faq: () => get<FaqData>("/faq", 60_000),
  changelog: () => get<Changelog>("/changelog", 60_000),
};

export const fmtPct = (v: number | undefined): string =>
  `${((v ?? 0) * 100).toFixed(1)}%`;
