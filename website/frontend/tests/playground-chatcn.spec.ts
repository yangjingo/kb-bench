/* 体验场组件化冒烟：chatcn 组件渲染 / 推荐题 / chips / 流式会话 */
import { test, expect } from "@playwright/test";

const cli = { mode: "cli", installed: true, version: "fixture" };
const online = {
  model_status: "online",
  models: { verify: { model_id: "team/selected-judge", ok: true } },
  harnesses: { PI: cli, OpenCode: cli },
};

test.describe("Playground chatcn 组件", () => {
  test("空状态：标题 + 真实题库推荐 3 题 + 换一批 + composer", async ({ page }) => {
    const errors: string[] = [];
    let probes = 0;
    page.on("pageerror", e => errors.push(String(e)));
    await page.route("**/api/v1/playground/probe**", async (route) => {
      probes++;
      await route.fulfill({ json: online });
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
    await expect.poll(() => probes).toBeGreaterThan(0);
    expect(await page.evaluate(() => performance.getEntriesByType("resource")
      .some((entry) => entry.name.includes("PlaygroundConversation-")))).toBe(false);
    const first = (await suggestions.first().textContent()) ?? "";
    expect(first.length).toBeGreaterThan(4);

    // 切换到本地题库的另一批推荐。
    await page.getByTestId("pg-refresh").click();
    await page.waitForTimeout(200);

    const harnesses = page.getByRole("group", { name: "Harness CLI" });
    await expect(page.locator(".pg-judge")).toContainText("team/selected-judge");
    await expect(page.locator(".pg-judge").getByRole("button")).toHaveCount(1);
    await expect(harnesses.getByRole("button")).toHaveText(["PI", "OpenCode"]);
    await expect(harnesses.getByRole("button", { name: "PI" })).toHaveAttribute("aria-pressed", "true");
    await harnesses.getByRole("button", { name: "OpenCode" }).click();
    await expect(harnesses.getByRole("button", { name: "OpenCode" })).toHaveAttribute("aria-pressed", "true");

    // 用固定 SSE 事件覆盖延迟加载的会话视图。
    const box = page.locator("[data-slot=prompt-input-textarea]");
    await box.fill("用一句话说明什么是RAG。");
    const sent = page.waitForRequest("**/api/v1/playground/chat");
    await box.press("Enter");
    expect((await sent).postDataJSON()).toMatchObject({ model: "team/selected-judge", harness: "OpenCode" });
    await expect(page.locator("[data-slot=message]").first()).toBeVisible({ timeout: 60000 });
    // assistant parts：至少一个 text part
    await expect(page.locator("[data-slot=message-parts], [data-slot=streaming-text]").first())
      .toBeVisible({ timeout: 60000 });
    await expect(page.getByText("这是流式测试答案。")).toBeVisible();

    expect(errors, errors.join("\n")).toHaveLength(0);
  });

  for (const state of ["unconfigured", "offline"]) {
    test(`${state} 禁用发送，重新检测后恢复`, async ({ page }) => {
      await page.setViewportSize({ width: 375, height: 820 });
      let configured = false;
      let sent = 0;
      await page.route("**/api/v1/playground/probe**", (route) => route.fulfill({
        json: configured ? online : { ...online, model_status: state, models: {} },
      }));
      await page.route("**/api/v1/playground/chat", (route) => { sent++; return route.abort(); });
      await page.goto("/playground");
      await expect(page.locator(".pg-judge")).toContainText(state === "offline" ? "暂不可用" : "尚未配置");
      const submit = page.getByRole("button", { name: "发送", exact: true });
      const box = page.locator("[data-slot=prompt-input-textarea]");
      await page.locator("[data-slot=suggestion]").first().click();
      await expect(submit).toBeDisabled();
      await box.fill("待发问题");
      await box.press("Enter");
      await expect(box).toHaveValue("待发问题");
      await expect(page.locator(".pg-judge")).not.toContainText("team/selected-judge");
      await expect(page.getByRole("button", { name: "PI", exact: true })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
      configured = true;
      await page.getByRole("button", { name: "重新检测" }).click();
      await expect(page.locator(".pg-judge")).toContainText("team/selected-judge");
      await expect(submit).toBeEnabled();
      await expect(box).toHaveValue("待发问题");
      expect(sent).toBe(0);
    });
  }
});
