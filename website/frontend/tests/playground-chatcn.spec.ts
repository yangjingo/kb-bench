/* 体验场组件化冒烟：chatcn 组件渲染 / 推荐题 / chips / 流式会话 */
import { test, expect, type Page } from "@playwright/test";
import type { ChatEvent } from "../src/types/dto";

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

// 只拦截 SSE 传输，仍经过实际的请求构造、解码、事件合并与 AbortSignal。
interface StreamFixture {
  questions: string[];
  aborted: number;
  disconnect: () => void;
  emit: (events: ChatEvent[], end: boolean) => void;
}

declare global {
  interface Window { fixture: StreamFixture }
}

async function openPlayground(page: Page) {
  await page.route("**/api/v1/playground/probe**", route => route.fulfill({ json: online }));
  await page.addInitScript(() => {
    const fetch = window.fetch;
    const fixture: StreamFixture = { questions: [], aborted: 0, emit: () => {}, disconnect: () => {} };
    window.fixture = fixture;
    window.fetch = (request, init) => {
      if (request !== "/api/v1/playground/chat") return fetch(request, init);
      fixture.questions.push(JSON.parse(String(init?.body)).question);
      const encoder = new TextEncoder();
      const stream = new ReadableStream({
        start(controller) {
          init?.signal?.addEventListener("abort", () => {
            fixture.aborted++;
            controller.error(new DOMException("Stopped", "AbortError"));
          });
          fixture.disconnect = () => controller.error(new TypeError("连接断开"));
          fixture.emit = (events, end) => {
            const sse = events.map(event => `data: ${JSON.stringify(event)}\n\n`).join("");
            const bytes = encoder.encode(sse);
            // 将字节切在任意位置，覆盖跨数据包的事件。
            controller.enqueue(bytes.slice(0, 13));
            controller.enqueue(bytes.slice(13));
            if (end) controller.close();
          };
        },
      });
      return Promise.resolve(new Response(stream, { headers: { "Content-Type": "text/event-stream" } }));
    };
  });
  await page.goto("/playground");
  await expect(page.locator(".pg-judge")).toContainText(online.models.verify.model_id);
  return page.getByRole("textbox", { name: "Message" });
}

async function emit(page: Page, events: ChatEvent[], end = false) {
  await page.evaluate(args => window.fixture.emit(args.events, args.end), { events, end });
}

test("中文组词、粘贴与多行输入不误发，停止生成保留已收文本和新草稿", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const box = await openPlayground(page);
  await box.fill("中文");
  await box.evaluate(el => {
    el.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
    const enter = () => el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    enter();
    el.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
    enter();
  });
  await box.press("Shift+Enter");
  await page.evaluate(() => navigator.clipboard.writeText("粘贴内容"));
  await box.press("Control+v");
  await expect(box).toHaveValue("中文\n粘贴内容");
  expect(await page.evaluate(() => window.fixture.questions)).toEqual([]);
  await box.press("Enter");
  const stop = page.getByRole("button", { name: "停止生成" });
  await expect(stop).toBeEnabled();
  await emit(page, [{ type: "content", text: "已收" }, { type: "content", text: "到" }]);
  await box.fill("下一问");
  await box.press("Enter");
  await box.press("Escape");
  await expect(stop).toHaveCount(0);
  await expect(page.locator("[data-slot=streaming-text]")).toContainText("已收到");
  await expect(box).toHaveValue("下一问");
  expect(await page.evaluate(() => window.fixture.questions)).toEqual(["中文\n粘贴内容"]);
  await box.press("Control+Enter");
  await expect(stop).toBeEnabled();
  await stop.click();
  await expect(stop).toHaveCount(0);
  expect(await page.evaluate(() => window.fixture.aborted)).toBe(2);
});

test.describe("触屏输入", () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 720 } });

  test("Enter 换行，超长输入限高并可滚动，发送后恢复原高度", async ({ page }) => {
    const box = await openPlayground(page);
    const height = await box.evaluate(el => el.clientHeight);
    await box.fill("第一行");
    await box.press("Enter");
    await expect(box).toHaveValue("第一行\n");
    await box.fill("多行\n".repeat(60));
    await box.evaluate(el => { el.scrollTop = 0; });
    await expect(box).toHaveAttribute("data-fade-bottom", "");
    expect(await box.evaluate(el => el.clientHeight)).toBeLessThanOrEqual(288);
    await page.getByRole("button", { name: "发送", exact: true }).tap();
    await expect(page.getByRole("log")).toBeVisible();
    await emit(page, [{ type: "content", text: "收到" }, { type: "done" }], true);
    await expect(box).toHaveValue("");
    await expect.poll(() => box.evaluate(el => el.clientHeight)).toBe(height);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  });
});

