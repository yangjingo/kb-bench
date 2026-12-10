import { api } from "../api/client";
import PublicDataStatus from "../components/PublicDataStatus";
import { usePublicData } from "../hooks/use-public-data";

export default function Changelog() {
  const { data, failed, refresh } = usePublicData(api.changelog);

  return (
    <>
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">Changelog</span>
            <span className="badge">评测集版本语义化：v0.x 自动合成 · 人工抽检升 minor · 新知识源升 major</span>
          </div>
          <h1 style={{ fontSize: 40 }}>更新日志</h1>
        </div>
      </header>
      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          {!data && <PublicDataStatus label="更新日志" failed={failed} retry={refresh} />}
          {data && <div className="timeline">
            {(data?.entries ?? []).map((c, i) => {
              const isPlan = c.date === "未发布";
              return (
                <div key={i} className={`tl-entry${isPlan ? " plan" : ""}`}>
                  <div className="tl-date">
                    {c.date} · {c.tag.toUpperCase()}
                  </div>
                  <h4>{c.title}</h4>
                  <ul>
                    {c.items.map((it, j) => (
                      <li key={j}>{it}</li>
                    ))}
                  </ul>
                </div>
              );
            })}
          </div>}
        </div>
      </section>
    </>
  );
}
