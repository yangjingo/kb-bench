// 第二阶段任务 04：体验场固定回放（默认 72 次 × 240 片段）。
// 运行：KB_SOAK_SESSIONS=72 KB_SOAK_CHUNKS=240 npx playwright test playground-soak.spec.ts --workers=1
// 输出 tests/perf/results/playground-soak.json：首次输入、打开、发送、工具流、
// 回到底部、停止耗时，以及首屏请求数与主 JS gzip 体积。停止后到达的旧片段不得污染当前会话。
import { expect, test, type Page } from "@playwright/test";
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const repo = resolve(here, "..", "..", "..");
const sessions = Number(process.env.KB_SOAK_SESSIONS || 72);
const chunks = Number(process.env.KB_SOAK_CHUNKS || 240);
const outPath = process.env.KB_SOAK_OUT || join(repo, "tests", "perf", "results", "playground-soak.json");

const online = {
  model_status: "online",
  models: { verify: { model_id: "soak-judge", ok: true } },
  harnesses: { PI: { mode: "cli", installed: true, version: "fixture" } },
};

interface Step {
  open: number; first_input: number; send: number; stream: number; tool_stream: number;
  scroll_bottom: number; stop?: number; stop_response?: number; stop_dispatch?: number; stop_aborted?: boolean;
}

async function openPlayground(page: Page) {
  await page.route("**/api/v1/playground/probe**", route => route.fulfill({ json: online }));
  await page.addInitScript(() => {
    const fetch = window.fetch;
    const fixture = { aborted: 0, emit: (_e: unknown[], _end: boolean) => {}, };
    (window as any).fixture = fixture;
    window.fetch = (request, init) => {
      if (request !== "/api/v1/playground/chat") return fetch(request, init);
      const encoder = new TextEncoder();
      const stream = new ReadableStream({
        start(controller) {
          init?.signal?.addEventListener("abort", () => {
            fixture.aborted++;
            controller.error(new DOMException("Stopped", "AbortError"));
          });
          fixture.emit = (events: unknown[], end: boolean) => {
            try {
              const sse = (events as any[]).map(event => `data: ${JSON.stringify(event)}\n\n`).join("");
              controller.enqueue(encoder.encode(sse));
              if (end) controller.close();
            } catch {
              // 停止后的流已关闭：迟到片段在此被丢弃，UI 不得渲染
            }
          };
        },
      });
      return Promise.resolve(new Response(stream, { headers: { "Content-Type": "text/event-stream" } }));
    };
  });
}

function mainGzip(): { bytes: number; gzip: number } {
  const dist = resolve(repo, "website", "frontend", "dist", "assets");
  const largest = readdirSync(dist)
    .filter(name => name.endsWith(".js"))
    .map(name => ({ name, size: statSync(join(dist, name)).size }))
    .sort((a, b) => b.size - a.size)[0];
  const raw = readFileSync(join(dist, largest.name));
  return { bytes: raw.length, gzip: gzipSync(raw).length };
}

test.describe.configure({ mode: "serial" });