test("交错的思考、工具与正文按顺序保留，异常参数、复制、用量和重试可用", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const box = await openPlayground(page);
  const question = "请计算";
  await box.fill(question);
  await box.press("Enter");
  await expect(page.getByRole("log")).toBeVisible();

  const input = { query: "引号\"和换行\n", flag: true, values: [1, null] };
  const raw = '{"command":"<b>未完成';
  await emit(page, [
    { type: "note", text: "使用外部工具" },
    { type: "thinking", text: "核对" }, { type: "thinking", text: "参数" },
    { type: "tool_calls", tool_calls: [
      { function: { name: "web_search", arguments: JSON.stringify(input) } },
      { function: { name: "web_search", arguments: raw } },
    ] },
  ]);
  const reasoning = page.locator("[data-slot=message-reasoning]");
  await reasoning.getByRole("button").click();
  await expect(reasoning.locator("p")).toHaveText("核对参数");
  const calls = page.locator("[data-slot=tool-call]");
  await expect(calls).toHaveCount(2);
  await expect(calls.first()).toHaveAttribute("data-tool-state", "input-available");
  await calls.last().getByRole("button").first().click();
  await expect(calls.last().locator("pre")).toHaveText(raw);
  await emit(page, [
    { type: "tool_result", name: "web_search", result: "后一次调用" },
    { type: "content", text: "片段一" }, { type: "content", text: "、片段二" },
    { type: "tool_result", name: "web_search", result: "前一次调用" },
    { type: "usage", usage: { total_tokens: 42, prompt_tokens: 30, completion_tokens: 12 } },
    { type: "error", text: "网关超时" }, { type: "done" },
  ], true);

  await expect(page.getByRole("alert")).toContainText("网关超时");
  await expect(page.locator(".pg-note")).toHaveText("使用外部工具");
  await expect(page.getByTestId("pg-stats")).toContainText("42 tok");
  await expect(page.locator("[data-slot=streaming-text]")).toContainText("片段一、片段二");
  await expect(calls.last().locator("pre").last()).toHaveText("后一次调用");
  await calls.first().getByRole("button").first().click();
  for (const [label, expected] of [["input", JSON.stringify(input, null, 2)], ["output", "前一次调用"]]) {
    const section = calls.first().getByRole("heading", { name: label }).locator("..");
    const button = section.getByRole("button");
    await expect(button).toHaveAccessibleName(`Copy ${label}`);
    await button.click();
    await expect(button).toHaveAccessibleName("Copied");
    await expect(button).toContainText("Copied");
    // Windows 原生剪贴板会把换行保存为 CRLF。
    const copied = await page.evaluate(() => navigator.clipboard.readText());
    expect(copied.replace(/\r\n/g, "\n")).toBe(expected);
  }
  await calls.last().getByRole("button").first().click();
  await expect(calls.last().locator("pre").first()).not.toBeVisible();
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("alert")).toHaveCount(0);
  await expect(page.getByTestId("pg-stats")).toHaveCount(0);
  expect(await page.evaluate(() => window.fixture.questions)).toEqual([question, question]);
  await emit(page, [{ type: "content", text: "重试成功" }, { type: "done" }], true);
  await expect(page.getByText("重试成功", { exact: true })).toBeVisible();
  await expect(page.locator("[data-role=user]")).toHaveCount(2);
});

test("阅读旧消息时暂停跟随，回到底部后继续跟随，离开时中止请求", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const box = await openPlayground(page);
  await box.fill("长回复");
  await box.press("Enter");
  const log = page.getByRole("log");
  await expect(log).toBeVisible();
  const gap = () => log.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop);
  await emit(page, [{ type: "content", text: "第一段\n".repeat(90) }]);
  await expect.poll(() => log.evaluate(el => el.scrollTop)).toBeGreaterThan(1000);
  await log.press("Home");
  await expect.poll(() => log.evaluate(el => el.scrollTop)).toBe(0);
  const latest = page.getByRole("button", { name: "Scroll to latest" });
  await expect(latest).toBeVisible();
  await emit(page, [{ type: "content", text: "正在追加\n".repeat(12) }]);
  await expect(log).toContainText("正在追加");
  await expect(page.locator("[data-caret-state=waiting]")).toBeVisible();
  expect(await log.evaluate(el => el.scrollTop)).toBe(0);
  await latest.click();
  await expect.poll(gap).toBeLessThanOrEqual(1);
  await emit(page, [{ type: "content", text: "继续追加\n".repeat(20) }]);
  await expect(log).toContainText("继续追加");
  await expect.poll(gap).toBeLessThanOrEqual(1);
  await page.locator('a[href="/leaderboard"]').first().click();
  await expect.poll(() => page.evaluate(() => window.fixture.aborted)).toBe(1);
});

