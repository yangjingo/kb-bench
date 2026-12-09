import { useEffect, useState } from "react";
import CodeBlock from "../components/CodeBlock";
import SectionHead from "../components/SectionHead";
import { api, fmtPct } from "../api/client";
import type { MlflowRuns } from "../types/dto";

const INFO = `# 数据集基本信息：版本 / 题数 / 难度×策略×题型分布 / manifest sha256
kb-bench info                        # 默认 knowledge 线最新冻结版
kb-bench info -d basic@v1.0          # 或指定 track@version

# 自动读取 git remote → codehub 地址与下载命令
kb-bench download --repo ssh://git@kwe-g.codehub.huawei.com:2222/y00842095/kb-bench-kit.git`;

const RUN_KB = `# 评测线②：KB 端到端 QA（被测 = 知识库自身）
kb-bench run -a kb-qa --kb weknora --limit 20

# 评测线①：内置 DSPy 基线 × 本地 KB 检索
kb-bench run -a agentic-rag --kb local --top-k 3 --max-steps 3`;

const RUN_HARNESS = `# Agent Harness CLI × 模型（claude-code / opencode / pi / dsh）
kb-bench run -a claude-code -m deepseek-v4-pro --kb none --limit 5
kb-bench run -a opencode   -m deepseek-v4-pro --kb weknora

# 断点续跑 / 全量重跑
kb-bench run --use-cache outputs/<job-name>
kb-bench run --use-cache outputs/<job-name> --no-resume`;

const RUN_OUTPUT = `outputs/<track-version-agent-kb-model-时间戳>/
├── config.json          # 全量运行配置（三轴 + 选择器，可复现）
├── results.jsonl        # 逐题结果（上榜提交物）
└── baseline_report.md   # 总体 × 难度 × 策略 × 题型矩阵报告`;

const VALIDATE = `# 校验通过才会放行提交；失败会打印行号与原因
kb-bench validate outputs/<job>/results.jsonl -d demo950@demo950`;

const RESULT_FMT = `{"id": "c1-l1-001", "pass": true,  "retrieval_hit": true,
 "difficulty": "L1", "question_type": "fact"}
{"id": "c1-l1-002", "pass": false, "difficulty": "L1"}

# 必填：id（全文件唯一）· pass（布尔；兼容 metrics.pass 嵌套）
# 可选：retrieval_hit / difficulty / question_type；其余字段忽略
# 汇总指标不上传 —— overall / by_difficulty 等由服务端按逐题结果重算`;

const SUBMIT = `# 提交 → pending 待核实（榜单可见，带 ⏳ 未核实徽标）
kb-bench submit outputs/<job>/results.jsonl \\
  --model deepseek-v4-pro --harness DSH \\
  -d demo950@demo950 --api http://<site> \\
  --config-desc "headless" --note "首轮全量"

# 预览 payload（含评测集 sha256 快照，不发送）
kb-bench submit ... --dry-run`;

const REVIEW = `# 管理员：查看待核实列表（pending | verified | rejected | all）
kb-bench admin list --api http://<site>

# 核实放行 → 徽标消失，进入正式榜单
kb-bench admin review <model__harness> verify --api http://<site>

# 拒绝 → 从榜单移除，记录保留可追溯
kb-bench admin review <model__harness> reject --api http://<site>`;

const UPLOAD_Q = `# 数据集管理员：原始题目导入体验场题库（merge 按 id 合并）
kb-bench upload-questions -d demo950@demo950 --api http://<site>`;

const FLOW = [
  { no: "STEP 1", title: "获取评测集", cmd: "kb-bench info / download" },
  { no: "STEP 2", title: "跑评测", cmd: "kb-bench run -a … --kb … -m …" },
  { no: "STEP 3", title: "校验格式", cmd: "kb-bench validate …" },
  { no: "STEP 4", title: "提交 ⏳ 待核实", cmd: "kb-bench submit …" },
  { no: "STEP 5", title: "核实 ✓ 转正", cmd: "kb-bench admin review … verify" },
];

