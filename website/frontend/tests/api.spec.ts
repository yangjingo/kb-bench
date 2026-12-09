import { expect, test } from "@playwright/test";

test.describe("后端 API 契约", () => {
  test("healthz", async ({ request }) => {
    const r = await request.get("/healthz");
    expect(r.ok()).toBeTruthy();
    expect(await r.json()).toEqual({ ok: true });
  });

  test("leaderboard：基线 + 真实提交（零 MOCK）", async ({ request }) => {
    const r = await request.get("/api/v1/leaderboard");
    expect(r.ok()).toBeTruthy();
    const data = await r.json();
    const types = data.entries.map((e: { type: string }) => e.type);
    // 榜单是共享可变状态（API 提交会追加条目），这里断言结构而非写死总数
    expect(data.entries.length).toBeGreaterThanOrEqual(2);
    expect(types.filter((t: string) => t === "baseline")).toHaveLength(1);
    expect(types.filter((t: string) => t === "real").length).toBeGreaterThanOrEqual(1);
    expect(types.filter((t: string) => t === "mock")).toHaveLength(0); // MOCK 数据已全量下线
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
    expect(es.knowledge_domains).toHaveLength(5);
    expect(es.examples).toHaveLength(8);

    const faq = await (await request.get("/api/v1/faq")).json();
    expect(faq.faqs).toHaveLength(8);

    const cl = await (await request.get("/api/v1/changelog")).json();
    expect(cl.entries.length).toBeGreaterThanOrEqual(3);
  });

  test("题库：50 题导入", async ({ request }) => {
    const r = await request.get("/api/v1/playground/bank");
    expect(r.ok()).toBeTruthy();
    const data = await r.json();
    expect(data.count).toBe(50);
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

  test("提交：无 token 401 / 有 token 上榜", async ({ request }) => {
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

    const ok = await request.post("/api/v1/submissions", {
      data: payload,
      headers: { "X-Api-Token": "dev-token" },
    });
    expect(ok.status()).toBe(201);
    const out = await ok.json();
    expect(out.total).toBe(2);
    expect(out.overall).toBeCloseTo(0.5);

    const lb = await (await request.get("/api/v1/leaderboard")).json();
    const entry = lb.entries.find((e: { id: string }) => e.id === "pw-model__pw-harness");
    expect(entry).toBeTruthy();
    expect(entry.overall).toBeCloseTo(0.5);

    // 清理测试数据（DELETE 管理接口），避免污染榜单
    const del = await request.delete("/api/v1/submissions/pw-model__pw-harness", {
      headers: { "X-Api-Token": "dev-token" },
    });
    expect(del.ok()).toBeTruthy();
    const lb2 = await (await request.get("/api/v1/leaderboard")).json();
    expect(lb2.entries.find((e: { id: string }) => e.id === "pw-model__pw-harness")).toBeUndefined();
  });

  test("提交：DELETE 不存在的条目返回 404", async ({ request }) => {
    const r = await request.delete("/api/v1/submissions/not-exist", {
      headers: { "X-Api-Token": "dev-token" },
    });
    expect(r.status()).toBe(404);
  });
});
