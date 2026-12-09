import { useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { api } from "../api/client";

const LINKS = [
  { to: "/", label: "首页" },
  { to: "/evalsets", label: "评测集与示例" },
  { to: "/leaderboard", label: "排行榜" },
  { to: "/playground", label: "体验场" },
  { to: "/submit", label: "提交评测" },
  { to: "/faq", label: "常见问题" },
  { to: "/changelog", label: "更新日志" },
];

export default function Nav() {
  const [mlflowUrl, setMlflowUrl] = useState<string>("");

  useEffect(() => {
    api.mlflowInfo().then((info) => setMlflowUrl(info.ui_url)).catch(() => {});
  }, []);

  return (
    <nav className="nav">
      <div className="wrap nav-inner">
        <NavLink className="logo" to="/">
          <b>KB</b>
          <span className="dot">·</span>
          <span className="bench">Bench</span>
        </NavLink>
        <div className="nav-links">
          {LINKS.map((l) => (
            <NavLink
              key={l.to}
              to={l.to}
              end={l.to === "/"}
              className={({ isActive }) => (isActive ? "active" : "")}
            >
              {l.label}
            </NavLink>
          ))}
        </div>
        <a
          className="btn btn-ghost"
          href={mlflowUrl || undefined}
          target="_blank"
          rel="noreferrer"
          title="MLflow UI：每次在线提交 = 一次 run（含 Q/ANS 与裁判判决）"
          style={{ opacity: mlflowUrl ? 1 : 0.5, marginRight: 12 }}
        >
          MLflow ↗
        </a>
        <NavLink className="btn btn-primary nav-cta" to="/submit">
          提交评测
        </NavLink>
      </div>
    </nav>
  );
}
