import { useCallback, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getPublicBoardEntries, getPublicBoards } from "../api/evaluation";
import { useRequest } from "../hooks/use-request";
import CursorPager, { usePages } from "./CursorPager";
import PublicDataStatus from "./PublicDataStatus";

export const DEMO = "demo950@demo950";

export function BoardLayout({ dataset, version, updated, showGroups, children }: {
  dataset?: string; version?: string; updated?: string; showGroups?: boolean; children: ReactNode;
}) {
  const id = encodeURIComponent(dataset || DEMO);
  return (
    <>
      <header className="hero browse-hero leaderboard-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">评测集 {dataset ?? version ?? "…"}</span>
            {updated && <span className="badge">数据更新于{" "}
              <time dateTime={updated} title={updated}>{updated.slice(0, 10)}</time></span>}
          </div>
          <h1><span className="grad">排行榜</span><span className="leaderboard-dimensions">Model × Harness</span></h1>
          <p className="sub">{dataset ? "仅展示该版本已审核的全量评测成绩。不同评测条件分组排名。"
            : "Demo950 历史榜按 30 题的总体通过率排名。"}</p>
          <div className="lb-links">
            <Link className="chip" to={`/evalsets?dataset=${id}`}>查看题型与示例</Link>
            {showGroups && <Link className="chip" to={`?dataset=${id}`}>查看 Demo950 分组榜</Link>}
            {dataset === DEMO && <Link className="chip" to="/leaderboard">查看 Demo950 历史榜</Link>}
          </div>
        </div>
      </header>
      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">{children}</div>
      </section>
    </>
  );
}

function Entries({ board }: { board: string }) {
  const pages = usePages(useCallback((cursor: string) => getPublicBoardEntries(board, cursor), [board]));
  const { data, loading, failed, refresh } = pages;
  if (!data || loading || failed) return <PublicDataStatus label="榜单成绩" failed={failed} retry={refresh} />;

  return (
    <>
      <div className="table-wrap lb-detail-table" data-testid="lb-detail">
        <table aria-label="已审核成绩">
          <thead><tr><th scope="col">排名</th><th scope="col">Model × Harness</th><th scope="col" aria-sort="descending">总体通过率</th></tr></thead>
          <tbody>{data.items.map((entry) => (
            <tr key={entry.submission_id}>
              <td className="rank-no">{entry.rank}</td>
              <td className="sys-name">{entry.model} × {entry.harness}</td>
              <td className="num-cell">{entry.summary.overall}%</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <CursorPager layout="board" navigation={pages.navigation} />
    </>
  );
}

export default function DatasetLeaderboard({ dataset, selector }: { dataset: string; selector: ReactNode }) {
  const load = useCallback(() => getPublicBoards(dataset), [dataset]);
  const { data, failed, refresh } = useRequest(load);
  const [params, setParams] = useSearchParams();
  const selected = data?.items.find(({ board_id }) => board_id === params.get("board")) ?? data?.items[0];

  return (
    <BoardLayout dataset={dataset}>
      <div className="lb-toolbar">
        <div className="filter-groups">
          {selector}
          {data && data.items.length > 1 && <div className="filter-group">
            <span className="filter-label">分组</span>
            <div className="filter-row lb-datasets" role="group" aria-label="评测分组">
              {data.items.map(({ board_id, partition, environment_protocol }) => (
                <button className={`chip${selected?.board_id === board_id ? " on" : ""}`} type="button" key={board_id}
                  aria-pressed={selected?.board_id === board_id} title={partition}
                  onClick={() => setParams({ dataset, board: board_id })}>
                  {environment_protocol || partition} · {board_id.slice(6, 14)}
                </button>
              ))}
            </div>
          </div>}
        </div>
      </div>
      {(!data || failed) && <PublicDataStatus label="榜单" failed={failed} retry={refresh} />}
      {data?.items.length === 0 && <p className="lb-empty" role="status">该版本暂无公开成绩。</p>}
      {selected?.environment_protocol === "external" && (
        <p className="sub">外部提交的模型和 Harness 由参评者声明，平台核验答卷或产物。</p>
      )}
      {selected && <Entries key={selected.board_id} board={selected.board_id} />}
    </BoardLayout>
  );
}
