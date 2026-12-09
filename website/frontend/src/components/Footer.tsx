import { Link } from "react-router-dom";

export default function Footer() {
  return (
    <footer>
      <div className="wrap">
        <div className="foot-bottom">
          <span>© 2026 KB-Bench · 基于知识原子合成评测集，Model × Harness 双维上榜</span>
          <span>
            <Link to="/">首页</Link> · <Link to="/evalsets">评测集与示例</Link> ·{" "}
            <Link to="/leaderboard">排行榜</Link> · <Link to="/playground">体验场</Link> ·{" "}
            <Link to="/submit">提交评测</Link> · <Link to="/faq">常见问题</Link> ·{" "}
            <Link to="/changelog">更新日志</Link>
          </span>
        </div>
      </div>
    </footer>
  );
}
