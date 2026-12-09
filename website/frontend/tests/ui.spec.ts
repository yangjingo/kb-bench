import { expect, test } from "@playwright/test";

const ROUTES = ["/", "/evalsets", "/leaderboard", "/playground", "/submit", "/faq", "/changelog"];

/** 每个路由：正常渲染 + 无 pageerror / console error（直接覆盖用户上报的 TypeError） */
test.describe("页面渲染与控制台错误监控", () => {
  for (const route of ROUTES) {
    test(`路由 ${route} 渲染无错误`, async ({ page }) => {
      const errors: string[] = [];
      page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
      page.on("console", (m) => {
        if (m.type() === "error") errors.push(`console: ${m.text()}`);
      });
      await page.goto(route);
      await expect(page.locator("#root")).not.toBeEmpty();
      await page.waitForLoadState("networkidle").catch(() => {});
      expect(errors, errors.join("\n")).toEqual([]);
    });
  }
});

test.describe("排行榜筛选交互（cannbench 式按钮组）", () => {
  test("类型 / 指标筛选与矩阵视图", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto("/leaderboard");

    // 行数动态断言（避免写链路测试数据干扰写死值）
    const apiData = await (await page.request.get("/api/v1/leaderboard")).json();
    const total = apiData.entries.length;
    const realCount = apiData.entries.filter((e: { type: string }) => e.type === "real").length;

    const detail = page.getByTestId("lb-detail");
    const rows = detail.locator("tbody tr");
    await expect(rows).toHaveCount(total);

    await page.getByRole("button", { name: "真实提交" }).click();
    await expect(rows).toHaveCount(realCount);
    await expect(page.getByRole("button", { name: "真实提交" })).toHaveClass(/on/);

    await page.getByRole("button", { name: "L1 通过率" }).click();
    await expect(page.getByRole("button", { name: "L1 通过率" })).toHaveClass(/on/);

    // 矩阵视图
    await page.getByRole("button", { name: "矩阵总览" }).click();
    const matrix = page.getByTestId("lb-matrix");
    await expect(matrix.locator("thead th").first()).toContainText("Harness");

    // 待评测名单
    await expect(page.getByText("待评测名单（预留槽位）")).toBeVisible();
    expect(errors).toEqual([]);
  });
});

/* 体验场（playground）的组件化冒烟见 playground-chatcn.spec.ts */

test.describe("其它页面交互", () => {
  test("FAQ 手风琴展开", async ({ page }) => {
    await page.goto("/faq");
    const first = page.locator(".faq-item").first();
    await first.locator(".faq-q").click();
    await expect(first.locator(".faq-a")).toBeVisible();
  });

  test("提交页包含 SKILL/CLI TODO 卡片", async ({ page }) => {
    await page.goto("/submit");
    await expect(page.getByText("TODO · SKILL / CLI 一键提交")).toBeVisible();
  });

  test("首页包含架构图板块", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByText("数据同步与服务架构（规划）")).toBeVisible();
    await expect(page.locator('img[src="/arch-sync.svg"]')).toBeVisible();
  });

  test("导航七入口点击切换", async ({ page }) => {
    await page.goto("/");
    const links = [
      ["评测集与示例", "/evalsets"],
      ["排行榜", "/leaderboard"],
      ["体验场", "/playground"],
      ["提交评测", "/submit"],
      ["常见问题", "/faq"],
      ["更新日志", "/changelog"],
    ] as const;
    for (const [label, path] of links) {
      await page.locator(".nav-links").getByRole("link", { name: label }).click();
      await expect(page).toHaveURL(new RegExp(path.replace("/", "/") + "$"));
      await expect(page.locator(".nav-links")).toBeVisible();
    }
  });
});
