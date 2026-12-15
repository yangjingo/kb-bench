import { useEffect, useMemo } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import DatasetLeaderboard from "../components/DatasetLeaderboard";
import { api, fmtPct } from "../api/client";
import EvaluationReport from "../components/EvaluationReport";
import PublicDataStatus from "../components/PublicDataStatus";
import { usePublicData } from "../hooks/use-public-data";
import type { LeaderboardEntry } from "../types/dto";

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
const DETAIL_METRICS = ["L1", "L2", "L3", "retrieval_hit"] as const;

const metricLabel = (m: MetricKey) => METRICS.find((x) => x.key === m)?.label ?? "";

function metricOf(e: LeaderboardEntry, m: MetricKey): number | null {
  if (m === "overall" || m === "retrieval_hit") return e[m] ?? null;
  return e.by_difficulty[m] ?? null;
}

const displayScore = (value: number | null) => value === null ? "—" : fmtPct(value);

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
  const [search] = useSearchParams();
  const dataset = search.get("dataset");
  return dataset ? <DatasetLeaderboard key={dataset} dataset={dataset} /> : <OverallLeaderboard />;
}

function OverallLeaderboard() {
  const { data: lb, failed, refresh } = usePublicData(api.leaderboard);
  const [search] = useSearchParams();
  const { hash } = useLocation();
  const navigate = useNavigate();
  const view: View = search.get("view") === "matrix" ? "matrix" : "detail";
  const metric = METRICS.find(({ key }) => key === search.get("metric"))?.key ?? "overall";
  const type = TYPES.find(({ key }) => key === search.get("type"))?.key ?? "all";
  const query = search.get("q") ?? "";
  const evaluation = search.get("evaluation");
  const extraMetrics = DETAIL_METRICS.filter((key) => key !== metric);

  function updateFilter(name: string, value?: string) {
    const next = new URLSearchParams(search);
    if (value) next.set(name, value);
    else next.delete(name);
    navigate({ search: next.toString(), hash }, { replace: true });
  }

  useEffect(() => {
    const checkVisible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    const timer = window.setInterval(checkVisible, 30_000);
    window.addEventListener("focus", checkVisible);
    document.addEventListener("visibilitychange", checkVisible);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", checkVisible);
      document.removeEventListener("visibilitychange", checkVisible);
    };
  }, [refresh]);

  const entries = useMemo(() => {
    if (!lb) return [];
    const terms = query.trim().toLowerCase().split(/\s+/);
    let rank = 0;
    let previous: number | null = null;
    return [...lb.entries]
      .sort((a, b) => (metricOf(b, metric) ?? -1) - (metricOf(a, metric) ?? -1))
      .map((entry, index) => {
        const score = metricOf(entry, metric);
        if (score !== previous) rank = index + 1;
        previous = score;
        return { entry, score, rank: score === null ? null : rank };
      })
      .filter(({ entry }) => {
        if (type !== "all" && entry.type !== type) return false;
        const text = `${entry.model} ${entry.harness} ${entry.id} ${entry.config}`.toLowerCase();
        return terms.every((term) => text.includes(term));
      });
  }, [lb, metric, type, query]);

  const matrix = useMemo(() => {
    if (view !== "matrix" || !entries.length) return null;
    const harnesses = [...new Set(entries.map(({ entry }) => entry.harness))];
    const models = [...new Set(entries.map(({ entry }) => entry.model))];
    const map = new Map(entries.map(({ entry }) => [`${entry.model}||${entry.harness}`, entry]));
    return { harnesses, models, map };
  }, [entries, view]);

  return (
    <>
      <header className="hero browse-hero leaderboard-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">评测集 {lb?.evalset_version ?? "…"}</span>
            {lb?.updated_at && <span className="badge">数据更新于{" "}
              <time dateTime={lb.updated_at} title={lb.updated_at}>{lb.updated_at.slice(0, 10)}</time></span>}
          </div>
          <h1>
            <span className="grad">排行榜</span><span className="leaderboard-dimensions">Model × Harness × KB</span>
          </h1>
          <p className="sub">查看 Demo950 全量 30 题评测中已公开的成绩。</p>
          <div className="lb-links">
            <Link className="chip" to="/evalsets">查看题型与示例</Link>
          </div>
        </div>
      </header>

      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          <div className="lb-toolbar">
            <div className="lb-search">
              <label>查找组合<input type="search" value={query} maxLength={120} placeholder="输入模型或 Harness"
                onChange={(event) => updateFilter("q", event.target.value)} /></label>
              {query && <button type="button" className="chip" onClick={() => updateFilter("q")}>清除搜索</button>}
            </div>
            <div className="filter-groups">
              <div className="filter-group">
                <span className="filter-label">视图</span>
                <div className="filter-row">
                  <button className={`chip${view === "detail" ? " on" : ""}`} aria-pressed={view === "detail"} onClick={() => updateFilter("view")}>
                    组合明细
                  </button>
                  <button className={`chip${view === "matrix" ? " on" : ""}`} aria-pressed={view === "matrix"} onClick={() => updateFilter("view", "matrix")}>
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
                      aria-pressed={metric === m.key}
                      onClick={() => updateFilter("metric", m.key === "overall" ? undefined : m.key)}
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
                      aria-pressed={type === t.key}
                      onClick={() => updateFilter("type", t.key === "all" ? undefined : t.key)}
                    >
                      {t.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </div>

          <div className="lb-results">
            {(!lb || failed) && <PublicDataStatus label="榜单" failed={failed} retry={refresh} />}
            {lb && <p className="lb-count" role="status">{entries.length} / {lb.entries.length} 个组合 · 按{metricLabel(metric)}排序</p>}
            {lb && !entries.length && <p className="lb-empty">没有匹配的组合。可清除搜索或切换提交类型。</p>}
            {lb && view === "detail" && (
              <div className="table-wrap lb-detail-table" data-testid="lb-detail">
                <table>
                  <thead>
                    <tr>
                      <th scope="col">排名</th><th scope="col">Model × Harness</th><th scope="col" className="lb-extra">类型</th>
                      <th scope="col" aria-sort="descending">{metricLabel(metric)}</th>
                      {extraMetrics.map((key) => (
                        <th scope="col" className="lb-extra" key={key}>{key === "retrieval_hit" ? "检索命中" : key}</th>
                      ))}
                      <th scope="col" className="lb-extra">日期</th>
                    </tr>
                  </thead>
                  <tbody>
                    {entries.map(({ entry: e, rank, score }) => {
                      return (
                        <tr key={e.id}>
                          <td className="rank-no">{rank ?? "—"}</td>
                          <td>
                            <div className="sys-name">
                              {e.model} <span className="sys-sub">×</span> {e.harness}
                            </div>
                            <div className="sys-sub lb-extra">{e.config || e.id}</div>
                            {e.type === "baseline" && <small className="lb-mobile-label">官方基线</small>}
                          </td>
                          <td className="lb-extra"><TypeBadge e={e} /></td>
                          <td className="num-cell">
                            {displayScore(score)}
                            {score !== null && <div className="score-bar" aria-hidden="true"><i style={{ width: `${score * 100}%` }} /></div>}
                          </td>
                          {extraMetrics.map((key) => (
                            <td className="num-cell lb-extra" key={key}>{displayScore(metricOf(e, key))}</td>
                          ))}
                          <td className="num-cell lb-extra">{e.date}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {matrix && (
                <>
                  <div className="table-wrap" data-testid="lb-matrix" role="region" aria-label="组合矩阵" tabIndex={0}>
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
                                <td key={m} className={`matrix-cell ${cellClass(v)}`}>{displayScore(v)}</td>
                              );
                            })}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  <p className="lb-note">单元格显示{metricLabel(metric)}。— 表示该组合或指标暂无数据。</p>
                </>
            )}
          </div>

          <details className="lb-method">
            <summary>评分口径与刷新频率</summary>
            <p>通过率按确定性规则计算，检索命中表示检索到了证据块。— 表示指标暂无数据。审核结果按冻结数据集版本查看。</p>
            <p>榜单在页面可见时每 30 秒检查更新。</p>
          </details>

          {evaluation && <EvaluationReport key={evaluation} initialEvaluation={evaluation} />}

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
