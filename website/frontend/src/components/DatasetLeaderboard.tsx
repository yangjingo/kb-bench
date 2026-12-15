import { useCallback, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { getPublicBoardEntries, getPublicBoards } from "../api/evaluation";
import { usePublicData } from "../hooks/use-public-data";
import PublicDataStatus from "./PublicDataStatus";

function Entries({ board }: { board: string }) {
  const [cursors, setCursors] = useState([""]);
  const cursor = cursors.at(-1) ?? "";
  const load = useCallback(() => getPublicBoardEntries(board, cursor), [board, cursor]);
  const { data, failed, refresh } = usePublicData(load);
  if (!data || failed) return <PublicDataStatus label="榜单成绩" failed={failed} retry={refresh} />;
  const next = data.next_cursor;

  return (
    <>
      <div className="table-wrap lb-detail-table">
        <table aria-label="已审核成绩">
          <thead><tr><th scope="col">排名</th><th scope="col">Model × Harness</th><th scope="col">通过率</th></tr></thead>
          <tbody>{data.items.map((entry) => (
            <tr key={entry.submission_id}>
              <td>{entry.rank}</td>
              <td className="sys-name">{entry.model} × {entry.harness}</td>
              <td>{entry.summary.overall}%</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      {(cursor || next) && <div className="lb-links">
        <button className="chip" type="button" disabled={!cursor}
          onClick={() => setCursors((pages) => pages.slice(0, -1))}>上一页</button>
        <button className="chip" type="button" disabled={!next}
          onClick={() => next && setCursors((pages) => [...pages, next])}>下一页</button>
      </div>}
    </>
  );
}

export default function DatasetLeaderboard({ dataset }: { dataset: string }) {
  const load = useCallback(() => getPublicBoards(dataset), [dataset]);
  const { data, failed, refresh } = usePublicData(load);
  const [params, setParams] = useSearchParams();
  const selected = data?.items.find(({ board_id }) => board_id === params.get("board")) ?? data?.items[0];

  return (
    <>
      <header className="hero browse-hero">
        <div className="wrap">
          <div className="hero-badges"><span className="badge hl">{dataset}</span></div>
          <h1><span className="grad">排行榜</span></h1>
          <p className="sub">查看该版本通过审核的外部评测成绩。</p>
          <div className="lb-links">
            <Link className="chip" to={`/evalsets?dataset=${encodeURIComponent(dataset)}`}>查看题型与示例</Link>
            <Link className="chip" to="/leaderboard">查看总榜</Link>
          </div>
        </div>
      </header>
      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          {(!data || failed) && <PublicDataStatus label="榜单" failed={failed} retry={refresh} />}
          {data?.items.length === 0 && <p className="lb-empty">该版本暂无公开成绩。</p>}
          {data && data.items.length > 1 && <div className="lb-toolbar">
            <div className="filter-row" role="group" aria-label="评测分组">
              {data.items.map(({ board_id, partition }) => (
                <button className={`chip${selected?.board_id === board_id ? " on" : ""}`} type="button" key={board_id}
                  aria-pressed={selected?.board_id === board_id}
                  onClick={() => setParams({ dataset, board: board_id })}>{partition} · {board_id.slice(6, 14)}</button>
              ))}
            </div>
          </div>}
          {selected && <Entries key={selected.board_id} board={selected.board_id} />}
        </div>
      </section>
    </>
  );
}
