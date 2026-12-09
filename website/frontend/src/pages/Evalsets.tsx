import { useEffect, useState } from "react";
import { api } from "../api/client";
import SectionHead from "../components/SectionHead";
import CodeBlock from "../components/CodeBlock";
import type { Evalsets } from "../types/dto";

const LEVELS = [
  { key: "all", label: "全部" },
  { key: "L1", label: "L1 单跳事实" },
  { key: "L2", label: "L2 同章比较" },
  { key: "L3", label: "L3 多跳·计算" },
];

const DOMAIN_PILL: Record<string, { cls: string; label: string }> = {
  frozen: { cls: "frozen", label: "已冻结" },
  importing: { cls: "importing", label: "导入中" },
  reserved: { cls: "reserved", label: "预留" },
};

const SAMPLE_ITEM = `{
  "id": "950-c1-l1-0011",
  "sub_domain": "工勘规划与部署",
  "difficulty": "L1",
  "format": "single",
  "question": "Atlas950工勘预估方案中，海外液冷部署推荐使用哪一种工质液？",
  "options": [
    { "label": "A", "text": "乙二醇工质液" },
    { "label": "B", "text": "丙二醇工质液" },
    { "label": "C", "text": "去离子水加药剂" },
    { "label": "D", "text": "未加药的去离子水" }
  ],
  "answer_labels": ["A"],
  "answer": "乙二醇工质液",
  "evidence": [
    { "section": "材料04｜幻灯片 3", "verbatim": "（当前阶段海外推荐使用乙二醇工质液）" }
  ],
  "metric": "key_match",
  "version": "demo950",
  "review_status": "human_inherited"
}`;

export default function Evalsets() {
  const [es, setEs] = useState<Evalsets | null>(null);
  const [level, setLevel] = useState("all");
  const [openIds, setOpenIds] = useState<Set<string>>(new Set());

  useEffect(() => {
    api.evalsets().then(setEs).catch(console.error);
  }, []);

  const toggleExample = (id: string) => {
    setOpenIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const examples = (es?.examples ?? []).filter((x) => level === "all" || x.level === level);

  return (
    <>
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">Knowledge Domains</span>
            <span className="badge">冻结快照 · sha256</span>
          </div>
          <h1 style={{ fontSize: 40 }}>
            评测<span className="grad">细领域</span>与示例
          </h1>
          <p className="sub">
            站点托管单一 Demo 数据集：950 基础知识选择题 30 题（demo950 · 单选 22 + 多选 8）。
            完整评测集在评测仓库按分支管理（knowledge / basic 两线），经 bench/&lt;line&gt;/vX.Y tag 发布。
          </p>
        </div>
      </header>

      <section className="section" style={{ paddingTop: 24 }}>
        <div className="wrap">
          <SectionHead kicker="Domains" title="知识域" />
          <div className="table-wrap">
            <table>
              <thead><tr><th>知识域</th><th>状态</th><th>题量</th><th>知识原子</th><th>说明</th></tr></thead>
              <tbody>
                {(es?.knowledge_domains ?? []).map((d) => {
                  const p = DOMAIN_PILL[d.status] ?? { cls: "reserved", label: d.status };
                  return (
                    <tr key={d.id}>
                      <td>
                        <b>{d.name}</b>
                        <div className="sys-sub">{d.id} · {d.sha256}</div>
                      </td>
                      <td><span className={`pill ${p.cls}`}>{p.label}</span></td>
                      <td className="num-cell">{d.questions || "—"}</td>
                      <td className="num-cell">{d.atoms || "—"}</td>
                      <td style={{ color: "var(--muted)", fontSize: 13 }}>{d.note}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead kicker="Taxonomy" title="难度 × 题型（demo950 · 950 产品与训推）" />
          <div className="grid-3">
            {(es?.difficulty ?? []).map((d) => (
              <div key={d.level} className="card">
                <span className={`pill ${d.level.toLowerCase()}`} style={{ fontSize: 13 }}>{d.level}</span>
                <h3>{d.name} · {d.count} 题</h3>
                <p>{d.def}</p>
                <div className="score-bar" style={{ width: "100%", marginTop: 12 }}>
                    <i style={{ width: `${(d.count / Math.max(...(es?.difficulty ?? [{ count: 1 }]).map((x) => x.count))) * 100}%` }} />
                </div>
              </div>
            ))}
          </div>
          <div className="table-wrap" style={{ marginTop: 20 }}>
            <table>
              <thead><tr><th>策略</th><th>题型</th><th>难度</th><th>题量</th><th>考察点</th></tr></thead>
              <tbody>
                {(es?.types ?? []).map((t) => (
                  <tr key={t.code}>
                    <td className="num-cell">{t.code}</td>
                    <td><span className="pill t">{t.name}</span></td>
                    <td><span className={`pill ${t.level.toLowerCase()}`}>{t.level}</span></td>
                    <td className="num-cell">{t.count}</td>
                    <td style={{ color: "var(--muted)", fontSize: 13 }}>{t.desc}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead kicker="Sub Domains" title="子域分布" />
          <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 14 }}>
            {(es?.sub_domains ?? []).map((s) => (
              <div key={s.name} className="card" style={{ padding: 18, textAlign: "center" }}>
                <div style={{ fontSize: 26, fontWeight: 800 }}>{s.count}</div>
                <div style={{ fontSize: 13, fontWeight: 700, marginTop: 2 }}>{s.cn}</div>
                <div className="sys-sub">{s.name}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead
            kicker="Examples"
            title="示例题"
            desc="点击卡片展开「参考答案 + 证据」。示例来自 demo950 托管集，源自 950 存量题库并经七闸门质检 + LLM 删错审计。"
          />
          <div className="filter-row">
            {LEVELS.map((l) => (
              <button key={l.key} className={`chip${level === l.key ? " on" : ""}`} onClick={() => setLevel(l.key)}>
                {l.label}
              </button>
            ))}
          </div>
          <div className="grid-2">
            {examples.map((x) => (
              <div
                key={x.id}
                className={`card example-card${openIds.has(x.id) ? " open" : ""}`}
                onClick={() => toggleExample(x.id)}
              >
                <div>
                  <span className="pill id">{x.id}</span>
                  <span className={`pill ${x.level.toLowerCase()}`}>{x.level}</span>
                  <span className="pill t">{x.type}</span>
                  <span className="pill s">{x.domain}</span>
                </div>
                <div className="q">{x.q}</div>
                <div className="peek">展开答案与证据</div>
                <div className="answer-zone">
                  <div className="ans-box"><b>参考答案：</b>{x.a}</div>
                  <div className="ev-box"><b>证据</b>：{x.evidence}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead kicker="Schema" title="评测项 Schema" />
          <div className="grid-2">
            <div className="table-wrap">
              <table>
                <thead><tr><th>字段</th><th>说明</th></tr></thead>
                <tbody>
                  {(es?.schema_fields ?? []).map((f) => (
                    <tr key={f.field}>
                      <td><code>{f.field}</code></td>
                      <td style={{ color: "var(--muted)", fontSize: 13 }}>{f.desc}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div>
              <CodeBlock title="evalset.jsonl · 单条示例" code={SAMPLE_ITEM} />
            </div>
          </div>
        </div>
      </section>
    </>
  );
}
