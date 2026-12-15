import { useCallback, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getDatasetCatalog, getDatasetOverview, type DatasetOverview, type DatasetVersionSummary } from "../api/datasets";
import CodeBlock from "../components/CodeBlock";
import PublicDataStatus from "../components/PublicDataStatus";
import { usePublicData } from "../hooks/use-public-data";
import "./Evalsets.css";

const FORMAT_LABELS: Record<string, string> = {
  single: "单选", multi: "多选", boolean: "判断", short_answer: "简答",
  numeric: "数值", structured: "结构化", set: "集合",
};
const TYPE_LABELS: Record<string, string> = { fact: "事实", lookup: "查找", calculation: "计算", ...FORMAT_LABELS };
const SCHEMA_FIELDS = [
  ["id", "题目 ID"], ["question", "题干"], ["difficulty", "难度"], ["question_type", "题型或考察点"],
  ["format", "作答格式"], ["options", "选择题选项"], ["output_schema", "结构化作答约束"],
];
const SOURCES = [
  { id: "all", label: "全部" },
  { id: "custom", label: "自建" },
  { id: "benchmark", label: "公开基准" },
] as const;
type Source = (typeof SOURCES)[number]["id"];

function matchesSource(dataset: DatasetVersionSummary, source: Source) {
  // AIME25 was registered before the catalog supported attribution.
  const external = Boolean(dataset.attribution) || dataset.dataset_id === "aime25@2025";
  return source === "all" || source === (external ? "benchmark" : "custom");
}

function Example({ task }: { task: DatasetOverview["examples"][number] }) {
  const options = Array.isArray(task.options) ? task.options :
    Object.entries(task.options ?? {}).map(([label, text]) => ({ label, text }));
  return (
    <article className="card dataset-example">
      <div className="example-meta">
        <span className={`pill ${task.difficulty.toLowerCase()}`}>{task.difficulty}</span>
        <span className="pill t">{FORMAT_LABELS[task.format] ?? task.format}</span>
        <code>{task.id}</code>
      </div>
      <h3>{task.question}</h3>
      {!!options.length && <ul>{options.map(({ label, text }) => (
        <li key={label}><b>{label}</b><span>{text}</span></li>
      ))}</ul>}
    </article>
  );
}

