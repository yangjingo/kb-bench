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
  MlflowInfo,
  MlflowRuns,
} from "../types/dto";

/* ETag 感知：轮询时若内容未变（304），零数据传输、直接复用上次解析结果 */
const etags = new Map<string, string>();
const bodies = new Map<string, unknown>();

async function get<T>(path: string): Promise<T> {
  const headers: Record<string, string> = {};
  const etag = etags.get(path);
  if (etag) headers["If-None-Match"] = etag;
  const res = await fetch(`/api/v1${path}`, { headers });
  if (res.status === 304) return bodies.get(path) as T;
  if (!res.ok) throw new Error(`GET ${path} -> ${res.status}`);
  const data = (await res.json()) as T;
  const newEtag = res.headers.get("ETag");
  if (newEtag) {
    etags.set(path, newEtag);
    bodies.set(path, data);
  }
  return data;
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
  leaderboard: () => get<Leaderboard>("/leaderboard"),
  evalsets: () => get<Evalsets>("/evalsets"),
  bank: () => get<Bank>("/playground/bank"),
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
  faq: () => get<FaqData>("/faq"),
  changelog: () => get<Changelog>("/changelog"),
  mlflowInfo: () => get<MlflowInfo>("/mlflow/info"),
  mlflowRuns: (limit = 20) => get<MlflowRuns>(`/mlflow/runs?limit=${limit}`),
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
