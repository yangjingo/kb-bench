import type { Result } from "./evaluation";

export type DatasetOverview = Result<"get_dataset_overview">;
export type DatasetVersionSummary = Result<"list_datasets">["items"][number];

async function get<T>(path: string): Promise<T> {
  const response = await fetch(`/api/v2/datasets${path}`, { credentials: "omit" });
  if (!response.ok) throw new Error(`评测集请求失败（${response.status}）`);
  return response.json();
}

export async function getDatasetCatalog() {
  const datasets: DatasetVersionSummary[] = [];
  let cursor = "";
  do {
    const { items, next_cursor } = await get<Result<"list_datasets">>(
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
