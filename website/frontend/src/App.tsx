import { lazy, Suspense, useEffect } from "react";
import { BrowserRouter, Route, Routes, useLocation } from "react-router-dom";
import Footer from "./components/Footer";
import Nav from "./components/Nav"; // 关键交互组件不懒加载：路由切换时导航保持稳定

const Home = lazy(() => import("./pages/Home"));
const Evalsets = lazy(() => import("./pages/Evalsets"));
const Leaderboard = lazy(() => import("./pages/Leaderboard"));
const Playground = lazy(() => import("./pages/Playground"));
const Submit = lazy(() => import("./pages/Submit"));
const Faq = lazy(() => import("./pages/Faq"));
const Changelog = lazy(() => import("./pages/Changelog"));

function ScrollToTop() {
  const { pathname } = useLocation();
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [pathname]);
  return null;
}

export default function App() {
  return (
    <BrowserRouter>
      <ScrollToTop />
      <Nav />
      {/* Suspense 只包页面区：导航/页脚在 chunk 加载期间保持稳定渲染 */}
      <Suspense
        fallback={
          <div className="wrap" style={{ padding: 40, color: "var(--muted)", fontSize: 14 }}>
            加载中…
          </div>
        }
      >
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/evalsets" element={<Evalsets />} />
          <Route path="/leaderboard" element={<Leaderboard />} />
          <Route path="/playground" element={<Playground />} />
          <Route path="/submit" element={<Submit />} />
          <Route path="/faq" element={<Faq />} />
          <Route path="/changelog" element={<Changelog />} />
        </Routes>
      </Suspense>
      <Footer />
    </BrowserRouter>
  );
}
