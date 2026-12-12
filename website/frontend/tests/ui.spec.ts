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
    await page.getByRole("button", { name: "全部", exact: true }).click();
    await page.getByRole("button", { name: "矩阵总览" }).click();
    const matrix = page.getByTestId("lb-matrix");
    await expect(matrix.locator("thead th").first()).toContainText("Harness");

    // 待评测名单
    await expect(page.getByText("待评测名单（预留槽位）")).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("搜索保留原榜名次，筛选可从链接恢复", async ({ page }) => {
    const source = await (await page.request.get("/api/v1/leaderboard")).json();
    const example = source.entries[0];
    await page.route("**/api/v1/leaderboard", (route) => route.fulfill({ json: {
      ...source,
      entries: [
        { ...example, id: "fixture-alpha", model: "Alpha Search", harness: "Pi", overall: 0.97, by_difficulty: { L3: 0.7 } },
        { ...example, id: "fixture-beta", model: "Beta Search", harness: "DSH", overall: 0.83, by_difficulty: {} },
      ],
    } }));
    await page.goto("/leaderboard");
    const search = page.getByRole("searchbox", { name: "查找组合" });
    await search.fill("beta dsh");
    const rows = page.getByTestId("lb-detail").locator("tbody tr");
    await expect(rows).toHaveCount(1);
    await expect(rows.first().locator("td").first()).toHaveText("2");
    await page.getByRole("button", { name: "L3 通过率" }).click();
    await page.reload();
    await expect(search).toHaveValue("beta dsh");
    await expect(page.getByRole("button", { name: "L3 通过率" })).toHaveAttribute("aria-pressed", "true");
    await expect(rows.first().locator("td").first()).toHaveText("—");
    await page.getByRole("button", { name: "矩阵总览" }).click();
    await expect(page.getByTestId("lb-matrix").getByText("Beta Search")).toBeVisible();
    await expect(page.getByTestId("lb-matrix").getByText("Alpha Search")).toHaveCount(0);
  });

  test("公开排行榜只加载总榜", async ({ page }) => {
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

  test("公共数据加载失败可重试，切换页面可复用已读评测集", async ({ page }) => {
    let reads = 0;
    let fail = true;
    await page.route("**/api/v1/evalsets", async (route) => {
      reads++;
      if (fail) return route.fulfill({ status: 503, json: {} });
      await route.continue();
    });
    await page.goto("/evalsets");
    await expect(page.getByRole("alert")).toContainText("暂时无法加载评测集数据");
    const failedReads = reads;
    fail = false;
    await page.getByRole("button", { name: "重试" }).click();
    await expect(page.locator(".schema-fields tbody tr").first()).toBeVisible();
    await page.locator(".nav-links").getByRole("link", { name: "首页" }).click();
    await expect(page.getByRole("region", { name: "知识域总览" })).toBeVisible();
    await page.locator(".nav-links").getByRole("link", { name: "评测集与示例" }).click();
    await expect(page.locator(".schema-fields tbody tr").first()).toBeVisible();
    expect(reads).toBe(failedReads + 1);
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
    expect(await (await request.get("/AGENTS.md")).text()).toBe(guideText);
    expect(guideText).toContain("用户确认的评测服务根网址");
    expect(guideText).toContain("公开数据集无需单独申请授权");
    expect(guideText).toMatch(/先识别当前 Harness 和模型[\s\S]*等用户明确确认后再创建计划[\s\S]*--plan-file/);
    for (const cli of ["claude", "codex", "opencode", "dsh", "pi"]) {
      expect(guideText).toContain(`${cli} --version`);
    }
    expect(guideText).toContain("只探测本机 Pi");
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
    await main.getByText("附上执行轨迹", { exact: true }).click();
    await expect(main.locator(".codeblock").filter({ hasText: "Trace 模板与打包" }).locator("pre"))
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
      expect(query.get("cursor")).toBe("");
      const items = !id ? [pending] : id === verified.submission_id ? [verified] : [];
      return route.fulfill({ json: { items, next_cursor: id ? null : "more" } });
    });
    await page.goto("/admin");
    await expect(page.getByText(pending.submission_id)).toBeVisible();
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
    await expect(page.getByText("当前租户没有自建评测集")).toBeVisible();
    await page.getByRole("button", { name: "新建评测集" }).click();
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

  test("评测项 Schema 对齐双栏并复制单行 JSONL", async ({ page, context }) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/evalsets");
    const reveal = page.getByRole("button", { name: "展开答案与证据" }).first();
    await reveal.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "收起答案与证据" }).first()).toHaveAttribute("aria-expanded", "true");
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

  test("首页包含架构图板块", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: /数据同步与服务架构/ })).toBeVisible();
    await expect(page.getByRole("img", { name: /KB-Bench 数据同步与服务架构图/ })).toBeVisible();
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