const AGENT_SKILL = `# SKILL 指令包随仓库分发 —— codehub 地址：
ssh://git@kwe-g.codehub.huawei.com:2222/y00842095/kb-bench-kit.git

# clone 后把下面文件喂给 Agent（Codex / Claude 等），即获得完整评测流程指令：
docs/skill/kb-bench-cli/SKILL.md

# 内容：何时使用 / 前置条件 / 三轴命令 / 工作流 / 结果解读 / 排错 / 扩展指南`;

const AGENT_CLI = `# 标准安装（有 PyPI）
uv pip install -e .
kb-bench --help

# 内网无 PyPI：仓库根启动器（免安装，PYTHONPATH 指向 src）
.\\kb-bench.cmd list`;

export default function Submit() {
  const [mf, setMf] = useState<MlflowRuns | null>(null);

  useEffect(() => {
    api.mlflowRuns(20).then(setMf).catch(console.error);
  }, []);

  return (
    <>
      <header className="hero" style={{ padding: "64px 0 40px" }}>
        <div className="wrap">
          <div className="hero-badges">
            <span className="badge hl">Submission</span>
            <span className="badge">kb-bench CLI · pending → verified 审核流</span>
            <span className="badge">服务端重算指标 · sha256 一致性</span>
          </div>
          <h1 style={{ fontSize: 40 }}>
            提交你的 <span className="grad">Model × Harness × KB</span> 组合
          </h1>
          <p className="sub">
            四步上榜：获取评测集 → 跑评测（kb-bench run 或任意框架）→ 校验 → 提交。提交即刻以
            「⏳ 未核实」徽标上榜，管理员核实后转正——每一条榜单记录都可追溯、可复现。
          </p>
          <div className="flow">
            {FLOW.map((s, i) => (
              <div key={s.no} style={{ display: "contents" }}>
                {i > 0 && <div className="flow-arrow">→</div>}
                <div className={`flow-node${i === FLOW.length - 1 ? " fn-final" : ""}`}>
                  <div className="fn-no">{s.no}</div>
                  <div className="fn-title">{s.title}</div>
                  <div className="fn-cmd">{s.cmd}</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </header>

      <section className="section" id="mlflow">
        <div className="wrap">
          <SectionHead
            kicker="MLflow"
            title="提交运行记录（每次提交 = 一次 run）"
            desc="在线裁判（确定性 judge）对每个 Q/ANS 的判决与全部指标按 run 留档，artifact qa_judge.json 逐题可查。UI 本地启动：mlflow ui --backend-store-uri sqlite:///mlflow.db --port 8500。"
          />
          <p style={{ marginBottom: 14 }}>
            <a className="btn btn-primary" href={mf?.ui_url} target="_blank" rel="noreferrer">
              打开 MLflow UI ↗
            </a>
          </p>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Run</th><th>Model</th><th>Harness</th><th>评测集</th><th>Overall</th><th>通过/题数</th><th>状态</th><th>详情</th></tr>
              </thead>
              <tbody>
                {(mf?.runs ?? []).map((r) => (
                  <tr key={r.run_id}>
                    <td><code style={{ fontSize: 12 }}>{r.name}</code></td>
                    <td>{r.model}</td>
                    <td>{r.harness}</td>
                    <td>{r.evalset_version}</td>
                    <td className="num-cell">{fmtPct(r.overall ?? 0)}</td>
                    <td className="num-cell">{r.n_pass ?? "—"} / {r.n_items}</td>
                    <td><span className="pill s">{r.status}</span></td>
                    <td><a href={r.ui_url} target="_blank" rel="noreferrer">查看 run ↗</a></td>
                  </tr>
                ))}
                {(mf?.runs ?? []).length === 0 && (
                  <tr><td colSpan={8} style={{ color: "var(--muted)" }}>
                    暂无 run —— 完成一次提交后，这里会出现对应的 MLflow run。
                  </td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      <section className="section" style={{ paddingTop: 20 }}>
        <div className="wrap">
          <SectionHead kicker="Agent Quickstart" title="Agent 如何获取 SKILL 与 CLI" />
          <div className="two-col" style={{ marginBottom: 36 }}>
            <CodeBlock title="① SKILL · 完整评测流程指令包" code={AGENT_SKILL} />
            <CodeBlock title="② CLI · 安装与验证" code={AGENT_CLI} />
          </div>
          <div className="steps">
            <div className="step">
              <div className="step-no">1</div>
              <div className="content">
                <h3>获取评测集</h3>
                <p>
                  当前推荐 <b>demo950</b>（30 题选择题 Demo，题目-选项-答案-证据齐备）。
                  <code>info</code> 一条命令给出版本、题数分布与 codehub 地址，<code>download</code> 直接拉仓库。
                </p>
                <CodeBlock title="数据集信息与下载" code={INFO} />
              </div>
            </div>

            <div className="step">
              <div className="step-no">2</div>
              <div className="content">
                <h3>跑评测：kb-bench run（或任意框架）</h3>
                <p>
                  一个评测循环 × 三轴正交配置：<b>Agent</b>（执行器）× <b>KB</b>（知识源）× <b>Model</b>（模型）。
                  CLI 未安装的 harness 诚实降级 API 直连模式，不冒充真实 CLI 计分。
                </p>
                <div className="two-col">
                  <CodeBlock title="内置执行器 × KB" code={RUN_KB} />
                  <CodeBlock title="Agent Harness CLI × 模型" code={RUN_HARNESS} />
                </div>
                <p style={{ marginTop: 14 }}>
                  每次运行生成独立 job 目录，结果逐题落盘、支持断点续跑：
                </p>
                <CodeBlock title="产出结构" code={RUN_OUTPUT} />
              </div>
            </div>

            <div className="step">
              <div className="step-no">3</div>
              <div className="content">
                <h3>校验结果格式</h3>
                <p>
                  榜单只认<b>逐题结果</b>，汇总指标由服务端重算（不信任客户端合计，防刷分）。先本地校验再提交：
                </p>
                <div className="two-col">
                  <CodeBlock title="validate" code={VALIDATE} />
                  <CodeBlock title="results.jsonl · 单行格式" code={RESULT_FMT} />
                </div>
              </div>
            </div>

            <div className="step">
              <div className="step-no">4</div>
              <div className="content">
                <h3>提交上榜（⏳ 未核实 → 管理员转正）</h3>
                <p>
                  提交即刻上榜、带「⏳ 未核实」徽标；管理员核实后徽标消失、进入正式榜单。
                  同组合重复提交覆盖更新并重置回待核实——已核实数据不能绕过审核。
                </p>
                <div className="two-col">
                  <CodeBlock title="提交" code={SUBMIT} />
                  <div className="card" style={{ alignSelf: "start" }}>
                    <h3 style={{ marginTop: 0 }}>榜单展示规则</h3>
                    <p><span className="pill ok">已校验</span> verified · 正常参与排名</p>
                    <p><span className="pill pending">⏳ 未核实</span> pending · 展示但分数仅供参考</p>
                    <p><span className="pill l3">rejected</span> 不外显，记录保留可追溯</p>
                    <p style={{ marginTop: 12, fontSize: 13, color: "var(--dim)" }}>
                      鉴权：Header <code>X-Api-Token</code>（管理员设定 KB_API_TOKEN 并分发；CLI 用
                      --token 或同名环境变量）。提交前先 validate，失败会给出行号与原因。
                    </p>
                  </div>
                </div>
              </div>
            </div>

            <div className="step">
              <div className="step-no">5</div>
              <div className="content">
                <h3>管理员核实</h3>
                <p>核对评测集版本（sha256）、题量完整性与分数合理性后放行；拒绝则保留记录不外显。</p>
                <CodeBlock title="管理员命令" code={REVIEW} />
              </div>
            </div>

            <div className="step" style={{ borderStyle: "dashed", marginTop: 18 }}>
              <div className="step-no" style={{ borderStyle: "dashed", color: "var(--dim)", background: "none" }}>+</div>
              <div className="content">
                <h3>附加 · 原始题目导入体验场</h3>
                <p>
                  数据集管理员可把冻结评测集导入网站体验场题库（playground 可选题），merge 模式按 id
                  合并、可重复执行：
                </p>
                <CodeBlock title="upload-questions" code={UPLOAD_Q} />
              </div>
            </div>
          </div>
        </div>
      </section>

    </>
  );
}
