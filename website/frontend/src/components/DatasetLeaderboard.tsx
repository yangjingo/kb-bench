import { useCallback, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getPublicBoardEntries, getPublicBoards } from "../api/evaluation";
import { usePublicData } from "../hooks/use-public-data";
import PublicDataStatus from "./PublicDataStatus";

function Entries({ board }: { board: string }) {
  const [cursors, setCursors] = useState([""]);
  const cursor = cursors.at(-1) ?? "";
  return <EntryPage key={cursor} board={board} cursor={cursor}
    previous={() => setCursors((pages) => pages.slice(0, -1))}
    advance={(next) => setCursors((pages) => [...pages, next])} />;
}

function EntryPage({ board, cursor, previous, advance }: {
  board: string; cursor: string; previous: () => void; advance: (next: string) => void;
}) {
  const load = useCallback(() => getPublicBoardEntries(board, cursor), [board, cursor]);
  const { data, failed, refresh } = usePublicData(load);
  if (!data || failed) return <PublicDataStatus label="榜单成绩" failed={failed} retry={refresh} />;
  const next = data.next_cursor;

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
      {(cursor || next) && <div className="lb-links">
        <button className="chip" type="button" disabled={!cursor}
          onClick={previous}>上一页</button>
        <button className="chip" type="button" disabled={!next}
          onClick={() => next && advance(next)}>下一页</button>
      </div>}
    </>
  );
}

export default function DatasetLeaderboard({ dataset, selector }: { dataset: string; selector: ReactNode }) {
  const load = useCallback(() => getPublicBoards(dataset), [dataset]);
  const { data, failed, refresh } = usePublicData(load);
  const [params, setParams] = useSearchParams();
  const selected = data?.items.find(({ board_id }) => board_id === params.get("board")) ?? data?.items[0];

  return (
    <>
      <header className="hero browse-hero leaderboard-hero">
        <div className="wrap">
          <div className="hero-badges"><span className="badge hl">评测集 {dataset}</span></div>
          <h1><span className="grad">排行榜</span><span className="leaderboard-dimensions">Model × Harness × KB</span></h1>
          <p className="sub">仅展示该版本已审核的全量评测成绩。不同评测条件分组排名。</p>
          <div className="lb-links">
            <Link className="chip" to={`/evalsets?dataset=${encodeURIComponent(dataset)}`}>查看题型与示例</Link>
            {dataset === "demo950@demo950" && <Link className="chip" to="/leaderboard">查看 Demo950 历史榜</Link>}
          </div>
        </div>
      </header>
      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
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
          {selected && <Entries key={selected.board_id} board={selected.board_id} />}
        </div>
      </section>
    </>
  );
}
