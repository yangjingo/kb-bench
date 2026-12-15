import { Link } from "react-router-dom";
import { api } from "../api/client";
import DatasetPipeline from "../components/DatasetPipeline";
import PublicDataStatus from "../components/PublicDataStatus";
import SectionHead from "../components/SectionHead";
import { usePublicData } from "../hooks/use-public-data";

export default function Home() {
  const { data: lb, failed: boardFailed, refresh: refreshBoard } = usePublicData(api.leaderboard);

  const bestScore = lb?.entries.length ? Math.max(...lb.entries.map((entry) => entry.overall)) : null;

  return (
    <>
      <header className="hero home-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">评测集 {lb?.evalset_version ?? "Demo950"}</span>
          </div>
          <h1>
            知识库评测基准<br />
            <span className="grad">Model × Harness × KB</span>
          </h1>
          <p className="sub">在同一冻结知识库下，比较模型与检索框架的查询、作答和证据命中表现。</p>
          <div className="hero-ctas">
            <Link className="btn btn-primary" to="/leaderboard">查看排行榜</Link>
            <Link className="btn btn-ghost" to="/evalsets">浏览评测集</Link>
            <Link className="btn btn-ghost" to="/submit">提交评测</Link>
          </div>
          <div className="stats">
            <div className="stat">
              <div className="num">30</div>
              <div className="lab">站点托管 Demo 题数（950 基础知识选择题）</div>
            </div>
            <div className="stat">
              <div className="num">3</div>
              <div className="lab">评测维度：Model × Harness × 知识域</div>
            </div>
            <div className="stat">
              <div className="num">{lb ? lb.entries.length : "—"}</div>
              <div className="lab">Demo950 历史榜公开成绩</div>
            </div>
            <div className="stat">
              <div className="num">
                {bestScore !== null ? <>{(bestScore * 100).toFixed(1)}<small>%</small></> : "—"}
              </div>
              <div className="lab">Demo950 历史榜最高通过率</div>
            </div>
          </div>
          {boardFailed && <PublicDataStatus label="榜单摘要" failed retry={refreshBoard} />}
        </div>
      </header>

      <section className="section" id="about">
        <div className="wrap">
          <SectionHead
            kicker="项目介绍"
            title="KB-Bench 是什么"
            desc="KB-Bench（kb-bench-kit）是一个知识库评测工具集：以智算组网白皮书、950 产品训推题库等真实资料为知识源，按评测线构建中文知识评测集（knowledge 线由白皮书原子化合成出题；basic 线对存量题库做筛选质检）。站点托管 950 基础知识选择题 Demo；再通过统一 BaseKB 接入层与可插拔评测 Harness，对任意「模型 × 检索框架」组合执行可复现的自动化评测——回答「换了个模型 / 换了个框架，到底有没有变好」。"
          />
          <div className="grid-4">
            <div className="card">
              <h3>Model × Harness 双维</h3>
              <p>同一模型换框架定位检索瓶颈；同一框架换模型定位模型差距。榜单提供组合明细与矩阵总览两种视图。</p>
            </div>
            <div className="card">
              <h3>真实可溯源</h3>
              <p>每题强制绑定章节 + 逐字证据 + 知识原子 ID，manifest 含 sha256，答案 100% 可回溯到知识库原文。</p>
            </div>
            <div className="card">
              <h3>反幻觉质检</h3>
              <p>证据锚定 → 跨厂商盲答比对 → 逐 claim 裁判 → 确定性校验 → 分层人审。1750 候选筛至终版，全链路 MLflow 留痕。</p>
            </div>
            <div className="card">
              <h3>领域可扩展</h3>
              <p>统一 BaseKB 接入协议：新知识域 = 新语料 + 新原子层，评测集、Harness、榜单全部即插即用。</p>
            </div>
          </div>
        </div>
      </section>

      <section className="section dataset-pipeline" id="dataset-pipeline">
        <div className="wrap">
          <SectionHead
            kicker="Pipeline · 数据构造方案"
            title="评测题是怎么构造出来的"
            desc="评测题不人工编写：先从知识源原子化提取，再由 DSPy + MLflow 管线按五种策略合成候选，经反幻觉质检漏斗逐层筛选，全程留痕可追溯。"
          />
          <DatasetPipeline />
        </div>
      </section>

    </>
  );
}
