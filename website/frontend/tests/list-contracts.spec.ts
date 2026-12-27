import { expect, test } from "@playwright/test";

test("仅授权的公开原件显示下载，旧版缺字段和无覆盖率的评分仍可读", async ({ page }) => {
  const base = {
    visibility: "public", dataset: "data@one", model: "Model", harness: "Harness",
    status: "scored", review_status: "verified", review_revision: 1,
    assessment_set_id: "set", reviewed_set_id: "set", summary: { overall: 80, passed: 4, total: 5, complete: true },
  };
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ json: { user: { username: "reviewer", tenant: "team" } } }));
  await page.route("**/api/v2/submissions?**", (route) => route.fulfill({ json: { items: [
    { ...base, submission_id: "legacy" },
    { ...base, submission_id: "denied", artifact_available: false },
    { ...base, submission_id: "no-file", assessment_set_id: null, artifact_available: false },
    { ...base, submission_id: "private", visibility: "hidden", artifact_available: true },
    { ...base, submission_id: "allowed", artifact_available: true },
  ], next_cursor: null } }));
  await page.route("**/api/v2/submissions/allowed/artifact", (route) => route.fulfill({
    headers: { "Content-Disposition": 'attachment; filename="allowed.zip"' },
    contentType: "application/zip", body: "fixture",
  }));
  await page.goto("/admin");
  const rows = page.locator(".admin-pending-list li");
  await expect(rows).toHaveCount(5);
  await expect(rows.filter({ hasText: "legacy" })).toContainText("80%");
  const download = page.getByRole("link", { name: "下载原始资产包" });
  await expect(download).toHaveCount(1);
  await expect(download).toHaveAttribute("href", "/api/v2/submissions/allowed/artifact");
  const received = page.waitForEvent("download");
  await download.click();
  expect((await received).suggestedFilename()).toBe("allowed.zip");
});

test("公开题集分页始终省略会话，后台同源列表禁用缓存", async ({ page, context, baseURL }) => {
  await context.addCookies([{ name: "session-marker", value: "test", url: baseURL! }]);
  await page.addInitScript(() => {
    const send = window.fetch;
    window.fetch = (input, init) => {
      if (String(input).startsWith("/api/v2/submissions?")) {
        document.documentElement.dataset.reviewCache = init?.cache;
      }
      return send(input, init);
    };
  });
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ json: { user: { username: "reviewer", tenant: "team" } } }));
  const cursors: string[] = [];
  await page.route("**/api/v2/datasets?**", async (route) => {
    const request = route.request();
    expect((await request.allHeaders()).cookie).toBeUndefined();
    const cursor = new URL(request.url()).searchParams.get("cursor")!;
    cursors.push(cursor);
    await route.fulfill({ json: { items: [], next_cursor: cursor ? null : "next" } });
  });
  await page.route("**/api/v2/submissions?**", async (route) => {
    expect((await route.request().allHeaders()).cookie).toContain("session-marker=test");
    await route.fulfill({ json: { items: [], next_cursor: null } });
  });
  await page.goto("/leaderboard");
  await expect.poll(() => cursors).toEqual(["", "next"]);
  await page.goto("/admin");
  await expect(page.getByText("暂无待审核提交")).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("data-review-cache", "no-store");
});
