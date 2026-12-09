import { useEffect, useMemo, useState } from "react";
import { api, fmtPct } from "../api/client";
import SectionHead from "../components/SectionHead";
import type { Leaderboard, LeaderboardEntry } from "../types/dto";

type MetricKey = "overall" | "L1" | "L2" | "L3" | "retrieval_hit";
type View = "detail" | "matrix";

const METRICS: { key: MetricKey; label: string }[] = [
  { key: "overall", label: "总体通过率" },
  { key: "L1", label: "L1 通过率" },
  { key: "L2", label: "L2 通过率" },
  { key: "L3", label: "L3 通过率" },
  { key: "retrieval_hit", label: "检索命中率" },
];

const TYPES = [
  { key: "all", label: "全部" },
  { key: "baseline", label: "官方基线" },
  { key: "real", label: "真实提交" },
];

const metricLabel = (m: MetricKey) => METRICS.find((x) => x.key === m)?.label ?? "";

function metricOf(e: LeaderboardEntry, m: MetricKey): number {
  if (m === "overall" || m === "retrieval_hit") return e[m] ?? 0;
  return e.by_difficulty[m] ?? 0;
}

function cellClass(v: number | null): string {
  if (v == null) return "mc-na";
  if (v >= 0.9) return "mc-best";
  if (v >= 0.8) return "mc-mid";
  return "mc-low";
}

function TypeBadge({ e }: { e: LeaderboardEntry }) {
  if (e.type === "baseline")
    return (
      <>
        <span className="pill base" title={e.note}>基线</span>{" "}
        <span className="pill ok">已校验</span>
      </>
    );
  if (e.status === "pending" || !e.verified)
    return (
      <>
        <span className="pill base" title={e.note}>真实</span>{" "}
        <span className="pill pending" title="该结果待管理员核实，未经核实的分数仅供参考">⏳ 未核实</span>
      </>
    );
  return (
    <>
      <span className="pill base" title={e.note}>真实</span>
      {e.verified && <span className="pill ok">已校验</span>}
    </>
  );
}

