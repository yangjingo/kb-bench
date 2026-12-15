import type { operations } from "./evaluation.generated";

export type DatasetOverview = operations["get_dataset_overview"]["responses"][200]["content"]["application/json"];

export interface DatasetVersionSummary {
  dataset_id: string;
  status: "draft" | "frozen" | "retired";
  visibility: "public" | "hidden";
  task_count: number;
  attribution?: DatasetOverview["dataset"]["attribution"];
  submission_kind?: "artifact";
}

async function get<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v2/datasets${path}`, { credentials: "omit" });
  if (!response.ok) throw new Error(`评测集请求失败（${response.status}）`);
  return response.json();
}

export async function getDatasetCatalog() {
  const datasets: DatasetVersionSummary[] = [];
  let cursor = "";
  do {
    const { items, next_cursor } = await get<{ items: DatasetVersionSummary[]; next_cursor: string | null }>(
      `?status=frozen&limit=100&cursor=${encodeURIComponent(cursor)}`,
    );
    datasets.push(...items.filter((item) => item.visibility === "public"));
    cursor = next_cursor ?? "";
  } while (cursor);
  return datasets;
}

export function getDatasetOverview(id: string) {
  return get<DatasetOverview>(`/${encodeURIComponent(id)}/overview`);
}
