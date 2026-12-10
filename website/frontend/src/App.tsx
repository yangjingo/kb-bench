import { lazy, Suspense, useEffect } from "react";
import { BrowserRouter, Route, Routes, useLocation } from "react-router-dom";
import Footer from "./components/Footer";
import Nav from "./components/Nav"; // 关键交互组件不懒加载：路由切换时导航保持稳定
import { AuthProvider } from "./components/AuthProvider";
import { api } from "./api/client";
import Home from "./pages/Home";

const Evalsets = lazy(() => {
  void api.evalsets().catch(() => {});
  return import("./pages/Evalsets");
});
const Leaderboard = lazy(() => {
  void api.leaderboard().catch(() => {});
  return import("./pages/Leaderboard");
});
const Playground = lazy(() => import("./pages/Playground"));
const Submit = lazy(() => import("./pages/Submit"));
const Faq = lazy(() => import("./pages/Faq"));
const Changelog = lazy(() => import("./pages/Changelog"));
const Admin = lazy(() => import("./pages/Admin"));

function RouteScroll() {
  const { pathname, hash } = useLocation();
  useEffect(() => {
    const frame = window.requestAnimationFrame(() => {
      if (hash) document.getElementById(hash.slice(1))?.scrollIntoView({ block: "start" });
      else window.scrollTo(0, 0);
    });
    return () => window.cancelAnimationFrame(frame);
  }, [pathname, hash]);
  return null;
}

export default function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <Nav />
        <Suspense fallback={<div className="wrap section" role="status">加载中…</div>}>
          <Routes>
            <Route path="/" element={<Home />} />
            <Route path="/evalsets" element={<Evalsets />} />
            <Route path="/leaderboard" element={<Leaderboard />} />
            <Route path="/playground" element={<Playground />} />
            <Route path="/submit" element={<Submit />} />
            <Route path="/faq" element={<Faq />} />
            <Route path="/changelog" element={<Changelog />} />
            <Route path="/admin" element={<Admin />} />
          </Routes>
          <RouteScroll />
        </Suspense>
        <Footer />
      </AuthProvider>
    </BrowserRouter>
  );
}
