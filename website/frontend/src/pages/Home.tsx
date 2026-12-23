import { Link } from "react-router-dom";
import { api } from "../api/client";
import DatasetPipeline from "../components/DatasetPipeline";
import PublicDataStatus from "../components/PublicDataStatus";
import SectionHead from "../components/SectionHead";
import { useRequest } from "../hooks/use-request";

export default function Home() {
  const { data: lb, failed: boardFailed, refresh: refreshBoard } = useRequest(api.leaderboard);

  const bestScore = lb?.entries.length ? Math.max(...lb.entries.map((entry) => entry.overall)) : null;

  return (
    <>
      <header className="hero home-hero">
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">评测集 {lb?.evalset_version ?? "Demo950"}</span>
          </div>
          <h1>
            Agent 评测基准<br />
            <span className="grad">Model × Harness</span>
          </h1>
          <p className="sub">在自己的环境中运行 Agent，提交答卷或产物，由平台独立评分。在同一版本的评测集上，比较不同模型与执行框架的通过率、答卷覆盖率和耗时。</p>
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
              <div className="num">2</div>
              <div className="lab">评测维度（模型与执行框架）</div>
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
            desc="KB-Bench 用同一组任务评测模型与执行框架的组合。你可以从 30 道 Demo950 选择题开始，也可以选择其他已发布的评测集，提交答卷并查看逐题结果。"
          />
          <div className="grid-4">
            <div className="card">
              <h3>Model × Harness 双维</h3>
              <p>固定模型、切换执行框架，或固定框架、切换模型，比较每次变化对成绩的影响。</p>
            </div>
            <div className="card">
              <h3>固定评测范围</h3>
              <p>每个计划记录评测集版本、题目范围和重复次数，便于复核两次评测的条件。</p>
            </div>
            <div className="card">
              <h3>逐题查看结果</h3>
              <p>报告同时展示通过率和答卷覆盖率。遇到失败的任务，可以查看原因和可用的执行记录。</p>
            </div>
            <div className="card">
              <h3>按版本比较成绩</h3>
              <p>排行榜展示已审核的成绩。选择评测集版本和评测条件，查看同组的模型与框架组合。</p>
            </div>
          </div>
        </div>
      </section>

      <section className="section dataset-pipeline" id="dataset-pipeline">
        <div className="wrap">
          <SectionHead
            kicker="Pipeline · 数据构造方案"
            title="评测题是怎么构造出来的"
            desc="下面以合成题为例，展示如何从原始资料提取事实、生成候选题，并逐步验证题目与答案。Demo950 则选自已有的产品与训推题库。"
          />
          <DatasetPipeline />
        </div>
      </section>

    </>
  );
}
