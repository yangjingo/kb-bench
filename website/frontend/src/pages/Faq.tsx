import { api } from "../api/client";
import PublicDataStatus from "../components/PublicDataStatus";
import { usePublicData } from "../hooks/use-public-data";

export default function Faq() {
  const { data, failed, refresh } = usePublicData(api.faq);

  return (
    <>
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">常见问题</span>
            <span className="badge">评测什么 / 怎么接入 / 数据可信度</span>
          </div>
          <h1 style={{ fontSize: 40 }}>常见问题</h1>
        </div>
      </header>
      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          {!data && <PublicDataStatus label="常见问题" failed={failed} retry={refresh} />}
          {(data?.faqs ?? []).map((f, i) => (
            <details key={i} className="faq-item">
              <summary className="faq-q">
                {f.q}
                <span className="ind" aria-hidden="true">+</span>
              </summary>
              <div className="faq-a">{f.a}</div>
            </details>
          ))}
        </div>
      </section>
    </>
  );
}
