/* 类型化 API 客户端：dev 走 vite proxy，prod 同源 /api/v1 */

import type {
  Changelog,
  Evalsets,
  FaqData,
  Leaderboard,
  Tally,
  Vote,
  Bank,
  ProbeMatrix,
  SampleResponse,
  ComboAnswer,
  ArenaRound,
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

async function post<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/v1${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`POST ${path} -> ${res.status}`);
  return res.json() as Promise<T>;
}

export const api = {
  leaderboard: () => get<Leaderboard>("/leaderboard", 5000),
  evalsets: () => get<Evalsets>("/evalsets", 60_000),
  bank: () => get<Bank>("/playground/bank", 60_000),
  probe: (force = false) => get<ProbeMatrix>(`/playground/probe${force ? "?force=1" : ""}`),
  sample: (n: number) => post<SampleResponse>("/playground/sample", { n }),
  comboAnswer: (questionId: string, model: string, harness: string) =>
    post<ComboAnswer>("/playground/answer", { question_id: questionId, model, harness }),
  arena: () => post<ArenaRound>("/playground/arena"),
  chatStream: async (
    payload: { question_id?: string; question?: string; model: string; harness: string },
    onEvent: (ev: ChatEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> => {
    const res = await fetch("/api/v1/playground/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal,
    });
    if (!res.ok || !res.body) throw new Error(`chat -> ${res.status}`);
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
  chatStreamText: async (
    question: string,
    model: string,
    harness: string,
    onEvent: (ev: ChatEvent) => void,
  ): Promise<void> => {
    const res = await fetch("/api/v1/playground/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, model, harness }),
    });
    if (!res.ok || !res.body) throw new Error(`chat -> ${res.status}`);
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
        } catch { /* ignore */ }
      }
    }
  },
  faq: () => get<FaqData>("/faq", 60_000),
  changelog: () => get<Changelog>("/changelog", 60_000),
  voteTally: (questionId: string, a: string, b: string) =>
    get<Tally>(
      `/playground/votes?question_id=${encodeURIComponent(questionId)}&combo_a=${encodeURIComponent(a)}&combo_b=${encodeURIComponent(b)}`,
    ),
  vote: (questionId: string, a: string, b: string, vote: Vote) =>
    post<{ ok: boolean }>("/playground/votes", {
      question_id: questionId,
      combo_a: a,
      combo_b: b,
      vote,
    }),
};

export const fmtPct = (v: number | undefined): string =>
  `${((v ?? 0) * 100).toFixed(1)}%`;
