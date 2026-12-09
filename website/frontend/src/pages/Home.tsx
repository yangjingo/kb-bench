import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, fmtPct } from "../api/client";
import SectionHead from "../components/SectionHead";
import type { Evalsets, Leaderboard } from "../types/dto";

const PIPELINE = [
  { no: "STEP 1", h: "知识源接入", p: "白皮书 / 题库 / 领域语料" },
  { no: "STEP 2", h: "知识原子化", p: "verbatim + SHA1 锚定" },
  { no: "STEP 3", h: "问题合成 C1~C5", p: "五种策略 × 10 倍候选" },
  { no: "STEP 4", h: "反幻觉质检", p: "六层防线漏斗筛选" },
  { no: "STEP 5", h: "Model × Harness 评测", p: "矩阵化报告上榜" },
];

const STATUS_PILL: Record<string, string> = {
  frozen: "frozen",
  importing: "importing",
  reserved: "reserved",
};
const STATUS_LABEL: Record<string, string> = {
  frozen: "已冻结",
  importing: "导入中",
  reserved: "预留",
};

export default function Home() {
  const [es, setEs] = useState<Evalsets | null>(null);
  const [lb, setLb] = useState<Leaderboard | null>(null);

  useEffect(() => {
    api.evalsets().then(setEs).catch(console.error);
    api.leaderboard().then(setLb).catch(console.error);
  }, []);

  const baseline = lb?.entries.find((e) => e.type === "baseline");

  return (
    <>
      <header className="hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">Model × Harness 双维评测</span>
            <span className="badge">KB 多知识域 · 即插即用</span>
            <span className="badge">反幻觉六层质检</span>
            <span className="badge">评测集版本冻结 · sha256</span>
            <span className="badge">多知识域可扩展</span>
          </div>
          <h1>
            知识库问答的
            <br />
            系统化评测基准：<span className="grad">Model × Harness × KB</span>
          </h1>
          <p className="sub">
            从知识原子出发，经反幻觉质检构建中文知识检索评测集；同一冻结知识库（KB）下，比较不同「被测模型 ×
            检索框架」组合的检索、事实与计算表现——让每一次上榜都可追溯、可复现。
          </p>
          <div className="hero-ctas">
            <Link className="btn btn-primary" to="/evalsets">浏览评测集</Link>
            <Link className="btn btn-ghost" to="/leaderboard">查看排行榜</Link>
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
              <div className="lab">已登记 Model × Harness 组合</div>
            </div>
            <div className="stat">
              <div className="num">
                {baseline ? (baseline.overall * 100).toFixed(0) : "94"}
                <small>%</small>
              </div>
              <div className="lab">官方基线通过率（AgenticRAG · 真实入版）</div>
            </div>
          </div>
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

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead
            kicker="Pipeline · 数据构造方案"
            title="评测题是怎么构造出来的"
            desc="评测题不人工编写：先从知识源原子化提取，再由 DSPy + MLflow 管线按五种策略合成候选，经反幻觉质检漏斗逐层筛选，全程留痕可追溯。"
          />
          <div className="pipeline">
            {PIPELINE.map((s, i) => (
              <div key={s.no} className={`pipe-step${i === PIPELINE.length - 1 ? " accent" : ""}`}>
                <span className="no">{s.no}</span>
                <h4>{s.h}</h4>
                <p>{s.p}</p>
                <span className="arrow">→</span>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead
            kicker="Knowledge Domains"
            title="知识域总览"
            desc="不局限于单一领域：评测集按知识域组织，每个域独立冻结版本，均可被任意 Model × Harness 组合评测。"
          />
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>知识域</th><th>状态</th><th>题量</th><th>知识原子</th><th>说明</th></tr>
              </thead>
              <tbody>
                {(es?.knowledge_domains ?? []).map((d) => (
                  <tr key={d.id}>
                    <td>
                      <b>{d.name}</b>
                      <div className="sys-sub">{d.version}</div>
                    </td>
                    <td>
                      <span className={`pill ${STATUS_PILL[d.status] ?? "reserved"}`}>
                        {STATUS_LABEL[d.status] ?? d.status}
                      </span>
                    </td>
                    <td className="num-cell">{d.questions || "—"}</td>
                    <td className="num-cell">{d.atoms || "—"}</td>
                    <td style={{ color: "var(--muted)", fontSize: 13 }}>{d.note}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="lb-note">完整子域 × 难度 × 题型分布与示例题 → <Link to="/evalsets">评测集与示例页</Link></p>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead kicker="Get Started" title="三步开始评测" />
          <div className="grid-3">
            <div className="card">
              <h3>选择评测集版本</h3>
                  <p>从站点 Demo 开始（demo950 · 30 题选择题 · sha256 校验），题目 schema、证据与阈值完全公开。</p>
              <p style={{ marginTop: 10 }}><Link to="/evalsets">查看评测集 →</Link></p>
            </div>
            <div className="card">
              <h3>配置 Model × Harness</h3>
              <p>内置 AgenticRAG / Naive RAG / WeKnora，或实现 BaseKB 协议接入自定义框架；模型端点走 .env 配置。</p>
              <p style={{ marginTop: 10 }}><Link to="/submit">接入方式 →</Link></p>
            </div>
            <div className="card">
              <h3>运行并上榜</h3>
              <p>Harness 自动跑完 5 题型 × 3 难度 × 5 子域，输出矩阵化报告；结果校验后进入排行榜。</p>
              <p style={{ marginTop: 10 }}><Link to="/leaderboard">查看榜单 →</Link></p>
            </div>
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 0 }}>
        <div className="wrap">
          <SectionHead
            kicker="Architecture"
            title="数据同步与服务架构（已上线）"
            desc="kb-bench 提交 → pending 待核实 → 管理员核实放行 → 服务端重算聚合 → REST API（ETag 条件响应）→ 前端 30s 条件轮询在线刷新，全链路无需重新部署。"
          />
          <div className="card" style={{ padding: 12 }}>
            <img
              src="/arch-sync.svg?v=2"
              alt="KB-Bench 数据同步与服务架构图：评测执行、提交与核实、数据服务、前端在线刷新四区，全链路已上线；pending 带未核实徽标，rejected 不外显"
              style={{ width: "100%", height: "auto", display: "block" }}
            />
          </div>
          <p className="lb-note">排行榜页的 30s 条件轮询（ETag/304）即基于此架构 · 详见 <Link to="/leaderboard">排行榜</Link> 与 <Link to="/submit">提交评测</Link></p>
        </div>
      </section>
    </>
  );
}
