import type { operations } from "./evaluation.generated";

type ReportOperation = operations["evaluation_results"];
type TrialsOperation = operations["evaluation_trials"];
type TraceOperation = operations["trial_trace"];
export type EvaluationReport = ReportOperation["responses"][200]["content"]["application/json"];
export type EvaluationTrace = TraceOperation["responses"][200]["content"]["application/json"];

export async function getPublicBoards(dataset: string) {
  type Boards = operations["list_boards"]["responses"][200]["content"]["application/json"];
  return getPublicBoardData<Boards>(`/leaderboards?${new URLSearchParams({ dataset, profile: "full" })}`);
}

export async function getPublicBoardEntries(board: string, cursor: string) {
  type Entries = operations["board_entries"]["responses"][200]["content"]["application/json"];
  return getPublicBoardData<Entries>(`/leaderboards/${encodeURIComponent(board)}/entries?${
    new URLSearchParams({ cursor, verified_only: "true" })
  }`);
}

async function getPublicBoardData<Result>(path: string): Promise<Result> {
  const response = await fetch(`/api/v2${path}`, { credentials: "omit", cache: "no-store" });
  if (!response.ok) throw new Error(`榜单请求失败（${response.status}）`);
  return response.json();
}

async function getEvaluationData<Result>(
  path: string,
  query: Record<string, string | number | boolean | null | undefined>,
  token: string,
  signal: AbortSignal,
): Promise<Result> {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value != null && value !== "") search.set(name, String(value));
  }
  const queryString = search.toString();
  const url = queryString ? `/api/v2${path}?${queryString}` : `/api/v2${path}`;
  const response = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.error?.message ?? `请求失败（${response.status}）`);
  }
  return response.json();
}

export function getEvaluationReport(evaluationId: string, token: string, signal: AbortSignal) {
  return getEvaluationData<EvaluationReport>(`/evaluations/${encodeURIComponent(evaluationId)}/results`,
    { failed_only: true }, token, signal);
}

export async function getEvaluationTrace(evaluationId: string, taskId: string, repeat: number, token: string, signal: AbortSignal) {
  type Trials = TrialsOperation["responses"][200]["content"]["application/json"];
  const { items } = await getEvaluationData<Trials>(`/evaluations/${encodeURIComponent(evaluationId)}/trials`,
    { task_id: taskId, repeat_index: repeat, limit: 1 }, token, signal);
  if (!items.length) throw new Error("找不到该 Trial 的追踪记录。");
  return getEvaluationData<EvaluationTrace>(`/trials/${encodeURIComponent(items[0].trial_id)}/trace`, {}, token, signal);
}
