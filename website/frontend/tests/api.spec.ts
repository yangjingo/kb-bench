import { expect, test } from "@playwright/test";

test.describe("后端 API 契约", () => {
  test("healthz", async ({ request }) => {
    const r = await request.get("/healthz");
    expect(r.ok()).toBeTruthy();
    expect(await r.json()).toEqual({ ok: true });
  });

  test("leaderboard：只公开审核通过的真实提交", async ({ request }) => {
    const r = await request.get("/api/v1/leaderboard");
    expect(r.ok()).toBeTruthy();
    const data = await r.json();
    expect(data.entries.every((e: { type: string }) => e.type === "real")).toBe(true);
    expect(data.entries.every((e: { status: string; verified: boolean }) => e.status === "verified" && e.verified)).toBe(true);
    const roster = data.planned_roster.entries;
    expect(roster).toHaveLength(12); // 7 Harness（含 Claude Code）+ 5 模型
    expect(roster.filter((e: { kind: string }) => e.kind === "Harness")).toHaveLength(7);
    expect(roster.filter((e: { kind: string }) => e.kind === "模型")).toHaveLength(5);
  });

  test("leaderboard：ETag 条件请求返回 304", async ({ request }) => {
    const r1 = await request.get("/api/v1/leaderboard");
    const etag = r1.headers()["etag"];
    expect(etag).toBeTruthy();
    const r2 = await request.get("/api/v1/leaderboard", { headers: { "If-None-Match": etag } });
    expect(r2.status()).toBe(304);
  });

  test("evalsets / playground / faq / changelog 契约", async ({ request }) => {
    const es = await (await request.get("/api/v1/evalsets")).json();
    expect(es.knowledge_domains.length).toBeGreaterThan(0);
    expect(es.examples.length).toBeGreaterThan(0);

    const faq = await (await request.get("/api/v1/faq")).json();
    expect(faq.faqs).toHaveLength(8);
    expect(JSON.stringify(faq.faqs)).not.toMatch(/检索框架|retrieval_hit/);

    const cl = await (await request.get("/api/v1/changelog")).json();
    expect(cl.entries.length).toBeGreaterThanOrEqual(3);
  });

  test("体验场题库导入 Demo950 的 30 道题", async ({ request }) => {
    const r = await request.get("/api/v1/playground/bank");
    expect(r.ok()).toBeTruthy();
    const data = await r.json();
    expect(data.count).toBe(30);
    expect(data.items).toHaveLength(30);
    expect(data.items[0]).toHaveProperty("q");
    expect(data.items[0]).toHaveProperty("level");
  });

  test("停用的体验场和历史提交接口拒绝写入", async ({ request }) => {
    for (const endpoint of [
      "playground/votes", "playground/sample", "playground/arena", "playground/answer",
      "questions/bulk", "submissions", "admin/submissions/not-exist/verify", "admin/submissions/not-exist/reject",
    ]) {
      const response = await request.post(`/api/v1/${endpoint}`, { data: {} });
      expect([404, 405, 410], endpoint).toContain(response.status());
    }
    expect([404, 405, 410]).toContain((await request.delete("/api/v1/submissions/not-exist")).status());
  });

  test("匿名访问管理、审核和 MLflow 接口时返回 401", async ({ request }) => {
    for (const path of ["/api/auth/tokens", "/api/auth/mlflow", "/api/v2/submissions", "/api/v1/admin/submissions"]) {
      expect((await request.get(path, { maxRedirects: 0 })).status()).toBe(401);
    }
  });
});