test("体验场固定回放", async ({ browser }) => {
  test.setTimeout(120_000 + sessions * (chunks / 24) * 1_500);
  const steps: Step[] = [];
  let firstScreenRequests = 0;
  let firstScreenMs = 0;
  const started = Date.now();
  for (let index = 0; index < sessions; index++) {
    const page = await browser.newPage();
    await openPlayground(page);
    if (index === 0) {
      let count = 0;
      page.on("request", () => count++);
      const opened = Date.now();
      await page.goto("/playground");
      await expect(page.getByRole("heading", { name: "体验场" })).toBeVisible({ timeout: 15000 });
      firstScreenMs = Date.now() - opened;
      // 首屏请求数等网络空闲后再读，避免只恰好数到 heading 绘制前发出的请求。
      await page.waitForLoadState("networkidle").catch(() => {});
      firstScreenRequests = count;
    } else {
      await page.goto("/playground");
      await expect(page.getByRole("heading", { name: "体验场" })).toBeVisible({ timeout: 15000 });
    }
    // 等 probe 结果应用、裁判就绪后再输入，避免 composer 离线态吞掉 Enter
    await expect(page.locator(".pg-judge")).toContainText("soak-judge", { timeout: 10000 });
    const box = page.getByRole("textbox", { name: "Message" });
    const step: Step = { open: 0, first_input: 0, send: 0, stream: 0, tool_stream: 0, scroll_bottom: 0 };

    let mark = Date.now();
    await box.fill(`soak ${index}`);
    step.first_input = Date.now() - mark;
    mark = Date.now();
    await box.press("Enter");
    await expect(page.getByRole("button", { name: "停止生成" })).toBeEnabled({ timeout: 5000 });
    step.send = Date.now() - mark;
    // 打开会话：从回车发送到懒加载的会话视口可见（冻结上一轮交互基线中的同名指标）。
    await expect(page.locator("[data-slot=conversation]")).toBeVisible({ timeout: 5000 });
    step.open = Date.now() - mark;

    const stopAt = index % 6 === 5; // 每 6 次会话演练一次停止
    mark = Date.now();
    const emit = (events: unknown[], end = false) =>
      page.evaluate(args => (window as any).fixture.emit(args.events, args.end), { events, end });
    await emit([
      { type: "thinking", text: "核对题意" },
      { type: "tool_calls", tool_calls: [{ function: { name: "runSoak" } }] },
    ]);
    await expect(page.locator("[data-slot=tool-call]").first()).toBeVisible({ timeout: 5000 });
    step.tool_stream = Date.now() - mark;
    if (stopAt) {
      const before = (await page.evaluate(() => (window as any).fixture.aborted)) as number;
      const stopMark = Date.now();
      await page.evaluate(() => {
        const state = { removed: 0 };
        (window as any).__soakStop = state;
        const button = document.querySelector('[aria-label="停止生成"]');
        button?.addEventListener("click", () => {
          const clicked = performance.now();
          const observer = new MutationObserver(() => {
            if (document.querySelector('[aria-label="停止生成"]')) return;
            state.removed = performance.now() - clicked;
            observer.disconnect();
          });
          observer.observe(document.body, { subtree: true, childList: true, attributes: true });
        }, { capture: true, once: true });
      });
      await page.getByRole("button", { name: "停止生成" }).click();
      await expect(page.getByRole("button", { name: "停止生成" })).toHaveCount(0, { timeout: 5000 });
      step.stop = Date.now() - mark;
      // 04 的 stop 从工具流开始前计时（含等待工具事件），保留以便跨版本对比；stop_response 仅量点击后的响应。
      step.stop_response = Date.now() - stopMark;
      // 页面内从 click 到停止按钮被移除的时间，排除 Playwright 点击本身的往返与轮询开销。
      step.stop_dispatch = (await page.evaluate(() => (window as any).__soakStop?.removed ?? 0)) as number;
      step.stop_aborted = ((await page.evaluate(() => (window as any).fixture.aborted)) as number) === before + 1;
      // 停止后旧片段不得污染当前会话
      await emit([{ type: "content", text: "迟到的旧片段" }]);
      const streaming = page.locator("[data-slot=streaming-text]");
      if (await streaming.count()) {
        await expect(streaming).not.toContainText("迟到的旧片段");
      }
    } else {
      const chunk = (index: number) => `片段${index}${"内容行".repeat(30)}`;
      for (let batch = 0; batch < chunks; batch += 24) {
        await emit(Array.from({ length: 24 }, (_, part) => ({
          type: "content", text: `${chunk(batch + part)}\n`,
        })));
        await page.waitForTimeout(0);
      }
      // 流式传输中真实滚轮上滚 → “回到底部”出现 → 点击回到最新 → 继续流完
      // The final batch may still be waiting for the next browser frame.
      await expect(page.locator("[data-slot=streaming-text]").last()).toContainText(chunk(chunks - 1));
      const box = await page.evaluate(() => {
        const viewports = [...document.querySelectorAll("[data-slot=conversation-viewport]")];
        const viewport = viewports.find(el => el.scrollHeight > el.clientHeight + 10) as HTMLElement | undefined;
        if (!viewport) return null;
        const rect = viewport.getBoundingClientRect();
        return { x: rect.x + rect.width / 2, y: rect.y + Math.min(rect.height / 2, 200) };
      });
      expect(box, "需要可滚动的会话视口").not.toBeNull();
      await page.mouse.move(box!.x, box!.y);
      await page.mouse.wheel(0, -600);
      const jump = page.locator("[data-slot=scroll-to-bottom][data-visible]").first();
      await expect(jump).toBeVisible({ timeout: 5000 });
      mark = Date.now();
      await jump.click();
      await expect
        .poll(() => page.evaluate(() => {
          const viewports = [...document.querySelectorAll("[data-slot=conversation-viewport]")];
          const viewport = viewports.find(el => el.scrollHeight > el.clientHeight + 10) as HTMLElement | undefined;
          if (!viewport) return Infinity;
          return viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight;
        }), { timeout: 5000 })
        .toBeLessThan(64);
      step.scroll_bottom = Date.now() - mark;
      await emit([{ type: "done" }], true);
      await expect(page.getByRole("button", { name: "停止生成" })).toHaveCount(0, { timeout: 30000 });
      step.stream = Date.now() - mark - step.scroll_bottom;
    }
    steps.push(step);
    console.log(`[soak] session ${index + 1}/${sessions} 完成`);
    await page.close();
  }

  const p95 = (values: number[]) => values.sort((a, b) => a - b)[Math.max(0, Math.ceil(0.95 * values.length) - 1)];
  const median = (values: number[]) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];
  const pick = (key: keyof Step) => steps.map(step => step[key]).filter((value): value is number =>
    typeof value === "number" && value > 0);
  const report = {
    sessions, chunks, total_seconds: Math.round((Date.now() - started) / 1000),
    first_screen: { requests: firstScreenRequests, ms: firstScreenMs },
    main_js: mainGzip(),
    streaming_ms: { p50: median(pick("stream")), p95: p95(pick("stream")) },
    first_input_ms: { p50: median(pick("first_input")), p95: p95(pick("first_input")) },
    send_ms: { p50: median(pick("send")), p95: p95(pick("send")) },
    tool_stream_ms: { p50: median(pick("tool_stream")), p95: p95(pick("tool_stream")) },
    scroll_bottom_ms: { p50: median(pick("scroll_bottom")), p95: p95(pick("scroll_bottom")) },
    stop_ms: { p50: median(pick("stop")), p95: p95(pick("stop")) },
    stop_response_ms: { p50: median(pick("stop_response")), p95: p95(pick("stop_response")) },
    stop_dispatch_ms: { p50: median(pick("stop_dispatch")), p95: p95(pick("stop_dispatch")) },
    open_ms: { p50: median(pick("open")), p95: p95(pick("open")) },
    stop_sessions: steps.filter(step => step.stop !== undefined).length,
    stale_chunks_rejected: steps.every(step => step.stop === undefined || step.stop_aborted),
    raw: steps,
  };
  mkdirSync(resolve(outPath, ".."), { recursive: true });
  writeFileSync(outPath, JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ ...report, raw: undefined }));
  expect(report.stale_chunks_rejected).toBeTruthy();
  expect(report.sessions).toBe(sessions);
});
