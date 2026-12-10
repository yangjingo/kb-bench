/* 体验场组件化冒烟：chatcn 组件渲染 / 推荐题 / chips / 流式会话 */
import { test, expect } from "@playwright/test";

test.describe("Playground chatcn 组件", () => {
  test("空状态：标题 + 真实题库推荐 3 题 + 换一批 + composer", async ({ page }) => {
    const errors: string[] = [];
    let probes = 0;
    page.on("pageerror", e => errors.push(String(e)));
    await page.route("**/api/v1/playground/probe**", async (route) => {
      probes++;
      await route.fulfill({ json: { checked_at: "2026-12-10T10:00:00", ttl: 60, models: {}, harnesses: {} } });
    });
    await page.route("**/api/v1/playground/chat", (route) => route.fulfill({
      contentType: "text/event-stream",
      body: [{ type: "thinking", text: "核对题意" }, { type: "content", text: "这是流式测试答案。" }, { type: "done" }]
        .map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""),
    }));
    await page.goto("/playground");
    await expect(page.getByRole("heading", { name: "体验场" })).toBeVisible({ timeout: 15000 });

    // 题库建议来自真实 bank
    const suggestions = page.locator("[data-slot=suggestion]");
    await expect(suggestions).toHaveCount(3, { timeout: 10000 });
    expect(probes).toBe(0);
    expect(await page.evaluate(() => performance.getEntriesByType("resource")
      .some((entry) => entry.name.includes("PlaygroundConversation-")))).toBe(false);
    const first = (await suggestions.first().textContent()) ?? "";
    expect(first.length).toBeGreaterThan(4);

    // 切换到本地题库的另一批推荐。
    await page.getByTestId("pg-refresh").click();
    await page.waitForTimeout(200);

    // Model / Harness chips
    const combo = page.getByTestId("pg-combo");
    await expect(combo).toContainText("DS41 FLASH");
    await expect(combo).toContainText("PI");
    await combo.click();
    const panel = page.getByTestId("pg-combo-panel");
    await expect(panel).toBeVisible();
    await expect.poll(() => probes).toBe(1);
    await expect(panel.getByRole("button", { name: "DS41 FLASH" })).toBeVisible();
    await panel.getByRole("button", { name: "OpenCode" }).click();
    await expect(combo).toContainText("OpenCode");

    // 用固定 SSE 事件覆盖延迟加载的会话视图。
    const box = page.locator("[data-slot=prompt-input-textarea]");
    await box.fill("用一句话说明什么是RAG。");
    await box.press("Enter");
    await expect(page.locator("[data-slot=message]").first()).toBeVisible({ timeout: 60000 });
    // assistant parts：至少一个 text part
    await expect(page.locator("[data-slot=message-parts], [data-slot=streaming-text]").first())
      .toBeVisible({ timeout: 60000 });
    await expect(page.getByText("这是流式测试答案。")).toBeVisible();

    expect(errors, errors.join("\n")).toHaveLength(0);
  });
});