function DatasetDetails({ id }: { id: string }) {
  const load = useCallback(() => getDatasetOverview(id), [id]);
  const { data, failed, refresh } = usePublicData(load);
  const [level, setLevel] = useState("");

  if (!data) return <PublicDataStatus label="版本详情" failed={failed} retry={refresh} />;

  const { dataset, distribution, examples } = data;
  const levels = [...new Set(examples.map(({ difficulty }) => difficulty))];
  const visibleExamples = level ? examples.filter(({ difficulty }) => difficulty === level) : examples;
  const sample = examples[0];

  return (
    <div className="dataset-detail">
      {dataset.attribution && <p className="dataset-attribution">
        <a href={dataset.attribution.source_url}>{dataset.attribution.credit}</a>
        {" · "}<a href={dataset.attribution.license_url}>{dataset.attribution.license}</a>
        {" · "}{dataset.attribution.changes}
      </p>}

      <section aria-labelledby="dataset-distribution-title">
        <h2 id="dataset-distribution-title">难度 × 题型</h2>
        <div className="table-wrap">
          <table aria-labelledby="dataset-distribution-title">
            <thead><tr><th scope="col">难度</th><th scope="col">题型</th><th scope="col" className="num-cell">题量</th></tr></thead>
            <tbody>{distribution.map(({ difficulty, question_type, count }) => (
              <tr key={`${difficulty}:${question_type}`}>
                <th scope="row"><span className={`pill ${difficulty.toLowerCase()}`}>{difficulty}</span></th>
                <td>{TYPE_LABELS[question_type] ?? question_type}</td><td className="num-cell">{count}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      </section>

      <section aria-labelledby="dataset-examples-title">
        <h2 id="dataset-examples-title">示例题</h2>
        <div className="filter-row" role="group" aria-label="示例题难度">
          {["", ...levels].map((value) => (
            <button key={value} type="button" className={`chip${level === value ? " on" : ""}`}
              aria-pressed={level === value} onClick={() => setLevel(value)}>{value || "全部"}</button>
          ))}
        </div>
        <div className="dataset-examples">
          {visibleExamples.map((task) => <Example key={task.id} task={task} />)}
        </div>
      </section>

      {sample && <section id="evalset-schema" className="evalset-schema" aria-labelledby="dataset-schema-title">
        <h2 id="dataset-schema-title">评测项 Schema</h2>
        <div className="schema-grid">
          <div className="table-wrap schema-fields">
            <table>
              <thead><tr><th scope="col">字段</th><th scope="col">说明</th></tr></thead>
              <tbody>{SCHEMA_FIELDS.map(([field, description]) => (
                <tr key={field}><th scope="row"><code>{field}</code></th><td>{description}</td></tr>
              ))}</tbody>
            </table>
          </div>
          <CodeBlock title="evalset.jsonl · 下载格式示例" code={JSON.stringify(sample, null, 2)}
            copyText={JSON.stringify(sample)} copyLabel="复制 JSONL" />
        </div>
      </section>}
    </div>
  );
}

export default function Evalsets() {
  const { data: catalog, failed, refresh } = usePublicData(getDatasetCatalog);
  const [search, setSearch] = useSearchParams();
  const [filter, setFilter] = useState("");
  const source = SOURCES.find(({ id }) => search.get("source") === id)?.id ?? "all";
  const candidates = catalog?.filter((item) => matchesSource(item, source));
  const selected = search.get("dataset") ?? candidates?.[0]?.dataset_id;
  const query = filter.trim().toLowerCase();
  const versions = candidates?.filter(({ dataset_id }) => dataset_id.toLowerCase().includes(query));

  function changeSource(next: Source) {
    if (next === source) return;
    const params = new URLSearchParams(search);
    if (next === "all") params.delete("source");
    else params.set("source", next);
    const current = catalog?.find((item) => item.dataset_id === selected);
    if (current && matchesSource(current, next)) params.set("dataset", current.dataset_id);
    else params.delete("dataset");
    setFilter("");
    setSearch(params);
  }

  return (
    <main className="dataset-page">
      <header className="hero browse-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">{catalog ? `${catalog.length} 个公开版本` : "公开评测集"}</span>
          </div>
          <h1><span className="grad">评测集与示例</span></h1>
          <p className="sub">按来源浏览题集，下载题目后请使用同一版本提交评测。</p>
          <div className="lb-links">
            <Link className="chip" to="/submit">查看提交指南</Link>
          </div>
        </div>
      </header>
      <section className="section dataset-content">
        <div className="wrap">
          {!catalog && <PublicDataStatus label="评测集数据" failed={failed} retry={refresh} />}
          {!!catalog?.length && (
            <div className="lb-toolbar">
              <div className="lb-search">
                <label>查找评测集<input type="search" value={filter} placeholder="输入评测集或版本"
                  onChange={(event) => setFilter(event.target.value)} /></label>
                {filter && <button type="button" className="chip" onClick={() => setFilter("")}>清除搜索</button>}
              </div>
              <div className="filter-groups">
                <div className="filter-group">
                  <span className="filter-label">来源</span>
                  <div className="filter-row" role="group" aria-label="评测集来源">
                    {SOURCES.map(({ id, label }) => (
                      <button key={id} type="button" className={`chip${id === source ? " on" : ""}`}
                        aria-pressed={id === source} onClick={() => changeSource(id)}>{label}</button>
                    ))}
                  </div>
                </div>
                <div className="filter-group">
                  <span className="filter-label">版本</span>
                  <nav className="filter-row dataset-versions" aria-label="公开评测集版本">
                    {versions?.map(({ dataset_id }) => {
                      const [track, version] = dataset_id.split("@");
                      const current = dataset_id === selected;
                      const params = new URLSearchParams(search);
                      params.set("dataset", dataset_id);
                      return (
                        <Link key={dataset_id} className={`chip${current ? " on" : ""}`}
                          to={`?${params}`} aria-current={current ? "page" : undefined}>
                          <span>{track}</span>{version && version !== track && <small>{version}</small>}
                        </Link>
                      );
                    })}
                    {versions?.length === 0 && <p className="lb-empty" role="status">没有匹配的公开版本。</p>}
                  </nav>
                </div>
              </div>
              {selected && candidates?.some((item) => item.dataset_id === selected && item.submission_kind === "artifact") && (
                <Link className="board-report-link" to={`/leaderboard?dataset=${encodeURIComponent(selected)}`}>
                  查看该版本榜单
                </Link>
              )}
            </div>
          )}
          {catalog && selected && <DatasetDetails key={selected} id={selected} />}
          {catalog?.length === 0 && !selected && <p className="lb-empty">暂无公开评测集。</p>}
        </div>
      </section>
    </main>
  );
}
