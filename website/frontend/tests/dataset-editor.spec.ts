import { expect, test, type Page } from "@playwright/test";

const file = { name: "ok.jsonl", mimeType: "application/x-ndjson", buffer: Buffer.from('{"id":"q"}') };
const draft = (track: string) => ({
  dataset_id: `${track}@1`, track, version: "1", visibility: "public", status: "draft", task_count: 0,
});

async function openDatasets(page: Page) {
  await page.setViewportSize({ width: 375, height: 820 });
  await page.route("**/api/v2/submissions?**", (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
  await page.goto("/admin");
  await page.getByRole("button", { name: "评测集", exact: true }).press("Enter");
}

test("题集编辑按草稿隔离，上传、发布失败后可键盘重试，取消新版本后不残留预填", async ({ page }) => {
  const first = draft("first");
  const second = draft("second");
  let uploads = 0;
  let publications = 0;
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ json: { user: { username: "admin", tenant: "team" } } }));
  await page.route("**/api/v2/datasets?**", (route) =>
    route.fulfill({ json: { items: [first, second], next_cursor: null } }));
  await page.route("**/api/v2/datasets/second%401/tasks/bulk", (route) => {
    if (++uploads === 1) return route.fulfill({ status: 503 });
    second.task_count = 1;
    return route.fulfill({ json: { imported: 1, task_count: 1 } });
  });
  await page.route("**/api/v2/datasets/second%401/publish", (route) => {
    if (++publications === 1) return route.fulfill({ status: 409 });
    second.status = "frozen";
    return route.fulfill({ json: second });
  });
  await openDatasets(page);
  const edit = page.getByRole("button", { name: "编辑草稿" });
  const editor = page.getByRole("region", { name: "导入题目" });
  const input = page.getByLabel("题目文件");
  await edit.first().press("Enter");
  await expect(editor).toBeFocused();
  await input.setInputFiles(file);
  await edit.last().press("Enter");
  await expect(editor).toContainText("second@1");
  await expect(editor).toBeFocused();
  await expect(input).toHaveValue("");
  await input.setInputFiles(file);
  const upload = page.getByRole("button", { name: "导入 JSONL" });
  await upload.press("Enter");
  await expect(page.getByRole("alert")).toContainText("503");
  await expect(input).toHaveValue(/ok\.jsonl$/);
  await upload.press("Enter");
  await expect(editor).toContainText("已导入 1 道题");
  await expect(input).toHaveValue("");
  const publish = page.getByRole("button", { name: "冻结并发布" });
  page.on("dialog", (dialog) => dialog.accept());
  await publish.press("Enter");
  await expect(page.getByRole("alert")).toContainText("409");
  await expect(editor).toContainText("second@1");
  await publish.press("Enter");
  await expect(editor).toHaveCount(0);
  await page.getByRole("button", { name: "新建版本" }).press("Enter");
  await expect(page.getByLabel("评测集标识")).toHaveValue("second");
  await expect(page.getByLabel("发布范围")).toHaveValue("public");
  await page.getByRole("button", { name: "取消" }).press("Enter");
  await page.getByRole("button", { name: "新建评测集" }).press("Enter");
  await expect(page.getByLabel("评测集标识")).toHaveValue("");
  await expect(page.getByLabel("发布范围")).toHaveValue("hidden");
  await expect(page.getByRole("link", { name: "查看详情" })).toHaveAttribute("href", "/evalsets?dataset=second%401");
  expect([uploads, publications]).toEqual([2, 2]);
});

test("切换账号后旧草稿迟到的 401 不能退出新账号或覆盖当前草稿", async ({ page }) => {
  await page.clock.install();
  let username = "first";
  let release!: () => void;
  const blocked = new Promise<void>((resolve) => { release = resolve; });
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ json: { user: { username, tenant: "team" } } }));
  await page.route("**/api/v2/datasets?**", (route) =>
    route.fulfill({ json: { items: [draft(username)], next_cursor: null } }));
  const path = "**/api/v2/datasets/first%401/tasks/bulk";
  await page.route(path, async (route) => {
    await blocked;
    await route.fulfill({ status: 401 });
  });
  await openDatasets(page);
  const edit = page.getByRole("button", { name: "编辑草稿" });
  await edit.click();
  await page.getByLabel("题目文件").setInputFiles(file);
  const uploading = page.waitForRequest(path);
  await page.getByRole("button", { name: "导入 JSONL" }).click();
  await uploading;
  username = "second";
  await page.clock.fastForward(2000);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.getByText("second@1", { exact: true })).toBeVisible();
  await edit.click();
  const editor = page.getByRole("region", { name: "导入题目" });
  await expect(editor).toContainText("second@1");
  const response = page.waitForResponse(path);
  release();
  await (await response).finished();
  await page.getByRole("button", { name: "刷新版本" }).click({ timeout: 5_000 });
  await expect(editor).toContainText("second@1");
  await expect(page.getByRole("alert")).toHaveCount(0);
});