export default function Leaderboard() {
  const [lb, setLb] = useState<Leaderboard | null>(null);
  const [view, setView] = useState<View>("detail");
  const [metric, setMetric] = useState<MetricKey>("overall");
  const [type, setType] = useState("all");

  const reload = () => api.leaderboard().then(setLb).catch(console.error);

  useEffect(() => {
    reload();
    // 在线刷新：30s 条件轮询（ETag/304 零负载）+ 页面聚焦时立即刷新
    const t = setInterval(reload, 30000);
    const onFocus = () => reload();
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onFocus);
    return () => {
      clearInterval(t);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onFocus);
    };
  }, []);

  const entries = useMemo(() => {
    if (!lb) return [];
    return lb.entries
      .filter((e) => type === "all" || e.type === type)
      .sort((a, b) => metricOf(b, metric) - metricOf(a, metric));
  }, [lb, metric, type]);

  const matrix = useMemo(() => {
    if (!lb) return null;
    const harnesses = [...new Set(lb.entries.map((e) => e.harness))];
    const models = [...new Set(lb.entries.map((e) => e.model))];
    const map = new Map(lb.entries.map((e) => [`${e.model}||${e.harness}`, e]));
    return { harnesses, models, map };
  }, [lb]);

  return (
    <>
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">评测集 {lb?.evalset_version ?? "…"}</span>
            <span className="badge">
              更新于 {lb?.updated_at ?? "…"} · {lb?.source === "db" ? "API 实时数据" : "静态数据"}
            </span>
          </div>
          <h1 style={{ fontSize: 40 }}>
            Model × Harness × KB <span className="grad">排行榜</span>
          </h1>
          <p className="sub">
            同一托管数据集（demo950 · 30 题选择题）下比较各「被测模型 × 检索框架」组合。橄榄绿 =
            官方基线 / 真实提交（经校验入榜），无任何演示占位数据。
          </p>
        </div>
      </header>

      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          <div className="lb-toolbar">
            <div className="filter-groups">
              <div className="filter-group">
                <span className="filter-label">视图</span>
                <div className="filter-row">
                  <button className={`chip${view === "detail" ? " on" : ""}`} onClick={() => setView("detail")}>
                    组合明细
                  </button>
                  <button className={`chip${view === "matrix" ? " on" : ""}`} onClick={() => setView("matrix")}>
                    矩阵总览
                  </button>
                </div>
              </div>
              <div className="filter-group">
                <span className="filter-label">指标</span>
                <div className="filter-row">
                  {METRICS.map((m) => (
                    <button
                      key={m.key}
                      className={`chip${metric === m.key ? " on" : ""}`}
                      onClick={() => setMetric(m.key)}
                    >
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>
              <div className="filter-group">
                <span className="filter-label">类型</span>
                <div className="filter-row">
                  {TYPES.map((t) => (
                    <button
                      key={t.key}
                      className={`chip${type === t.key ? " on" : ""}`}
                      onClick={() => setType(t.key)}
                    >
                      {t.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>

          {view === "detail" ? (
            <div className="table-wrap" data-testid="lb-detail">
              <table>
                <thead>
                  <tr>
                    <th>#</th><th>Model × Harness</th><th>类型</th>
                    <th>{metricLabel(metric)}</th><th>L1</th><th>L2</th><th>L3</th>
                    <th>检索命中</th><th>日期</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((e, i) => {
                    const rk = i + 1;
                    const v = metricOf(e, metric);
                    return (
                      <tr key={e.id}>
                        <td className={`rank-no r${rk}`}>#{rk}</td>
                        <td>
                          <div className="sys-name">
                            {e.model} <span className="sys-sub">×</span> {e.harness}
                          </div>
                          <div className="sys-sub">{e.id} · {e.config}</div>
                        </td>
                        <td><TypeBadge e={e} /></td>
                        <td className="num-cell">
                          {fmtPct(v)}
                          <div className="score-bar"><i style={{ width: `${v * 100}%` }} /></div>
                        </td>
                        <td className="num-cell">{fmtPct(e.by_difficulty.L1)}</td>
                        <td className="num-cell">{fmtPct(e.by_difficulty.L2)}</td>
                        <td className="num-cell">{fmtPct(e.by_difficulty.L3)}</td>
                        <td className="num-cell">{fmtPct(e.retrieval_hit)}</td>
                        <td className="num-cell">{e.date}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            matrix && (
              <>
                <div className="table-wrap" data-testid="lb-matrix">
                  <table>
                    <thead>
                      <tr>
                        <th>Harness ＼ Model</th>
                        {matrix.models.map((m) => (
                          <th key={m} style={{ textAlign: "center" }}>{m}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {matrix.harnesses.map((h) => (
                        <tr key={h}>
                          <td><b>{h}</b></td>
                          {matrix.models.map((m) => {
                            const e = matrix.map.get(`${m}||${h}`);
                            if (!e) return <td key={m} className="matrix-cell mc-na">—</td>;
                            const v = metricOf(e, metric);
                            return (
                              <td key={m} className={`matrix-cell ${cellClass(v)}`}>{fmtPct(v)}</td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="lb-note">单元格 = {metricLabel(metric)}；— = 组合未提交</p>
              </>
            )
          )}

          <p className="lb-note">
            评分口径：pass = 数值全覆盖或关键值命中（确定性判定）；retrieval_hit =
            证据块被检索命中；注入率 = 关键值越界比例。所有结果绑定评测集版本，跨版本不可比。
          </p>
          <p className="lb-note">
            在线刷新：本页每 30s 轮询 /api/v1/leaderboard；真实提交经 POST /api/v1/submissions
            校验入库后，无需重新部署即可上榜。
          </p>

          <div className="section-head" style={{ marginTop: 48 }}>
            <span className="kicker">Planned Roster</span>
            <h2 style={{ fontSize: 24 }}>待评测名单（预留槽位）</h2>
            <p>{lb?.planned_roster.note}</p>
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>名称</th><th>类别</th><th>状态</th><th>说明</th></tr></thead>
              <tbody>
                {(lb?.planned_roster.entries ?? []).map((r) => (
                  <tr key={r.name}>
                    <td><b>{r.name}</b></td>
                    <td><span className={`pill ${r.kind === "模型" ? "l1" : "s"}`}>{r.kind}</span></td>
                    <td><span className="pill reserved">{r.status}</span></td>
                    <td style={{ color: "var(--muted)", fontSize: 13 }}>{r.note}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

        </div>
      </section>
    </>
  );
}
