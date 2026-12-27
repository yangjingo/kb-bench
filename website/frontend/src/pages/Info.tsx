import { api } from "../api/client";
import PublicDataStatus from "../components/PublicDataStatus";
import { useRequest } from "../hooks/use-request";
import type { Changelog, FaqData } from "../types/dto";

const pages = {
  faq: { title: "常见问题", badge: "常见问题", detail: "评测什么 / 怎么接入 / 数据可信度" },
  changelog: { title: "更新日志", badge: "Changelog", detail: "评测集版本语义化：v0.x 自动合成 · 人工抽检升 minor · 新知识源升 major" },
};

export default function Info({ page }: { page: keyof typeof pages }) {
  const { title, badge, detail } = pages[page];
  const { data, failed, refresh } = useRequest<FaqData | Changelog>(api[page]);
  return (
    <>
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">{badge}</span>
            <span className="badge">{detail}</span>
          </div>
          <h1 style={{ fontSize: 40 }}>{title}</h1>
        </div>
      </header>
      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          {!data && <PublicDataStatus label={title} failed={failed} retry={refresh} />}
          {data && "faqs" in data && (data.faqs ?? []).map(({ q, a }, i) => (
            <details key={i} className="faq-item">
              <summary className="faq-q">{q}<span className="ind" aria-hidden="true">+</span></summary>
              <div className="faq-a">{a}</div>
            </details>
          ))}
          {data && "entries" in data && <div className="timeline">
            {(data.entries ?? []).map(({ date, tag, title, items }, i) => (
              <div key={i} className={date === "未发布" ? "tl-entry plan" : "tl-entry"}>
                <div className="tl-date">{date} · {tag.toUpperCase()}</div>
                <h4>{title}</h4>
                <ul>{items.map((text, j) => <li key={j}>{text}</li>)}</ul>
              </div>
            ))}
          </div>}
        </div>
      </section>
    </>
  );
}
