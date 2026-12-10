import { expect, test } from "@playwright/test";

test.describe("后端 API 契约", () => {
  test("healthz", async ({ request }) => {
    const r = await request.get("/healthz");
    expect(r.ok()).toBeTruthy();
    expect(await r.json()).toEqual({ ok: true });
  });

  test("leaderboard：仅公开基线与审核通过的提交", async ({ request }) => {
    const r = await request.get("/api/v1/leaderboard");
    expect(r.ok()).toBeTruthy();
    const data = await r.json();
    const types = data.entries.map((e: { type: string }) => e.type);
    expect(types.filter((t: string) => t === "baseline")).toHaveLength(1);
    expect(types.filter((t: string) => t === "mock")).toHaveLength(0);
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

  test("投票：POST 后 tally 累计", async ({ request }) => {
    const qid = `pw-${Date.now()}`;
    const body = { question_id: qid, combo_a: "pw-a", combo_b: "pw-b" };
    await request.post("/api/v1/playground/votes", { data: { ...body, vote: "a" } });
    await request.post("/api/v1/playground/votes", { data: { ...body, vote: "b" } });
    const r = await request.get(
      `/api/v1/playground/votes?question_id=${qid}&combo_a=pw-a&combo_b=pw-b`,
    );
    expect(await r.json()).toEqual({ a: 1, b: 1, tie: 0, bad: 0 });
  });

  test("提交需要有效令牌", async ({ request }) => {
    const payload = {
      model: "PW-Model",
      harness: "PW-Harness",
      evalset_version: "v0.1",
      date: "2026-12-07",
      note: "playwright 冒烟",
      results: [
        { id: "pw-001", pass: true, retrieval_hit: true, difficulty: "L1", question_type: "fact" },
        { id: "pw-002", pass: false, retrieval_hit: false, difficulty: "L3", question_type: "calculation" },
      ],
    };
    const no = await request.post("/api/v1/submissions", { data: payload });
    expect(no.status()).toBe(401);
  });

  test("匿名访问管理、审核和 MLflow 接口时返回 401", async ({ request }) => {
    for (const path of ["/api/auth/tokens", "/api/auth/mlflow", "/api/v2/submissions", "/api/v1/admin/submissions"]) {
      expect((await request.get(path, { maxRedirects: 0 })).status()).toBe(401);
    }
    expect((await request.delete("/api/v1/submissions/not-exist")).status()).toBe(401);
  });
});
