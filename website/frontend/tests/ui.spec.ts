import { expect, test } from "@playwright/test";

const ROUTES = ["/", "/evalsets", "/leaderboard", "/playground", "/submit", "/faq", "/changelog", "/admin"];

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
  test("历史榜只展示公开成绩，空榜没有预置基线", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    const apiData = await (await page.request.get("/api/v1/leaderboard")).json();
    await page.goto("/leaderboard");
    const detail = page.getByTestId("lb-detail");
    await expect(detail.locator("tbody tr")).toHaveCount(apiData.entries.length);
    await expect(page.getByRole("button", { name: "Demo950", exact: true })).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".filter-groups")).not.toContainText("指标");
    await expect(page.locator(".filter-groups")).not.toContainText("官方基线");
    await expect(detail.locator("th[aria-sort]")).toHaveText("总体通过率");

    await page.route("**/api/v1/leaderboard", (route) => route.fulfill({ json: { ...apiData, entries: [] } }));
    await page.reload();
    await expect(page.getByText("该版本暂无公开成绩。")).toBeVisible();
    await expect(page.getByTestId("lb-detail").locator("tbody tr")).toHaveCount(0);

    // 待评测名单
    await expect(page.getByText("待评测名单（预留槽位）")).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("搜索保留原榜名次，筛选可从链接恢复", async ({ page }) => {
    const source = await (await page.request.get("/api/v1/leaderboard")).json();
    const example = { config: "", date: "2026-12-15", verified: true, type: "real" };
    await page.route("**/api/v1/leaderboard", (route) => route.fulfill({ json: {
      ...source,
      entries: [
        { ...example, id: "fixture-alpha", model: "Alpha Search", harness: "Pi", overall: 0.97, by_difficulty: { L3: 0.7 } },
        { ...example, id: "fixture-beta", model: "Beta Search", harness: "DSH", overall: 0.83, by_difficulty: {} },
      ],
    } }));
    await page.goto("/leaderboard?metric=L3");
    const search = page.getByRole("searchbox", { name: "查找组合" });
    await search.fill("beta dsh");
    const rows = page.getByTestId("lb-detail").locator("tbody tr");
    await expect(rows).toHaveCount(1);
    await expect(rows.first().locator("td").first()).toHaveText("2");
    await expect(page).not.toHaveURL(/metric=/);
    await page.reload();
    await expect(search).toHaveValue("beta dsh");
    await expect(rows.first().locator("td").first()).toHaveText("2");
    await expect(rows.first()).toContainText("83.0%");
    await page.getByRole("button", { name: "矩阵总览" }).click();
    await expect(page.getByTestId("lb-matrix").getByText("Beta Search")).toBeVisible();
    await expect(page.getByTestId("lb-matrix").getByText("Alpha Search")).toHaveCount(0);
  });

  test("默认历史榜不请求版本分组", async ({ page }) => {
    const groupRequests: string[] = [];
    page.on("request", (request) => {
      if (new URL(request.url()).pathname.startsWith("/api/v2/leaderboards")) groupRequests.push(request.url());
    });
    await page.goto("/leaderboard");
    await expect(page.getByTestId("lb-detail")).toBeVisible();
    await expect(page.locator("#evaluation-groups")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "查看评测分组" })).toHaveCount(0);
    await expect(page.locator("#evaluation-report")).toHaveCount(0);
    expect(groupRequests).toEqual([]);
  });

  test("按公开目录切换数据集、恢复版本链接并清除跨榜筛选", async ({ page }) => {
    const items = ["demo950@demo950", "fixture@one", "fixture@two", "private@v1"].map((dataset_id) => ({
      dataset_id, status: "frozen", visibility: dataset_id.startsWith("private") ? "hidden" : "public",
    }));
    await page.route(/\/api\/v2\/datasets\?/, (route) => {
      const query = new URL(route.request().url()).searchParams;
      expect(query.get("status")).toBe("frozen");
      expect(query.get("limit")).toBe("100");
      const cursor = query.get("cursor");
      const next = "catalog+/=";
      expect(["", next]).toContain(cursor);
      return route.fulfill({ json: cursor ? { items: items.slice(2), next_cursor: null }
        : { items: items.slice(0, 2), next_cursor: next } });
    });
    await page.route(/\/api\/v2\/leaderboards\?/, (route) => {
      const dataset = new URL(route.request().url()).searchParams.get("dataset");
      return route.fulfill({ json: { items: dataset === "fixture@one" ? [
        { board_id: "board_first", partition: "server_verified", environment_protocol: "Pi" },
        { board_id: "board_second", partition: "server_verified", environment_protocol: "external" },
      ] : [] } });
    });
    await page.route(/\/api\/v2\/leaderboards\/board_\w+\/entries\?/, (route) => {
      const model = route.request().url().includes("board_first") ? "First" : "Second";
      return route.fulfill({ json: { items: [{ submission_id: model, rank: 1, model, harness: "Demo",
        summary: { overall: 75 } }], next_cursor: null } });
    });
    await page.goto("/leaderboard?type=baseline&q=foo&metric=L1");
    const datasets = page.getByRole("group", { name: "数据集" });
    await expect(datasets.getByRole("button")).toHaveCount(3);
    await expect(datasets.getByText("private@v1")).toHaveCount(0);
    await datasets.getByText("fixture@one").click();
    await expect(page).toHaveURL(/\/leaderboard\?dataset=fixture%40one$/);
    await expect(page.getByTestId("lb-detail")).toContainText("First × Demo");
    const declaration = page.getByText(/模型和 Harness 由参评者声明/);
    await expect(declaration).toHaveCount(0);
    await page.getByRole("button", { name: /external/ }).click();
    await expect(declaration).toBeVisible();
    await expect(page.getByTestId("lb-detail")).toContainText("Second × Demo");
    await page.reload();
    await expect(datasets.getByText("fixture@one")).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("lb-detail")).toContainText("Second × Demo");
    await datasets.getByText("fixture@two").click();
    await expect(page).toHaveURL(/\/leaderboard\?dataset=fixture%40two$/);
    await expect(page.getByText("该版本暂无公开成绩。")).toBeVisible();
    await expect(page.getByTestId("lb-detail")).toHaveCount(0);
    await datasets.getByText("Demo950").click();
    await expect(page).toHaveURL(/\/leaderboard$/);
    await expect(page.getByTestId("lb-detail")).toBeVisible();
  });

  test("终端版本展示独立的已审核成绩", async ({ page }) => {
    await page.route(/\/api\/v2\/leaderboards\?/, (route) => {
      const query = new URL(route.request().url()).searchParams;
      expect(query.get("dataset")).toBe("terminal-v2@pilot-1");
      expect(query.get("profile")).toBe("full");
      return route.fulfill({ json: { items: [{ board_id: "board_terminal", partition: "server_verified" }] } });
    });
    await page.route(/\/api\/v2\/leaderboards\/board_terminal\/entries\?/, (route) => {
      const query = new URL(route.request().url()).searchParams;
      expect(query.get("verified_only")).toBe("true");
      const cursor = query.get("cursor");
      expect(["", "entries+/="]).toContain(cursor);
      if (cursor) return route.fulfill({ json: { items: [{ submission_id: "sub_next", rank: 26,
        model: "Next Model", harness: "Next Harness", summary: { overall: 80 } }], next_cursor: null } });
      return route.fulfill({ json: { items: [{ submission_id: "sub_terminal", rank: 1, model: "Fixture Model",
        harness: "Fixture Harness", summary: { overall: 100 } }], next_cursor: "entries+/=" } });
    });
    await page.setViewportSize({ width: 390, height: 820 });
    await page.goto("/leaderboard?dataset=terminal-v2%40pilot-1");
    const board = page.getByRole("table", { name: "已审核成绩" });
    await expect(board).toContainText("Fixture Model × Fixture Harness");
    await expect(board).toContainText("100%");
    const next = page.getByRole("button", { name: "下一页" });
    await next.click();
    await expect(board).toContainText("Next Model × Next Harness");
    await expect(board.getByRole("cell", { name: "26", exact: true })).toBeVisible();
    await expect(next).toBeDisabled();
    await page.getByRole("button", { name: "上一页" }).click();
    await expect(board).toContainText("Fixture Model × Fixture Harness");
    await expect(page.getByRole("link", { name: "查看题型与示例" }))
      .toHaveAttribute("href", "/evalsets?dataset=terminal-v2%40pilot-1");
  });

  test("报告随租户和登出失效，同身份聚焦保留当前会话报告", async ({ page }) => {
    await page.clock.install();
    let tenant = "team-a";
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: tenant ? { username: "reviewer", tenant } : null } }));
    await page.route("**/api/v2/evaluations/*/results?**", (route) => {
      expect(route.request().headers().authorization).toBeUndefined();
      return route.fulfill({ json: {
        status: "completed", scoring_status: "scored", visibility: "public", expected_trials: 2,
        failed_trials: [{ task_id: tenant, repeat_index: 1, reason_code: "WRONG_ANSWER" }],
      } });
    });
    await page.goto("/leaderboard?evaluation=eval-session#evaluation-report");
    const report = page.getByRole("region", { name: "受控评测报告" });
    const submit = report.getByRole("button", { name: "查看报告" });
    await expect(report.getByLabel("报告令牌（可选）")).toBeVisible();
    await expect(report).toBeFocused();
    await submit.click();
    await expect(report.getByText("team-a")).toBeVisible();
    async function focusAs(next: string) {
      tenant = next;
      await page.clock.fastForward(2000);
      const session = page.waitForResponse("**/api/auth/session");
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
      await (await session).finished();
    }
    await focusAs("team-a");
    await expect(report.getByText("team-a")).toBeVisible();
    await focusAs("team-b");
    await expect(report.getByText("team-a")).toHaveCount(0);
    await submit.click();
    await expect(report.getByText("team-b")).toBeVisible();
    await focusAs("");
    await expect(report.getByLabel("报告令牌")).toHaveAttribute("required", "");
    await expect(report.getByText("team-b")).toHaveCount(0);
    await expect(report.getByLabel("Evaluation ID")).toHaveValue("eval-session");
  });

  test("同一评测换令牌会丢弃迟到追踪，轮询遇到 401 清空报告并允许重试", async ({ page, context }) => {
    await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
    await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
    const calls: string[] = [];
    let release!: () => void;
    const late = new Promise<void>((resolve) => { release = resolve; });
    await page.route("**/api/auth/session", (route) => route.fulfill({ json: { user: null } }));
    await page.route("**/api/v2/evaluations/*/results?**", async (route) => {
      const headers = await route.request().allHeaders();
      expect(headers.cookie).toBeUndefined();
      const auth = headers.authorization;
      if (auth === "Bearer fixture-expiring" && calls.includes(auth)) {
        calls.push(auth);
        return route.fulfill({ status: 401, json: { error: { message: "授权已失效" } } });
      }
      calls.push(auth);
      const hidden = auth === "Bearer fixture-hidden";
      const running = auth === "Bearer fixture-expiring" || auth === "Bearer fixture-running";
      return route.fulfill({ json: {
        status: running ? "running" : "completed", scoring_status: running ? "pending" : "scored",
        visibility: hidden ? "hidden" : "public", expected_trials: 1,
        failed_trials: [{ task_id: "t-first", repeat_index: 1, reason_code: "WRONG_ANSWER" }],
      } });
    });
    await page.route("**/api/v2/evaluations/*/trials?**", (route) =>
      route.fulfill({ json: { items: [{ trial_id: "trial-slow" }] } }));
    await page.route("**/api/v2/trials/trial-slow/trace", async (route) => {
      expect(route.request().headers().authorization).toBe("Bearer fixture-first");
      await late;
      await route.fulfill({ json: { task_id: "old-trace", repeat_index: 1, attempts: [] } });
    });
    await page.goto("/leaderboard?evaluation=eval-same#evaluation-report");
    await context.addCookies([{ name: "session-marker", value: "fixture", url: page.url() }]);
    const report = page.getByRole("region", { name: "受控评测报告" });
    async function submit(token: string) {
      await report.getByLabel("报告令牌").fill(token);
      await report.getByRole("button", { name: "查看报告" }).click();
    }
    await submit("fixture-first");
    const trace = page.waitForRequest("**/api/v2/trials/trial-slow/trace");
    await report.getByRole("button", { name: /查看追踪/ }).click();
    await trace;
    await submit("fixture-expiring");
    await expect(report.getByText("评测 执行中")).toBeVisible();
    release();
    await page.clock.fastForward(2100);
    await expect(report.getByRole("alert")).toHaveText("授权已失效");
    await expect(report.getByText("t-first")).toHaveCount(0);
    await submit("fixture-hidden");
    await expect(report.getByText("已评分", { exact: true })).toBeVisible();
    await page.clock.fastForward(5000);
    await expect(report.getByText(/old-trace|t-first/)).toHaveCount(0);
    await expect(report.getByRole("button", { name: /查看追踪/ })).toHaveCount(0);
    // Keep the next lazy route suspended to exercise hiding independently of unmount.
    let resume!: () => void;
    const pending = new Promise<void>(resolve => { resume = resolve; });
    await page.route("**/assets/Info-*.js", async route => { await pending; await route.continue(); });
    await submit("fixture-running");
    await expect(report.getByText("评测 执行中")).toBeVisible();
    await page.getByRole("navigation", { name: "主导航" }).getByText("常见问题").click();
    await expect(page.getByRole("status").filter({ hasText: "加载中" })).toBeVisible();
    await page.clock.fastForward(5000);
    resume();
    await expect(report).toHaveCount(0);
    await page.clock.fastForward(5000);
    expect(calls).toEqual(["Bearer fixture-first", "Bearer fixture-expiring", "Bearer fixture-expiring",
      "Bearer fixture-hidden", "Bearer fixture-running"]);
    expect(await page.evaluate(() => JSON.stringify([location.href, localStorage, sessionStorage]))).not.toContain("fixture-");
  });

  test("报告链接直接打开受控评测报告并授权读取失败 Trial 追踪", async ({ page }) => {
    let reportRequests = 0;
    await page.route("**/api/v2/evaluations/**", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      expect(request.headers()["authorization"]).toBe("Bearer fixture-report-token");
      expect(url.search).not.toContain("fixture-report-token");
      if (url.pathname.endsWith("/trials")) {
        expect(url.searchParams.get("task_id")).toBe("t-2");
        expect(url.searchParams.get("repeat_index")).toBe("1");
        await route.fulfill({ json: { items: [{ trial_id: "trial-failed" }] } });
        return;
      }
      expect(url.pathname).toMatch(/\/results$/);
      expect(url.searchParams.get("failed_only")).toBe("true");
      const hidden = url.pathname.includes("eval-hidden-ui");
      const scoring = !hidden && reportRequests++ === 0;
      await route.fulfill({ json: {
        evaluation_id: hidden ? "eval-hidden-ui" : "eval-report-ui", visibility: hidden ? "hidden" : "public",
        status: "completed", scoring_status: scoring ? "scoring" : "scored", expected_trials: 2,
        ...(scoring ? {} : { summary: { overall: 50, passed: 1, total: 2, coverage: { submitted: 2, expected: 2 } } }),
        ...(scoring || hidden ? {} : { failed_trials: [{ task_id: "t-2", repeat_index: 1, reason_code: "WRONG_ANSWER" }] }),
      } });
    });
    await page.route("**/api/v2/trials/trial-failed/trace", async (route) => {
      expect(route.request().headers()["authorization"]).toBe("Bearer fixture-report-token");
      await route.fulfill({ json: { task_id: "t-2", repeat_index: 1, attempts: [
        { execution_attempt: 1, status: "timeout", reason_code: "TIMEOUT" },
        { execution_attempt: 2, status: "completed", spans: [{ kind: "model_request", duration_ms: 35 }],
          trace: { status: "exported", mlflow_trace_id: "trace-fixture" } },
      ] } });
    });

    await page.goto("/leaderboard?evaluation=eval-report-ui#evaluation-report");
    await expect(page).toHaveURL(/\/leaderboard\?evaluation=eval-report-ui#evaluation-report$/);
    await expect(page.locator("#evaluation-groups")).toHaveCount(0);
    const report = page.getByRole("region", { name: "受控评测报告" });
    const token = report.getByLabel("报告令牌");
    const submit = report.getByRole("button", { name: "查看报告" });
    await expect(report.getByLabel("Evaluation ID")).toHaveValue("eval-report-ui");
    await token.fill("fixture-report-token");
    await submit.click();
    await expect(report.getByText("评分中", { exact: true })).toBeVisible();
    await expect(report.getByText("1 / 2 个 Trial")).toBeVisible();
    await expect(report.getByText(/答案不匹配/)).toBeVisible();
    await expect(report.getByText("引用命中")).toBeVisible();
    await expect(report.getByText("检索命中")).toHaveCount(0);
    await report.getByRole("button", { name: "查看追踪 t-2 第 1 轮" }).click();
    await expect(report.getByText("第 1 次执行")).toBeVisible();
    await expect(report.getByText("模型请求 · 35 ms")).toBeVisible();
    await expect(report.getByText("trace-fixture")).toBeVisible();
    await expect(token).toBeEmpty();

    await report.getByLabel("Evaluation ID").fill("eval-hidden-ui");
    await token.fill("fixture-report-token");
    await submit.click();
    await expect(report.getByText("1 / 2 个 Trial")).toBeVisible();
    await expect(report.getByRole("button", { name: /查看追踪/ })).toHaveCount(0);
    await expect(report.getByText("trace-fixture")).toHaveCount(0);
    await expect(page).not.toHaveURL(/fixture-report-token/);

    await page.goto("/submit?evaluation=eval-report-ui#evaluation-report");
    await expect(page).toHaveURL(/\/leaderboard\?evaluation=eval-report-ui#evaluation-report$/);
    await expect(report.getByLabel("Evaluation ID")).toHaveValue("eval-report-ui");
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

  test("公开评测集目录加载失败可重试", async ({ page }) => {
    let fail = true;
    await page.route(/\/api\/v2\/datasets\?status=frozen&/, async (route) => {
      if (fail) return route.fulfill({ status: 503, json: {} });
      await route.continue();
    });
    await page.goto("/evalsets");
    await expect(page.getByRole("alert")).toContainText("暂时无法加载评测集数据");
    fail = false;
    await page.getByRole("button", { name: "重试" }).click();
    await expect(page.locator(".schema-fields tbody tr").first()).toBeVisible();
  });

  test("切换评测集版本更新分布与示例", async ({ page }) => {
    const items = ["demo950@demo950", "aime25@2025", "knowledge-fixture@v2"].map((dataset_id) => ({
      dataset_id, task_count: 1, visibility: "public", status: "frozen",
      ...(dataset_id === "knowledge-fixture@v2" && { attribution: {
        credit: "Public benchmark authors", source_url: "https://fixture.example", license: "CC BY 4.0",
        license_url: "https://creativecommons.org/licenses/by/4.0/", changes: "Sample dataset",
      } }),
    }));
    await page.route(/\/api\/v2\/datasets\?status=frozen&/, (route) => route.fulfill({ json: { items } }));
    await page.route(/\/api\/v2\/datasets\/[^/]+\/overview$/, (route) => {
      const id = decodeURIComponent(new URL(route.request().url()).pathname.split("/")[4]);
      const [track, version] = id.split("@");
      const difficulty = track === "demo950" ? "L1" : "L5";
      return route.fulfill({ json: {
        dataset: { dataset_id: id, track, version, task_count: 1, status: "frozen" },
        distribution: [{ difficulty, question_type: "fact", count: 1 }],
        examples: [{ id: "sample", question: `${track} 的示例题`, difficulty, question_type: "fact", format: "short_answer" }],
      } });
    });
    await page.setViewportSize({ width: 360, height: 700 });
    await page.goto("/evalsets");
    const toolbar = page.locator(".lb-toolbar");
    const versions = toolbar.getByRole("navigation", { name: "公开评测集版本" });
    const sources = toolbar.getByRole("group", { name: "评测集来源" });
    const demo = versions.getByRole("link", { name: "demo950", exact: true });
    const knowledge = versions.getByRole("link", { name: /knowledge-fixture.*v2/ });
    await expect(demo).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("table", { name: "难度 × 题型" })).toContainText("L1");
    await sources.getByRole("button", { name: "公开基准" }).click();
    await expect(sources.getByRole("button", { name: "公开基准" })).toHaveAttribute("aria-pressed", "true");
    await expect(demo).toHaveCount(0);
    const aime = versions.getByRole("link", { name: /aime25/ });
    await expect(aime).toHaveAttribute("aria-current", "page");
    await toolbar.getByRole("searchbox", { name: "查找评测集" }).fill("v2");
    await expect(versions.getByRole("link")).toHaveCount(1);
    await expect(knowledge).toBeVisible();
    await toolbar.getByRole("button", { name: "清除搜索" }).click();
    await expect(aime).toBeVisible();
    await knowledge.focus();
    await page.keyboard.press("Enter");
    await expect(knowledge).toHaveAttribute("aria-current", "page");
    await expect(page).toHaveURL(/dataset=knowledge-fixture%40v2$/);
    await expect(page.getByRole("table", { name: "难度 × 题型" })).toContainText("L5");
    await expect(page.locator(".dataset-example")).toContainText("knowledge-fixture 的示例题");
    await expect(page.locator(".dataset-detail > header, .dataset-detail a[download]")).toHaveCount(0);
    await page.reload();
    await expect(knowledge).toHaveAttribute("aria-current", "page");
    await expect(page.locator(".dataset-example")).toContainText("knowledge-fixture 的示例题");
    await expect(sources.getByRole("button", { name: "公开基准" })).toHaveAttribute("aria-pressed", "true");
    await sources.getByRole("button", { name: "自建" }).click();
    await expect(demo).toHaveAttribute("aria-current", "page");
    await expect(knowledge).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  });

  test("手机导航可打开和键盘关闭，榜单首屏无需横向滚动", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 850 });
    await page.goto("/");
    const menu = page.getByRole("button", { name: "菜单", exact: true });
    await expect(menu).toBeVisible();
    await expect(page.locator(".nav-links")).toBeHidden();
    await menu.click();
    await page.keyboard.press("Escape");
    await expect(menu).toBeFocused();
    await menu.click();
    await page.locator(".nav-links").getByRole("link", { name: "排行榜" }).click();
    await expect(page).toHaveURL(/\/leaderboard$/);
    await expect(page.locator(".nav-links")).toBeHidden();
    const table = page.getByTestId("lb-detail");
    await expect(table).toBeVisible();
    expect(await table.evaluate((element) => element.scrollWidth)).toBeLessThanOrEqual(375);
    await page.goto("/submit");
    await expect(page.getByRole("button", { name: "复制给 Agent" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  });

  test("提交页提供完整 CLI 流程和可复制的命令", async ({ page, context, request }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.goto("/submit?ref=private-test-value#submission-agent");
    const main = page.getByRole("main");
    await expect(main.getByRole("heading", { name: "提交评测", level: 1 })).toBeVisible();
    await expect(main.getByRole("link", { name: "浏览评测集" })).toHaveAttribute("href", "/evalsets");
    await expect(main.locator("#submission-setup, a[href='#submission-setup']")).toHaveCount(0);
    const instructions = main.locator("#submission-agent");
    await expect(instructions.getByText(/向管理员确认评测网址.*KB_SITE_API.*KB_API_TOKEN/))
      .toBeVisible();
    await main.getByRole("button", { name: "复制给 Agent" }).click();
    const promptFromHeader = await page.evaluate(() => navigator.clipboard.readText());
    await instructions.getByRole("button", { name: "复制指令" }).click();
    await expect(instructions.getByRole("button", { name: "已复制" })).toBeVisible();
    const origin = new URL(page.url()).origin;
    const agentPrompt = await page.evaluate(() => navigator.clipboard.readText());
    expect(agentPrompt).toBe(promptFromHeader);
    expect(agentPrompt).toContain(`KB_SITE_API=${origin}`);
    expect(agentPrompt).toContain("KB_API_TOKEN");
    expect(agentPrompt).not.toMatch(/private-test-value|#submission-agent|KB_API_TOKEN=|AGENTS\.md|\[填入/);
    expect(agentPrompt).toContain("不要在聊天中索取或显示令牌");
    expect(agentPrompt).toContain(`${origin}/KB-BENCH-SUBMIT.md`);
    expect(agentPrompt.indexOf("KB_API_TOKEN")).toBeLessThan(agentPrompt.indexOf("/KB-BENCH-SUBMIT.md"));
    expect(agentPrompt).toMatch(/先查当前会话.*Harness 名称和版本、模型 ID 和供应商.*列给我确认/);
    expect(agentPrompt).toContain("等我确认后再创建计划");
    const guide = instructions.getByRole("link", { name: "下载 KB-BENCH-SUBMIT.md" });
    await expect(guide).toHaveAttribute("href", "/KB-BENCH-SUBMIT.md");
    const guideResponse = await request.get((await guide.getAttribute("href"))!);
    expect(guideResponse.ok()).toBeTruthy();
    const guideText = await guideResponse.text();
    const portableCli = 'uvx --from "WHEEL_URL" python -m bench_cli.cli';
    for (const command of ["--version", "download", "eval", "submission"]) {
      expect(guideText).toContain(`${portableCli} ${command}`);
    }
    expect((await request.get("/AGENTS.md")).status()).toBe(404);
    expect(guideText).toContain("用户确认的评测服务根网址");
    expect(guideText).toContain("公开数据集无需单独申请授权");
    expect(guideText).toMatch(/先识别当前 Harness 和模型[\s\S]*等用户明确确认后再创建计划[\s\S]*--plan-file/);
    for (const cli of ["claude", "codex", "opencode", "dsh", "pi"]) {
      expect(guideText).toContain(`${cli} --version`);
    }
    for (const text of [guideText, await main.textContent()]) {
      expect(text).toContain("adapter: external");
      expect(text).toContain("--plan-file plan.json");
      expect(text).toContain("eval --bundle ./bundle --execute");
      expect(text).toContain("bundle output/reconciliation.json --plan plan.json");
      expect(text).not.toMatch(/--remote|init-agent|--baseline|--execute --out-dir|本机 Pi 自动|托管运行/);
    }
    expect(guideText).not.toContain("SERVICE_URL");
    expect(guideText).not.toContain("uv tool install");
    expect(guideText).toContain("bundle --trace-template trace.jsonl");
    for (const name of ["交给 Agent 执行", "下载冻结数据并创建计划", "组织逐题结果并提交", "查看进度并确认成功", "排查失败"]) {
      await expect(main.getByRole("heading", { name })).toBeVisible();
    }
    const wheelLink = instructions.getByRole("link", { name: "下载 CLI wheel" });
    if (await wheelLink.count()) {
      const source = await wheelLink.getAttribute("href");
      expect(source).toMatch(/^\/downloads\/kb_bench-[\w.]+-py3-none-any\.whl$/);
      expect(agentPrompt).toContain(`${origin}${source}`);
      const wheel = await request.get(source!);
      expect(wheel.ok()).toBeTruthy();
      expect((await wheel.body()).subarray(0, 4)).toEqual(Buffer.from([0x50, 0x4b, 0x03, 0x04]));
    } else {
      expect(agentPrompt).toContain("当前站点未提供 CLI wheel");
    }
    const missingWheel = await request.get("/downloads/kb_bench-0.0.0-py3-none-any.whl");
    expect(missingWheel.status()).toBe(404);
    const submission = main.locator("#submission-bundle .codeblock").filter({ hasText: "校验和提交" });
    await main.getByText("提交 Terminal-v2 产物", { exact: true }).click();
    await expect(main.locator(".codeblock").filter({ hasText: "打包产物" }).locator("pre"))
      .toContainText(`${portableCli} bundle output/reconciliation.json --plan plan.json --out-dir ./bundle`);
    await main.getByText("附上执行轨迹", { exact: true }).click();
    await expect(main.locator(".codeblock").filter({ hasText: "生成 Trace 模板" }).locator("pre"))
      .toContainText(`${portableCli} bundle --trace-template trace.jsonl`);
    await submission.getByRole("button", { name: "复制" }).click();
    await expect(submission.getByRole("button", { name: "已复制" })).toBeVisible();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toContain(`${portableCli} eval --bundle ./bundle --execute`);
    await expect(main.locator(".codeblock").filter({ hasText: "查询提交" }).locator("pre")).toContainText("submission SUBMISSION_ID --wait");
    const contents = main.getByRole("navigation", { name: "评测提交流程" });
    await contents.getByRole("link", { name: "查看评分进度" }).click();
    await expect(page).toHaveURL(/\/submit\?ref=private-test-value#submission-progress$/);
    await expect(main.getByRole("heading", { name: "查看进度并确认成功" })).toBeInViewport();
    await page.reload();
    await expect(main.getByRole("heading", { name: "查看进度并确认成功" })).toBeInViewport();
    await expect(page.getByRole("link", { name: "MLflow" })).toHaveCount(0);
    await expect(page.locator("#evaluation-compare")).toHaveCount(0);
    await expect(page.locator("#evaluation-report")).toHaveCount(0);
  });

  test("管理员登录后才能使用 MLflow、审核和评测令牌", async ({ page }) => {
    const user = { username: "panel-admin", tenant: "team" };
    const submission = { submission_id: "sub_browser_review", dataset: "demo950@demo950", model: "审核模型",
      harness: "Pi", visibility: "public", assessment_set_id: "asmt_fixture", review_revision: 2,
      review_status: "pending", reviewed_set_id: null,
      evaluation_id: "eval-admin-ui", status: "scored",
      summary: { overall: 100, coverage: { submitted: 2, expected: 2 }, complete: true } };
    let signedIn = false, reviewed = false, revoked = false;
    const token = { id: "tok_fixture", name: "CI runner", actor: "runner", scopes: ["eval:run", "eval:read", "submission:write"],
      created_at: new Date().toISOString(), expires_at: "2099-01-01T00:00:00Z", revoked_at: null, issued_by: user.username,
      submission_limit: 10, submissions_used: 0, submissions_remaining: 10 };
    await page.route("**/api/auth/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      const method = route.request().method();
      if (pathname.endsWith("/session")) return route.fulfill({ json: { user: signedIn ? user : null } });
      if (pathname.endsWith("/login")) {
        signedIn = true;
        return route.fulfill({ json: { user } });
      }
      expect(signedIn).toBe(true);
      if (pathname.endsWith("/logout")) {
        signedIn = false;
        return route.fulfill({ json: { ok: true } });
      }
      if (method === "POST") {
        expect(route.request().postDataJSON()).toMatchObject({ name: "CI runner", actor: "runner" });
        return route.fulfill({ status: 201, json: { ...token, token: "fixture-plaintext-once" } });
      }
      if (method === "DELETE") {
        revoked = true;
        return route.fulfill({ json: { ...token, revoked_at: new Date().toISOString() } });
      }
      await route.fulfill({ json: { items: [] } });
    });
    await page.route("**/api/v2/submissions**", async (route) => {
      expect(signedIn).toBe(true);
      if (route.request().method() === "POST") {
        expect(route.request().postDataJSON()).toEqual({
          decision: "verify", reason: "核对证据", review_revision: 2, assessment_set_id: "asmt_fixture",
        });
        reviewed = true;
        return route.fulfill({ json: { review_status: "verified" } });
      }
      await route.fulfill({ json: { items: reviewed ? [] : [submission], next_cursor: null } });
    });
    await page.route("**/api/v2/evaluations/eval-admin-ui/results?**", async (route) => {
      expect(signedIn).toBe(true);
      expect(route.request().headers()["authorization"]).toBeUndefined();
      await route.fulfill({ json: {
        evaluation_id: submission.evaluation_id, visibility: "public", status: "completed", scoring_status: "scored",
        summary: { ...submission.summary, passed: 2, total: 2 },
      } });
    });
    await page.goto("/admin");
    const navigation = page.getByRole("navigation", { name: "主导航" });
    await expect(navigation.getByRole("link", { name: "登录", exact: true })).toHaveAttribute("href", "/admin");
    await expect(page.getByRole("link", { name: "MLflow" })).toHaveCount(0);
    await page.getByLabel("用户名").fill(user.username);
    await page.getByLabel("密码").fill("fixture-password");
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await expect(navigation.getByRole("link", { name: "MLflow" })).toHaveCount(0);
    await expect(page.getByRole("navigation", { name: "管理功能" }).getByRole("link", { name: "MLflow" }))
      .toHaveAttribute("href", "/api/auth/mlflow");
    await page.getByRole("link", { name: "评测报告", exact: true }).click();
    await expect(page).toHaveURL(/\/leaderboard\?evaluation=eval-admin-ui#evaluation-report$/);
    await expect(page.getByRole("link", { name: "MLflow" })).toHaveCount(0);
    const report = page.getByRole("region", { name: "受控评测报告" });
    await expect(report.getByLabel("报告令牌（可选）")).toBeVisible();
    await report.getByRole("button", { name: "查看报告" }).click();
    await expect(report.getByText("2 / 2 个 Trial")).toBeVisible();
    await page.goBack();
    await page.getByText("填写审核结论", { exact: true }).click();
    await page.getByLabel("审核理由").fill("核对证据");
    await page.getByRole("button", { name: "通过审核" }).click();
    await expect(page.getByText("已通过审核", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "评测令牌", exact: true }).click();
    await expect(page.getByLabel("创建评测计划")).toBeChecked();
    await expect(page.locator('input[value="certified:run"]')).toHaveCount(0);
    await page.getByLabel("令牌用途").fill("CI runner");
    await page.getByLabel("评测身份").fill("runner");
    await page.getByRole("button", { name: "签发令牌", exact: true }).click();
    await expect(page.getByLabel("新令牌")).toHaveValue("fixture-plaintext-once");
    await expect(page.getByText("已提交 0 / 10 次 · 剩余 10 次")).toBeVisible();
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("button", { name: "撤销令牌" }).click();
    await expect(page.getByRole("listitem").filter({ hasText: "CI runner" }).getByText("已撤销", { exact: true })).toBeVisible();
    await page.getByLabel("令牌状态").selectOption("active");
    await expect(page.getByText("没有符合筛选条件的令牌。")).toBeVisible();
    await expect(page.getByLabel("新令牌")).toHaveCount(0);
    expect(revoked).toBe(true);
    await page.getByRole("button", { name: "退出登录" }).click();
    await expect(page.getByRole("heading", { name: "管理员登录" })).toBeVisible();
    await expect(page.getByRole("link", { name: "MLflow" })).toHaveCount(0);
  });

  test("审核修订冲突后刷新列表并按最新评分版本重试", async ({ page }) => {
    const user = { username: "fixture-admin", tenant: "team" };
    let revision = 0;
    let attempts = 0;
    const pending = () => ({
      submission_id: "sub_conflict", dataset: "fixture@one", model: "冲突模型", harness: "Pi",
      visibility: "public", status: "scored", review_status: "pending", review_revision: revision,
      assessment_set_id: `asmt_rev${revision}`, reviewed_set_id: null,
      summary: { overall: 100, coverage: { submitted: 1, expected: 1 }, complete: true },
    });
    await page.route("**/api/auth/session", (route) => route.fulfill({ json: { user } }));
    await page.route("**/api/v2/submissions?**", (route) =>
      route.fulfill({ json: { items: [pending()], next_cursor: null } }));
    await page.route("**/api/v2/submissions/sub_conflict/review", async (route) => {
      const body = route.request().postDataJSON();
      attempts++;
      if (attempts === 1) {
        expect(body).toMatchObject({ assessment_set_id: "asmt_rev0", review_revision: 0 });
        revision = 1; // 另一名管理员已绑定新评分版本
        return route.fulfill({ status: 409, json: { error: {
          code: "REVIEW_REVISION_CONFLICT", message: "审核修订已更新",
        } } });
      }
      expect(body).toEqual({ decision: "verify", reason: "核对最新版本",
        assessment_set_id: "asmt_rev1", review_revision: 1 });
      return route.fulfill({ json: { review_status: "verified" } });
    });
    await page.goto("/admin");
    await page.getByText("填写审核结论", { exact: true }).click();
    await page.getByLabel("审核理由").fill("核对最新版本");
    const refreshed = page.waitForResponse((response) =>
      response.url().includes("/api/v2/submissions?") && response.request().method() === "GET");
    await page.getByRole("button", { name: "通过审核" }).click();
    await expect(page.getByRole("alert")).toContainText("审核修订已更新");
    await refreshed;
    await expect(page.getByText("填写审核结论", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "通过审核" }).click();
    await expect(page.getByText("已通过审核", { exact: true })).toBeVisible();
    expect(attempts).toBe(2);
  });

  test("审核冲突后刷新失败须等手动刷新成功，不能用旧版本审核或重评", async ({ page }) => {
    const item = {
      submission_id: "sub_review", dataset: "demo950@demo950", model: "待审模型", harness: "Pi",
      visibility: "public", status: "scored", review_status: "pending", reviewed_set_id: null,
    };
    const writes: { assessment_set_id: string; review_revision: number }[] = [];
    let fail = false;
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "admin", tenant: "team" } } }));
    await page.route("**/api/v2/submissions?**", (route) => {
      if (fail) return route.fulfill({ status: 503 });
      const version = writes.length;
      return route.fulfill({ json: { items: [
        { ...item, review_revision: version, assessment_set_id: `set_${version}` },
        { ...item, submission_id: "sub_retry", status: "manual_review", assessment_set_id: null },
      ], next_cursor: null } });
    });
    await page.route("**/api/v2/submissions/*/*", (route) => {
      writes.push(route.request().postDataJSON());
      fail = writes.length === 1;
      return route.fulfill(fail ? { status: 409 } : { json: {} });
    });
    await page.goto("/admin");
    await page.getByText("填写审核结论").click();
    await page.getByLabel("审核理由").fill("复核评分");
    const verify = page.getByRole("button", { name: "通过审核" });
    await verify.click();
    await expect(page.getByText("提交加载失败", { exact: false })).toBeVisible();
    for (const name of ["通过审核", "驳回", "整份重新评分"]) {
      const action = page.getByRole("button", { name });
      await expect(action).toBeDisabled();
      await action.click({ force: true });
    }
    await page.getByLabel("审核理由").press("Control+Enter");
    await page.locator(".admin-review form").evaluate((form: HTMLFormElement) => form.requestSubmit());
    fail = false;
    await page.getByRole("button", { name: "刷新", exact: true }).click();
    await expect(verify).toBeEnabled();
    await expect(page.getByLabel("审核理由")).toHaveValue("复核评分");
    expect(writes).toHaveLength(1);
    await verify.click();
    await expect(page.getByText("已通过审核", { exact: true })).toBeVisible();
    expect(writes).toHaveLength(2);
    expect(writes[1]).toMatchObject({ assessment_set_id: "set_1", review_revision: 1 });
  });

  test("待审搜索清除后忽略迟到结果，换账号和 401 都会清除旧行", async ({ page }) => {
    let release!: () => void;
    const blocked = new Promise<void>((resolve) => { release = resolve; });
    await page.clock.install();
    let username = "current";
    let expired = false;
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username, tenant: "team" } } }));
    await page.route("**/api/v2/submissions?**", async (route) => {
      if (expired) return route.fulfill({ status: 401 });
      const id = new URL(route.request().url()).searchParams.get("submission_id");
      if (id) await blocked;
      return route.fulfill({ json: { items: [{
        submission_id: id || `sub_${username}`, dataset: "demo950@demo950", model: "审核模型", harness: "Pi",
        review_status: "pending", review_revision: 1, assessment_set_id: "set_1",
      }], next_cursor: null } });
    });
    await page.goto("/admin");
    const row = page.getByText("sub_current", { exact: true });
    await expect(row).toBeVisible();
    const search = page.getByRole("searchbox", { name: "Submission ID" });
    const slow = page.waitForRequest(/submission_id=sub_slow/);
    await search.fill("sub_slow");
    await search.press("Enter");
    await slow;
    await expect(row).toHaveCount(0);
    await page.getByRole("button", { name: "清除搜索" }).click();
    await expect(row).toBeVisible();
    const late = page.waitForResponse(/submission_id=sub_slow/);
    release();
    await (await late).finished();
    await expect(row).toBeVisible();
    await expect(page.getByText("sub_slow", { exact: true })).toHaveCount(0);
    username = "other";
    await page.clock.fastForward(2000);
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    const other = page.getByText("sub_other", { exact: true });
    await expect(other).toBeVisible();
    await expect(row).toHaveCount(0);
    expired = true;
    await page.getByRole("button", { name: "刷新", exact: true }).click();
    await expect(page.getByRole("heading", { name: "管理员登录" })).toBeVisible();
    await expect(other).toHaveCount(0);
  });

  test("在线判分失败时提示错误并提供原始资产包", async ({ page }) => {
    const submission = {
      submission_id: "sub_judge_failed", dataset: "demo950@demo950", model: "待人工核对",
      harness: "Pi", visibility: "public", status: "manual_review", review_status: "pending", review_revision: 0,
      assessment_set_id: null, artifact_available: true, judge_error: "request_failed", task_id: "t-1", repeat_index: 2,
    };
    const withoutArchive = { ...submission, submission_id: "sub_no_archive", artifact_available: false,
      status: "failed", judge_error: undefined, task_id: undefined };
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "fixture-admin", tenant: "team" } } }));
    await page.route("**/api/v2/submissions?**", (route) =>
      route.fulfill({ json: { items: [submission, withoutArchive], next_cursor: null } }));
    await page.goto("/admin");
    const failed = page.getByRole("listitem").filter({ hasText: submission.submission_id });
    const error = failed.getByRole("alert");
    await expect(error).toContainText("在线判分失败，需人工核对");
    await expect(error).toContainText("request_failed");
    await expect(error).toContainText("题目 t-1");
    await expect(failed.getByRole("link", { name: "下载原始资产包" }))
      .toHaveAttribute("href", `/api/v2/submissions/${submission.submission_id}/artifact`);
    await expect(failed.getByRole("button", { name: "整份重新评分" })).toBeVisible();
    const missing = page.getByRole("listitem").filter({ hasText: withoutArchive.submission_id });
    await expect(missing.getByRole("alert")).toContainText("在线判分失败");
    await expect(missing.getByRole("link", { name: "下载原始资产包" })).toHaveCount(0);
  });

  test("管理员用完整 Submission ID 查找已审核提交并恢复待审核列表", async ({ page }) => {
    const pending = {
      submission_id: "sub_current_pending", dataset: "demo950@demo950", model: "待审模型",
      harness: "Pi", visibility: "public", assessment_set_id: "asmt_fixture", review_revision: 0,
      review_status: "pending", reviewed_set_id: null, status: "scored",
    };
    const verified = {
      ...pending, submission_id: "sub_reviewed_on_another_page", model: "已审模型",
      review_status: "verified", reviewed_set_id: pending.assessment_set_id, review_revision: 1,
    };
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "fixture-admin", tenant: "team" } } }));
    await page.route("**/api/v2/submissions?**", (route) => {
      const query = new URL(route.request().url()).searchParams;
      const id = query.get("submission_id");
      expect(query.get("status")).toBe(id ? "all" : "pending");
      expect(query.get("limit")).toBe("25");
      const cursor = query.get("cursor");
      expect(id ? [""] : ["", "more"]).toContain(cursor);
      if (cursor) return route.fulfill({ json: { items: [{ ...pending, submission_id: "sub_next_pending" }], next_cursor: null } });
      const items = !id ? [pending] : id === verified.submission_id ? [verified] : [];
      return route.fulfill({ json: { items, next_cursor: id ? null : "more" } });
    });
    await page.goto("/admin");
    await expect(page.getByText(pending.submission_id)).toBeVisible();
    const next = page.getByRole("button", { name: "下一页" });
    await next.click();
    await expect(page.getByText("sub_next_pending")).toBeVisible();
    await expect(next).toBeDisabled();
    await page.getByRole("button", { name: "回到第一页" }).click();
    await expect(page.getByText(pending.submission_id)).toBeVisible();
    await next.click();
    await expect(page.getByText("sub_next_pending")).toBeVisible();
    const search = page.getByRole("searchbox", { name: "Submission ID" });
    await search.fill(`  ${verified.submission_id}  `);
    await search.press("Enter");
    await expect(page.getByText(verified.submission_id)).toBeVisible();
    await expect(page.getByText("已通过审核", { exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: "MLflow 评分", exact: true }))
      .toHaveAttribute("href", `/api/auth/mlflow?submission_id=${verified.submission_id}`);
    await expect(page.getByText("填写审核结论")).toHaveCount(0);
    await expect(page.getByText(pending.submission_id)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "下一页" })).toHaveCount(0);
    await search.fill(verified.submission_id.slice(0, -1));
    await page.getByRole("button", { name: "查找", exact: true }).click();
    await expect(page.getByText("未找到匹配的提交")).toBeVisible();
    await page.getByRole("button", { name: "清除搜索" }).click();
    await expect(search).toBeEmpty();
    await expect(page.getByText(pending.submission_id)).toBeVisible();
  });

  test("管理员可修改密码并使用新密码重新登录", async ({ page }) => {
    const user = { username: "panel-admin", tenant: "team" };
    const current = "fixture-current-password";
    const next = "new-pass";
    let signedIn = true;
    let changes = 0;
    await page.route("**/api/auth/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname.endsWith("/session")) return route.fulfill({ json: { user: signedIn ? user : null } });
      if (pathname.endsWith("/password")) {
        expect(route.request().postDataJSON()).toEqual({ current_password: current, new_password: next });
        changes++;
        signedIn = false;
        return route.fulfill({ json: { ok: true } });
      }
      expect(route.request().postDataJSON()).toEqual({ username: user.username, password: next });
      signedIn = true;
      await route.fulfill({ json: { user } });
    });
    await page.route("**/api/v2/submissions?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }));
    await page.goto("/admin");
    await page.getByRole("button", { name: "修改密码" }).click();
    await page.getByLabel("当前密码").fill(current);
    await page.getByLabel("新密码", { exact: true }).fill(next);
    const confirmation = page.getByLabel("确认新密码");
    await confirmation.fill("different");
    const save = page.getByRole("button", { name: "保存新密码" });
    await save.click();
    await expect(page.getByRole("alert")).toHaveText("两次输入的新密码不一致");
    expect(changes).toBe(0);
    await confirmation.fill(next);
    await save.click();
    await expect(page.getByRole("status")).toHaveText("密码已更新，请用新密码登录。");
    await expect(page.getByRole("link", { name: "MLflow" })).toHaveCount(0);
    await page.getByLabel("用户名").fill(user.username);
    await page.getByLabel("密码", { exact: true }).fill(next);
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await expect(page.getByRole("heading", { name: "管理后台" })).toBeVisible();
    expect(changes).toBe(1);
  });

  test("管理后台和排行榜在桌面与手机上使用同样的内容宽度", async ({ page }) => {
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "fixture-admin", tenant: "team" } } }));
    await page.route("**/api/v2/submissions?**", (route) =>
      route.fulfill({ json: { items: [], next_cursor: null } }));
    const edges = (selector: string) => page.locator(selector).evaluate((element) => {
      const bounds = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      return {
        left: bounds.left + parseFloat(style.paddingLeft),
        right: bounds.right - parseFloat(style.paddingRight),
      };
    });
    for (const width of [1440, 768, 375]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/leaderboard");
      const publicEdges = await edges(".leaderboard-hero > .wrap");
      await page.goto("/admin");
      await expect(page.getByRole("heading", { name: "管理后台" })).toBeVisible();
      expect(await edges("main.admin > .wrap")).toEqual(publicEdges);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
  });

  test("管理员在手机上能导入、发布并创建评测集新版本", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 820 });
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "fixture-admin", tenant: "team" } } }));
    await page.route("**/api/v2/submissions?**", (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
    const dataset = { dataset_id: "knowledge-fixture@v1", track: "knowledge-fixture", version: "v1",
      visibility: "public", status: "draft", task_count: 0 };
    const task = { id: "one", question: "Example question", golden: { answer: "example" } };
    let created = false;
    await page.route("**/api/v2/datasets**", async (route) => {
      const url = new URL(route.request().url());
      if (route.request().method() === "GET") {
        expect(url.searchParams.get("owned")).toBe("true");
        return route.fulfill({ json: { items: created ? [dataset] : [], next_cursor: null } });
      }
      const body = route.request().postDataJSON();
      if (url.pathname.endsWith("/tasks/bulk")) {
        expect(body).toEqual({ tasks: [task] });
        dataset.task_count = 1;
        return route.fulfill({ json: { imported: 1, task_count: 1 } });
      }
      if (url.pathname.endsWith("/publish")) {
        dataset.status = "frozen";
        return route.fulfill({ json: dataset });
      }
      expect(body).toEqual({ track: dataset.track, version: dataset.version, source_revision: "fixture", visibility: "public" });
      created = true;
      return route.fulfill({ status: 201, json: dataset });
    });
    await page.goto("/admin");
    await page.getByRole("button", { name: "评测集", exact: true }).click();
    await expect(page.getByRole("button", { name: "同步目录" })).toHaveCount(0);
    await expect(page.getByText("当前租户没有自建评测集")).toBeVisible();
    await page.getByRole("button", { name: "新建评测集" }).click();
    await expect(page.locator('input[name="knowledge"]')).toHaveCount(0);
    await page.getByLabel("评测集标识").fill(dataset.track);
    await page.getByLabel("版本", { exact: true }).fill(dataset.version);
    await page.getByLabel("来源修订").fill("fixture");
    await page.getByLabel("发布范围").selectOption("public");
    await page.getByRole("button", { name: "创建草稿" }).click();
    await page.getByLabel("题目文件").setInputFiles({
      name: "invalid.jsonl", mimeType: "application/x-ndjson", buffer: Buffer.from("bad-JSON"),
    });
    await page.getByRole("button", { name: "导入 JSONL" }).click();
    await expect(page.getByRole("alert")).toHaveText("第 1 行不是有效的 JSON。");
    await page.getByLabel("题目文件").setInputFiles({
      name: "evalset.jsonl", mimeType: "application/x-ndjson", buffer: Buffer.from(JSON.stringify(task)),
    });
    await page.getByRole("button", { name: "导入 JSONL" }).click();
    await expect(page.getByText("已导入 1 道题。草稿当前有 1 道题。")).toBeVisible();
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("button", { name: "冻结并发布" }).click();
    await expect(page.getByRole("link", { name: "下载数据" })).toHaveAttribute("href",
      "/api/v2/datasets/knowledge-fixture%40v1/files/evalset.jsonl");
    await page.getByRole("button", { name: "新建版本" }).click();
    await expect(page.getByLabel("评测集标识")).toHaveValue(dataset.track);
    await expect(page.getByLabel("版本", { exact: true })).toHaveValue("");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  });

  test("本地管理员可以退役内置 Demo950", async ({ page }) => {
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "fixture-admin", tenant: "local" } } }));
    await page.route(/\/api\/v2\/submissions\?/, (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
    const demo = { dataset_id: "demo950@demo950", track: "demo950", version: "demo950", builtin: true,
      visibility: "public", status: "frozen", task_count: 30 };
    await page.route(/\/api\/v2\/datasets\?owned=true&/, (route) =>
      route.fulfill({ json: { items: [demo], next_cursor: null } }));
    await page.route("**/api/v2/datasets/demo950%40demo950/retire", (route) => {
      expect(route.request().method()).toBe("POST");
      demo.status = "retired";
      return route.fulfill({ json: demo });
    });
    await page.goto("/admin");
    await page.getByRole("button", { name: "评测集", exact: true }).click();
    const row = page.getByRole("listitem").filter({ hasText: demo.dataset_id });
    const retire = row.getByRole("button", { name: "退役", exact: true });
    await expect(retire).toBeVisible();
    page.once("dialog", (dialog) => dialog.dismiss());
    await retire.click();
    await expect(retire).toBeVisible();
    page.once("dialog", (dialog) => dialog.accept());
    await retire.click();
    await expect(row.getByText("已退役", { exact: true })).toBeVisible();
    await expect(retire).toHaveCount(0);
    await expect(row.getByRole("link", { name: "下载数据" })).toBeVisible();
  });

  test("本地管理员同步目录后看到新版本和失败题包", async ({ page }) => {
    await page.route("**/api/auth/session", (route) =>
      route.fulfill({ json: { user: { username: "fixture-admin", tenant: "local" } } }));
    await page.route(/\/api\/v2\/submissions\?/, (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
    const dataset = { dataset_id: "directory-fixture@v1", track: "directory-fixture", version: "v1",
      visibility: "public", status: "frozen", task_count: 1 };
    let imported = false;
    await page.route(/\/api\/v2\/datasets\?owned=true&/, (route) =>
      route.fulfill({ json: { items: imported ? [dataset] : [], next_cursor: null } }));
    await page.route("**/api/auth/datasets/sync", (route) => {
      expect(route.request().method()).toBe("POST");
      imported = true;
      return route.fulfill({ json: { items: [
        { directory: "fixture", dataset_id: dataset.dataset_id, status: "imported" },
        { directory: "invalid", status: "error", message: "文件摘要与清单不符" },
      ] } });
    });
    await page.setViewportSize({ width: 375, height: 820 });
    await page.goto("/admin");
    await page.getByRole("button", { name: "评测集", exact: true }).click();
    await expect(page.getByText("当前租户没有自建评测集")).toBeVisible();
    await page.getByRole("button", { name: "同步目录" }).click();
    await expect(page.getByText("发布 1 个版本", { exact: false })).toBeVisible();
    await expect(page.getByRole("alert")).toContainText("文件摘要与清单不符");
    await expect(page.getByText(dataset.dataset_id, { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  });

  test("评测项 Schema 对齐双栏并复制单行 JSONL", async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/evalsets?dataset=demo950%40demo950");
    const level = page.getByRole("group", { name: "示例题难度" }).getByRole("button", { name: "L3" });
    await level.focus();
    await page.keyboard.press("Enter");
    await expect(level).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".dataset-example")).toHaveCount(1);
    const schema = page.locator("#evalset-schema");
    const fields = schema.locator(".schema-fields");
    const sample = schema.locator(".codeblock");
    await expect(fields.locator("tbody tr").first()).toBeVisible();
    const [left, right] = await Promise.all([fields.boundingBox(), sample.boundingBox()]);
    expect(left!.y).toBe(right!.y);
    expect(left!.height).toBe(right!.height);

    await page.setViewportSize({ width: 375, height: 900 });
    await expect.poll(async () => {
      const [tableBox, codeBox] = await Promise.all([fields.boundingBox(), sample.boundingBox()]);
      return codeBox!.y >= tableBox!.y + tableBox!.height && codeBox!.x + codeBox!.width <= 375;
    }).toBe(true);
    await sample.getByRole("button", { name: "复制 JSONL" }).click();
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied).not.toMatch(/[\r\n]/);
    expect(JSON.parse(copied)).toEqual(JSON.parse((await sample.locator("pre").textContent())!));
  });

  test("首页显示数据构造方案和公开榜单统计，不再展示默认基线", async ({ page }) => {
    const source = await (await page.request.get("/api/v1/leaderboard")).json();
    const scores = source.entries.map((entry: { overall: number }) => entry.overall);
    await page.goto("/");
    await expect(page.locator("h1")).toContainText("Model × Harness");
    await expect(page.locator("body")).not.toContainText(/知识库|检索框架|× KB/);
    await expect(page.getByRole("heading", { name: "评测题是怎么构造出来的" })).toBeVisible();
    await expect(page.getByRole("heading", { name: /数据同步与服务架构/ })).toHaveCount(0);
    const stats = page.locator(".home-hero .stats");
    await expect(stats).not.toContainText("官方基线");
    await expect(stats.locator(".stat").filter({ hasText: "历史榜公开成绩" }).locator(".num"))
      .toHaveText(String(scores.length));
    const best = stats.locator(".stat").filter({ hasText: "历史榜最高通过率" }).locator(".num");
    await expect(best).toHaveText(scores.length ? `${(Math.max(...scores) * 100).toFixed(1)}%` : "—");
    await page.route("**/api/v1/leaderboard", (route) => route.fulfill({ json: { ...source, entries: [] } }));
    await page.reload();
    await expect(stats.locator(".stat").filter({ hasText: "历史榜公开成绩" }).locator(".num")).toHaveText("0");
    await expect(best).toHaveText("—");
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


test("Verify LM 按需加载，窄屏可用键盘选择模型、试跑并保存", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  const user = { username: "admin", tenant: "local" };
  const auth = { revision: 3, base_url: "https://fixture.invalid/v1", auth_scheme: "Bearer" };
  const settings = { ...auth, model: "old", has_api_key: true };
  const selected = "judge-" + "very-long-name-".repeat(10);
  const calls: string[] = [];
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: { user } }));
  await page.route("**/api/**/submissions?**", (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
  await page.route("**/api/auth/verify-lm**", async (route) => {
    const request = route.request();
    const action = request.url().split("/").at(-1);
    calls.push(request.method() + " " + action);
    if (request.method() === "GET") return route.fulfill({ json: settings });
    if (action === "models") {
      expect(request.postDataJSON()).toEqual(auth);
      return route.fulfill({ json: { items: ["old", selected] } });
    }
    expect(request.postDataJSON()).toEqual({ ...auth, model: selected });
    if (action === "check") return route.fulfill({ json: { ok: true } });
    return route.fulfill({ json: { ...settings, model: selected, revision: 4 } });
  });
  await page.goto("/admin");
  const open = page.getByRole("button", { name: "Verify LM" });
  await expect(open).toBeVisible();
  expect(calls).toEqual([]);
  await open.click();
  const picker = page.getByRole("combobox", { name: /裁判模型/ });
  await expect(picker).toBeEnabled();
  await picker.press("Enter");
  await expect(page.getByRole("option", { name: selected })).toBeVisible();
  await page.keyboard.press("End");
  await page.keyboard.press("Enter");
  await expect(picker).toHaveAttribute("title", selected);
  await page.getByRole("button", { name: "试跑两份样例" }).click();
  await expect(page.getByText(/试跑通过，/)).toBeVisible();
  await page.getByRole("button", { name: "保存配置" }).click();
  await expect(page.getByText(/已保存，新请求/)).toBeVisible();
  expect(calls).toEqual(["GET verify-lm", "POST models", "POST check", "PUT verify-lm"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await page.getByLabel("网关基础地址").fill("https://other.invalid/v1");
  await expect(picker).toBeDisabled();
  await expect(page.getByRole("button", { name: "保存配置" })).toBeDisabled();
});
