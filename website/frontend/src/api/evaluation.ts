import type { operations } from "./evaluation.generated";

export type Result<K extends keyof operations> = operations[K]["responses"] extends {
  200: { content: { "application/json": infer T } };
} ? T : never;
export type EvaluationReport = Result<"evaluation_results">;
export type EvaluationTrace = Result<"trial_trace">;

export async function getPublicBoards(dataset: string) {
  return getPublicBoardData<Result<"list_boards">>(`/leaderboards?${new URLSearchParams({ dataset, profile: "full" })}`);
}

export async function getPublicBoardEntries(board: string, cursor: string) {
  return getPublicBoardData<Result<"board_entries">>(`/leaderboards/${encodeURIComponent(board)}/entries?${
    new URLSearchParams({ cursor, verified_only: "true" })
  }`);
}

async function getPublicBoardData<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v2${path}`, { credentials: "omit", cache: "no-store" });
  if (!response.ok) throw new Error(`榜单请求失败（${response.status}）`);
  return response.json();
}

export class EvaluationAuthError extends Error {}

async function getEvaluationData<T>(path: string, token: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(`/api/v2${path}`, {
    credentials: token ? "omit" : "same-origin",
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const message = data?.error?.message ?? `请求失败（${response.status}）`;
    if (response.status === 401) throw new EvaluationAuthError(message);
    throw new Error(message);
  }
  return response.json();
}

export function getEvaluationReport(evaluationId: string, token: string, signal: AbortSignal) {
  const path = `/evaluations/${encodeURIComponent(evaluationId)}/results?failed_only=true`;
  return getEvaluationData<EvaluationReport>(path, token, signal);
}

export async function getEvaluationTrace(evaluationId: string, taskId: string, repeat: number, token: string, signal: AbortSignal) {
  const query = new URLSearchParams();
  if (taskId) query.set("task_id", taskId);
  query.set("repeat_index", String(repeat));
  query.set("limit", "1");
  const { items } = await getEvaluationData<Result<"evaluation_trials">>(
    `/evaluations/${encodeURIComponent(evaluationId)}/trials?${query}`, token, signal,
  );
  if (!items.length) throw new Error("找不到该 Trial 的追踪记录。");
  return getEvaluationData<EvaluationTrace>(`/trials/${encodeURIComponent(items[0].trial_id)}/trace`, token, signal);
}
