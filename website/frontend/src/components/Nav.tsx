import { useEffect, useRef, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";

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
  const { pathname } = useLocation();
  const toggle = useRef<HTMLButtonElement>(null);
  const [expanded, setExpanded] = useState(false);
  useEffect(() => { setExpanded(false); }, [pathname]);

  return (
    <nav className="nav" aria-label="主导航" onKeyDown={(event) => {
      if (event.key === "Escape" && expanded) {
        setExpanded(false);
        toggle.current?.focus();
      }
    }}>
      <div className="wrap nav-inner">
        <NavLink className="logo" to="/">
          <b>KB</b>
          <span className="dot">·</span>
          <span className="bench">Bench</span>
        </NavLink>
        <button ref={toggle} type="button" className="btn btn-ghost nav-toggle"
          aria-expanded={expanded} aria-controls="site-menu" onClick={() => setExpanded(!expanded)}>
          {expanded ? "关闭菜单" : "菜单"}
        </button>
        <div className="nav-menu" id="site-menu" data-expanded={expanded}>
          <div className="nav-links">
            {LINKS.map(({ to, label }) => (
              <NavLink key={to} to={to} end={to === "/"} onClick={() => setExpanded(false)}
                className={({ isActive }) => (isActive ? "active" : "")}>
                {label}
              </NavLink>
            ))}
          </div>
          <div className="nav-admin">
            <NavLink className="btn btn-ghost" to="/admin" onClick={() => setExpanded(false)}>登录</NavLink>
          </div>
        </div>
      </div>
    </nav>
  );
}
