export interface AdminUser {
  username: string;
  tenant: string;
}

export interface EvaluationToken {
  id: string;
  name: string;
  actor: string;
  scopes: string[];
  issued_by: string;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
  submission_limit: number;
  submissions_used: number;
  submissions_remaining: number;
}

export interface ReviewSubmission {
  submission_id: string;
  dataset: string;
  visibility: "public" | "hidden";
  model: string;
  harness: string;
  evaluation_id: string | null;
  status: string;
  judge_error?: string;
  submission_kind?: "answer" | "artifact";
  verifier_version?: string;
  task_id?: string;
  repeat_index?: number;
  review_status: "pending" | "verified" | "rejected";
  review_revision: number;
  reviewed_set_id: string | null;
  assessment_set_id: string | null;
  artifact_available?: boolean;
  summary: { overall: number; coverage: { submitted: number; expected: number }; complete: boolean } | null;
}

export interface DirectSubmission {
  id: string;
  model: string;
  harness: string;
  evalset_version: string;
  overall: number;
}

export interface ManagedDataset {
  dataset_id: string;
  track: string;
  version: string;
  status: "draft" | "frozen" | "retired";
  builtin?: boolean;
  visibility: "public" | "hidden";
  submission_kind?: "artifact";
  task_count?: number;
  dataset_digest?: string;
}

interface DatasetDraft {
  track: string;
  version: string;
  source_revision: string;
  visibility: ManagedDataset["visibility"];
  knowledge_snapshot?: string;
}

export interface VerifyLMSettings {
  revision: number;
  base_url: string;
  model: string;
  auth_scheme: string;
  has_api_key: boolean;
}

type VerifyLMDraft = Omit<VerifyLMSettings, "has_api_key"> & { api_key?: string };
type VerifyLMConnection = Omit<VerifyLMDraft, "model">;

export interface DatasetSyncItem {
  directory: string;
  dataset_id?: string | null;
  status: "imported" | "unchanged" | "error";
  message?: string | null;
}

export class AdminApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, method = "GET", data?: object, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    method,
    cache: "no-store",
    credentials: "same-origin",
    headers: data ? { "Content-Type": "application/json" } : undefined,
    body: data ? JSON.stringify(data) : undefined,
    signal,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const message = body?.error?.message ?? body?.detail?.message
      ?? (typeof body?.detail === "string" ? body.detail : null) ?? `请求失败（${response.status}）`;
    const fields: { location?: (string | number)[] }[] = body?.error?.details?.fields ?? [];
    const locations = fields.slice(0, 3).map(({ location = [] }) => location.slice(1).join(".")).filter(Boolean);
    throw new AdminApiError(response.status, locations.length ? `${message}（${locations.join("、")}）` : message);
  }
  return response.json();
}

export const adminApi = {
  session: () => request<{ user: AdminUser | null }>("/api/auth/session"),
  login: (username: string, password: string) => request<{ user: AdminUser }>("/api/auth/login", "POST", { username, password }),
  logout: () => request<{ ok: true }>("/api/auth/logout", "POST"),
  changePassword: (currentPassword: string, newPassword: string) =>
    request<{ ok: true }>("/api/auth/password", "POST", { current_password: currentPassword, new_password: newPassword }),
  verifyLM: () => request<VerifyLMSettings>("/api/auth/verify-lm"),
  verifyLMModels: (data: VerifyLMConnection) => request<{ items: string[] }>("/api/auth/verify-lm/models", "POST", data),
  saveVerifyLM: (data: VerifyLMDraft) => request<VerifyLMSettings>("/api/auth/verify-lm", "PUT", data),
  checkVerifyLM: (data: VerifyLMDraft, signal: AbortSignal) =>
    request<{ ok: true }>("/api/auth/verify-lm/check", "POST", data, signal),
  tokens: () => request<{ items: EvaluationToken[] }>("/api/auth/tokens"),
  issue: (data: { name: string; actor: string; scopes: string[]; expires_in_days: number }) =>
    request<EvaluationToken & { token: string }>("/api/auth/tokens", "POST", data),
  revoke: (id: string) => request<EvaluationToken>(`/api/auth/tokens/${encodeURIComponent(id)}`, "DELETE"),
  submissions: (cursor: string, submissionId: string) => {
    const query = new URLSearchParams({ status: submissionId ? "all" : "pending", limit: "25", cursor });
    if (submissionId) query.set("submission_id", submissionId);
    return request<{ items: ReviewSubmission[]; next_cursor: string | null }>(`/api/v2/submissions?${query}`);
  },
  retryJudge: (submissionId: string, verifierVersion = "dspy-judge/1") =>
    request(`/api/v2/submissions/${encodeURIComponent(submissionId)}/rescore`, "POST", {
      verifier_version: verifierVersion,
    }),
  review: (item: ReviewSubmission, decision: "verify" | "reject", reason: string) =>
    request(`/api/v2/submissions/${encodeURIComponent(item.submission_id)}/review`, "POST", {
      decision, reason, assessment_set_id: item.assessment_set_id, review_revision: item.review_revision,
    }),
  directPending: () => request<{ items: DirectSubmission[] }>("/api/v1/admin/submissions?status=pending"),
  reviewDirect: (id: string, decision: "verify" | "reject") =>
    request(`/api/v1/admin/submissions/${encodeURIComponent(id)}/${decision}`, "POST"),
  datasets: (cursor: string) => request<{ items: ManagedDataset[]; next_cursor: string | null }>(
    `/api/v2/datasets?owned=true&limit=25&cursor=${encodeURIComponent(cursor)}`,
  ),
  syncDatasets: () => request<{ items: DatasetSyncItem[] }>("/api/auth/datasets/sync", "POST"),
  createDataset: (data: DatasetDraft) => request<ManagedDataset>("/api/v2/datasets", "POST", data),
  importDataset: (id: string, tasks: Record<string, unknown>[]) =>
    request<{ imported: number; task_count: number }>(`/api/v2/datasets/${encodeURIComponent(id)}/tasks/bulk`, "POST", { tasks }),
  publishDataset: (id: string) => request<ManagedDataset>(`/api/v2/datasets/${encodeURIComponent(id)}/publish`, "POST"),
  retireDataset: (id: string) => request<ManagedDataset>(`/api/v2/datasets/${encodeURIComponent(id)}/retire`, "POST"),
};
