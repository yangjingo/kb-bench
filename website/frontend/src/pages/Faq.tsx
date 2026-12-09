import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { FaqData } from "../types/dto";

export default function Faq() {
  const [data, setData] = useState<FaqData | null>(null);
  const [open, setOpen] = useState<Set<number>>(new Set());

  useEffect(() => {
    api.faq().then(setData).catch(console.error);
  }, []);

  const toggle = (i: number) => {
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(i)) next.delete(i);
      else next.add(i);
      return next;
    });
  };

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
          {(data?.faqs ?? []).map((f, i) => (
            <div key={i} className={`faq-item${open.has(i) ? " open" : ""}`}>
              <button className="faq-q" onClick={() => toggle(i)}>
                {f.q}
                <span className="ind">+</span>
              </button>
              <div className="faq-a">{f.a}</div>
            </div>
          ))}
        </div>
      </section>
    </>
  );
}