test("未回传工具结果时区分结束和停止，连续用量只保留最新值", async ({ page }) => {
  const box = await openPlayground(page);
  const call: ChatEvent = { type: "tool_calls", tool_calls: [{ function: { name: "runCalculator" } }] };
  await page.locator("[data-slot=suggestion]").first().click();
  await expect(page.getByRole("log")).toBeVisible();
  await emit(page, [call, { type: "content", text: "答案" }, { type: "usage", usage: { total_tokens: 12 } },
    { type: "content", text: "完成" }, { type: "usage", usage: { total_tokens: 86 } },
    { type: "done" }], true);
  const tools = page.locator("[data-slot=tool-call]");
  await expect(tools.first()).toContainText("未返回结果");
  await expect(page.locator("[data-slot=streaming-text]")).toContainText("答案完成");
  await expect(page.getByTestId("pg-stats")).toContainText("86 tok");
  await expect(page.getByTestId("pg-stats")).not.toContainText("12 tok");

  await box.fill("第二问");
  await box.press("Enter");
  await expect(page.locator("[data-role=user]")).toHaveCount(2);
  await emit(page, [call]);
  await expect(tools.last().locator("[data-slot=spinner]")).toBeVisible();
  await box.fill("草稿不应自动发送");
  await page.getByRole("button", { name: "停止生成" }).click();
  await expect(tools.last()).toContainText("已停止");
  await expect(tools.first()).toContainText("未返回结果");
  await expect(page.locator("[data-slot=spinner]")).toHaveCount(0);
  await expect(box).toHaveValue("草稿不应自动发送");
  expect(await page.evaluate(() => window.fixture.questions.length)).toBe(2);
});

test("探测失败、未安装 CLI 与模型变化后可重新检测并按原问题重试", async ({ page }) => {
  let state = "failure";
  const changed = { ...online, models: { verify: { model_id: "team/new-judge", ok: true } } };
  const sent: { model: string; question: string }[] = [];
  await page.route("**/api/v1/playground/probe**", route => {
    if (state === "failure") return route.fulfill({ status: 503, json: {} });
    if (state !== "changed") expect(new URL(route.request().url()).searchParams.get("force")).toBe("1");
    const json = state === "no-cli" ? { ...online, harnesses: {} } : state === "changed" ? changed : online;
    return route.fulfill({ json });
  });
  await page.route("**/api/v1/playground/chat", route => {
    sent.push(route.request().postDataJSON());
    if (sent.length === 1) {
      state = "changed";
      return route.fulfill({ status: 409, json: { detail: "裁判模型已变更" } });
    }
    return route.fulfill({ contentType: "text/event-stream",
      body: 'data: {"type":"content","text":"恢复成功"}\n\ndata: {"type":"done"}\n\n' });
  });
  await page.goto("/playground");
  const status = page.locator(".pg-judge");
  const refresh = page.getByRole("button", { name: "重新检测" });
  await expect(status).toContainText("检测失败");
  const box = page.getByRole("textbox", { name: "Message" });
  await box.fill("保存这一问");
  state = "no-cli";
  await refresh.click();
  await expect(status).toContainText("未检测到可用的 Harness CLI");
  await expect(page.getByRole("button", { name: "发送", exact: true })).toBeDisabled();
  state = "online";
  await refresh.click();
  await expect(status).toContainText("team/selected-judge");
  await expect(box).toHaveValue("保存这一问");
  await box.press("Enter");
  await expect(page.getByRole("alert")).toContainText("裁判模型已变更");
  await expect(status).toContainText("team/new-judge");
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("恢复成功")).toBeVisible();
  expect(sent.map(({ question, model }) => [question, model])).toEqual([
    ["保存这一问", "team/selected-judge"], ["保存这一问", "team/new-judge"],
  ]);
});

test("连接中断前保留最后一批文本，窄屏长工具输出可键盘滚动", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  const box = await openPlayground(page);
  await box.fill("读取日志");
  await box.press("Enter");
  await expect(page.getByRole("log")).toBeVisible();
  await emit(page, [
    { type: "tool_calls", tool_calls: [{ function: { name: "read_file", arguments: '{"path":"very-long-file.txt"}' } }] },
    { type: "tool_result", name: "read_file", result: "一行日志\n".repeat(100) },
  ]);
  const tool = page.locator("[data-slot=tool-call]");
  await tool.getByRole("button").first().click();
  const output = tool.locator("pre").last();
  await expect(output).toHaveAttribute("tabindex", "0");
  await output.press("End");
  await expect.poll(() => output.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
  await emit(page, [{ type: "content", text: "部分" }, { type: "content", text: "反馈" }]);
  await page.evaluate(() => window.fixture.disconnect());
  await expect(page.getByRole("alert")).toContainText("连接断开");
  await expect(page.locator("[data-slot=streaming-text]")).toContainText("部分反馈");
  await expect(page.locator("[data-slot=streaming-caret]")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
});
