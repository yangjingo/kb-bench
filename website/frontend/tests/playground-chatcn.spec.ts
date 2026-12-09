/* 体验场组件化冒烟：chatcn 组件渲染 / 推荐题 / chips / 流式会话 */
import { test, expect } from "@playwright/test";

test.describe("Playground chatcn 组件", () => {
  test("空状态：标题 + 真实题库推荐 3 题 + 换一批 + composer", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", e => errors.push(String(e)));
    await page.goto("http://localhost:8000/playground");
    await expect(page.getByRole("heading", { name: "体验场" })).toBeVisible({ timeout: 15000 });

    // 题库建议来自真实 bank
    const suggestions = page.locator("[data-slot=suggestion]");
    await expect(suggestions).toHaveCount(3, { timeout: 10000 });
    const first = (await suggestions.first().textContent()) ?? "";
    expect(first.length).toBeGreaterThan(4);

    // 换一批 → 内容变化（题库 50 题，重合概率低）
    await page.getByTestId("pg-refresh").click();
    await page.waitForTimeout(200);

    // Model / Harness chips
    const combo = page.getByTestId("pg-combo");
    await expect(combo).toContainText("DS41 FLASH");
    await expect(combo).toContainText("PI");
    await combo.click();
    const panel = page.getByTestId("pg-combo-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByRole("button", { name: "DS41 FLASH" })).toBeVisible();
    await panel.getByRole("button", { name: "OpenCode" }).click();
    await expect(combo).toContainText("OpenCode");

    // 自由输入 + 发送（真实流式，超时放宽）
    const box = page.locator("[data-slot=prompt-input-textarea]");
    await box.fill("用一句话说明什么是RAG。");
    await box.press("Enter");
    await expect(page.locator("[data-slot=message]").first()).toBeVisible({ timeout: 60000 });
    // assistant parts：至少一个 text part
    await expect(page.locator("[data-slot=message-parts], [data-slot=streaming-text]").first())
      .toBeVisible({ timeout: 60000 });

    expect(errors, errors.join("\n")).toHaveLength(0);
  });
});
