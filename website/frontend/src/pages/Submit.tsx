import { Link, Navigate, useSearchParams } from "react-router-dom";
import CodeBlock, { CopyButton } from "../components/CodeBlock";

declare const __KB_CLI_WHEEL__: string;

const config = `schema_version: agent_config/v2
model:
  name: MODEL_NAME
  provider: PROVIDER
  snapshot: MODEL_ID
harness:
  name: HARNESS_NAME
  revision: HARNESS_VERSION
  adapter: subprocess`;
const result = '{"task_id":"TASK_ID","repeat_index":1,"execution_attempt":1,"status":"completed","output":{"answer":"OPTION_ID","citations":[]}}';
const agentGuide = "/KB-BENCH-SUBMIT.md";
const wheelDownload = __KB_CLI_WHEEL__ ? `/downloads/${__KB_CLI_WHEEL__}` : undefined;
const CLI = 'uvx --from "WHEEL_URL" python -m bench_cli.cli';
const sections = [
  { id: "submission-agent", label: "交给 Agent" },
  { id: "submission-data", label: "下载数据与创建计划" },
  { id: "submission-bundle", label: "打包与提交" },
  { id: "submission-progress", label: "查看评分进度" },
  { id: "submission-errors", label: "排查失败" },
];
export default function Submit() {
  const [search] = useSearchParams();
  const evaluation = search.get("evaluation");

  if (evaluation) {
    return <Navigate to={`/leaderboard?evaluation=${encodeURIComponent(evaluation)}#evaluation-report`} replace />;
  }

  const site = window.location.origin;
  const agentPrompt = [
    `请先确认 KB-Bench 评测网址和令牌，再帮我执行评测并提交。\n当前评测站点 KB_SITE_API=${site}`,
    "1. 若网址不可达或与已有配置不同，先问我正确的根网址。检查运行环境中的 KB_API_TOKEN。缺少令牌或不确定签发站点时，请我向管理员确认并在环境中配置好再继续。不要在聊天中索取或显示令牌。",
    [
      "2. 设置 KB_SITE_API，在新目录下载并阅读指南，再下载 CLI。下载不带令牌。若网址有变，两个链接都使用确认后的站点。",
      `指南 ${site}${agentGuide}`,
      wheelDownload ? `工具 ${site}${wheelDownload}` : "当前站点未提供 CLI wheel。请我向管理员获取对应的 wheel 文件后再继续。",
    ].join("\n"),
    "3. 先查当前会话实际使用的 Harness 名称和版本、模型 ID 和供应商。不要默认使用 Pi，也不要猜测。按指南运行 doctor 和 list，把探测结果、待补信息、运行方式、评测集和 Profile 一起列给我确认。",
    "4. 等我确认后再创建计划。核对一致后逐题执行、提交并查分，有差异先暂停。保留证据和失败记录，汇报 plan_id、submission_id、分数、覆盖率和审核状态。",
  ].join("\n\n");

  return (
    <main className="submission">
      <header className="hero">
        <div className="wrap">
          <h1>提交<span className="grad">评测</span></h1>
          <p className="sub">把指令粘贴到当前 Harness。Agent 会先核对版本和模型，等你确认后再评测、提交和查分。</p>
          <div className="hero-ctas">
            <CopyButton className="btn btn-primary" text={agentPrompt} label="复制给 Agent" />
            <Link className="btn btn-ghost" to="/evalsets">浏览评测集</Link>
          </div>
        </div>
      </header>
      <div className="wrap submission-layout">
        <nav className="submission-contents" aria-label="评测提交流程">
          <ol>
            {sections.map(({ id, label }) => <li key={id}><a href={`#${id}`}>{label}</a></li>)}
          </ol>
        </nav>
        <div className="submission-guide">
          <section id="submission-agent" aria-labelledby="submission-agent-title" tabIndex={-1}>
            <h2 id="submission-agent-title">交给 Agent 执行</h2>
            <p>向管理员确认<strong>评测网址</strong>（<code>KB_SITE_API</code>），将该站点签发的<strong>令牌</strong>（<code>KB_API_TOKEN</code>）配置到 Harness 运行环境。下方指令已带上当前网址，直接复制即可，无需填写令牌或上传附件。</p>
            <CodeBlock title="KB-Bench 评测指令" code={agentPrompt} copyLabel="复制指令" />
            <div className="submission-downloads">
              <a className="btn btn-ghost" href={agentGuide} download>下载 KB-BENCH-SUBMIT.md</a>
              {wheelDownload && <a className="btn btn-ghost" href={wheelDownload} download>下载 CLI wheel</a>}
            </div>
          </section>

          <section id="submission-data" aria-labelledby="submission-data-title" tabIndex={-1}>
            <h2 id="submission-data-title">下载冻结数据并创建计划</h2>
            <p>在运行环境中设置 <code>KB_SITE_API</code> 和 <code>KB_API_TOKEN</code>，将 <code>WHEEL_URL</code> 替换为 wheel 地址或路径。从 <code>list</code> 返回的 <code>combinations</code> 中选择 <code>DATASET_ID</code> 和 <code>PROFILE</code>。公开数据集无需单独申请授权，下载文件只含作答输入。</p>
            <CodeBlock title="发现并下载数据" code={`${CLI} list
${CLI} download -d DATASET_ID --dir ./dataset`} />
            <h3>使用当前 Harness 作答</h3>
            <p>先从当前会话核对 Harness 名称、实际版本、供应商和模型 ID，向用户确认后填写 <code>agent.yaml</code>。用 <code>--plan-file</code> 保存冻结计划，按 <code>expected_trials</code> 核对题目和轮次。</p>
            <CodeBlock title="agent.yaml" code={config} />
            <CodeBlock title="创建外部答卷计划" code={`${CLI} eval -c agent.yaml -d DATASET_ID --profile PROFILE --plan-file plan.json`} />
            <details>
              <summary>使用本机 Pi 自动运行并提交</summary>
              <p>仅选择 Pi 时，确认精确模型 ID、供应商、OpenAI 兼容网关和实际 Pi 版本。通过环境配置 <code>VERIFY_LM_BASE_URL</code> 和 <code>VERIFY_LM_API_KEY</code>。核对 <code>evaluation_target</code> 和运行配置与确认结果一致后，再加 <code>--execute</code> 执行。</p>
              <CodeBlock title="本地执行和查分" code={`${CLI} init-agent --model "MODEL_ID" --provider "PROVIDER" --gateway-url "GATEWAY_URL"
${CLI} eval -d DATASET_ID --profile PROFILE
${CLI} eval -d DATASET_ID --profile PROFILE --execute --out-dir ./bundle`} />
            </details>
          </section>

          <section id="submission-bundle" aria-labelledby="submission-bundle-title" tabIndex={-1}>
            <h2 id="submission-bundle-title">组织逐题结果并提交</h2>
            <p>按冻结的题目 ID 和轮次填写 UTF-8 的 <code>results.jsonl</code>，每个 Trial 一行。将示例中的 ID 和答案替换为真实记录，保留失败 Trial。用生成的 <code>trials</code> 核对计划的 <code>expected_trials</code>。</p>
            <CodeBlock title="results.jsonl · 选择题单行示例" code={result} />
            <p><code>bundle</code> 把外部答卷整理成证据目录。<code>eval --bundle</code> 读取目录中的计划 ID 并校验，执行提交时自动打包为 ZIP。对同一份证据可直接重试原提交。</p>
            <CodeBlock title="生成证据目录" code={`${CLI} bundle results.jsonl --plan plan.json --out-dir ./bundle`} />
            <details>
              <summary>附上执行轨迹</summary>
              <p>本地 Pi 自动记录实际输入和可见回复。外部运行器用 CLI 生成模板，填入实测时间、步骤和输入输出后随答卷打包。</p>
              <CodeBlock title="Trace 模板与打包" code={`${CLI} bundle --trace-template trace.jsonl
${CLI} bundle results.jsonl --plan plan.json --out-dir ./bundle --traces trace.jsonl`} />
            </details>
            <CodeBlock title="校验和提交" code={`${CLI} eval --bundle ./bundle
${CLI} eval --bundle ./bundle --execute`} />
          </section>

          <section id="submission-progress" aria-labelledby="submission-progress-title" tabIndex={-1}>
            <h2 id="submission-progress-title">查看进度并确认成功</h2>
            <p>用提交返回的 <code>data.submission_id</code> 替换 <code>SUBMISSION_ID</code>。直接查询返回当前状态，<code>--wait</code> 会等待评分完成。</p>
            <CodeBlock title="查询提交" code={`${CLI} submission SUBMISSION_ID --wait
${CLI} submission SUBMISSION_ID --format md`} />
            <dl className="submission-stages">
              <div className="card"><dt>已受理</dt><dd><code>pending</code> 表示排队，<code>scoring</code> 表示评分中。</dd></div>
              <div className="card"><dt>已评分</dt><dd><code>status: scored</code> 且有 <code>assessment_set_id</code>。用 <code>summary.coverage</code> 核对覆盖率。</dd></div>
              <div className="card"><dt>审核通过</dt><dd><code>review_status</code> 为 <code>verified</code>，且 <code>reviewed_set_id</code> 与 <code>assessment_set_id</code> 一致。</dd></div>
            </dl>
            <p>托管任务也可以用 Evaluation ID 调用 <code>submission</code>。用 <code>--section</code> 聚焦状态、评分或审核。</p>
            <Link className="btn btn-ghost" to="/leaderboard">查看排行榜</Link>
          </section>

          <section id="submission-errors" aria-labelledby="submission-errors-title" tabIndex={-1}>
            <h2 id="submission-errors-title">排查失败</h2>
            <p>脚本读取 <code>ok</code>、<code>error.code</code>、<code>error.message</code> 和 <code>error.retryable</code>。如有 <code>hint</code> 或 <code>details</code>，其中会说明修复动作、问题行号或可继续查询的 ID。</p>
            <dl className="submission-status">
              <div><dt>令牌错误</dt><dd><code>INVALID_TOKEN</code> 或 <code>INSUFFICIENT_SCOPE</code>。检查服务地址和令牌权限。</dd></div>
              <div><dt>提交次数用尽</dt><dd><code>SUBMISSION_TOKEN_LIMIT_REACHED</code>。联系管理员为同一评测身份签发新令牌。</dd></div>
              <div><dt>证据错误</dt><dd><code>INVALID_TRIALS</code> 查看 <code>details.issues</code> 的行号。摘要不符时用 <code>bundle</code> 重新生成清单。</dd></div>
              <div><dt>等待超时</dt><dd><code>WAIT_TIMEOUT</code> 时用返回的提交 ID 继续查询。<code>SCORING_FAILED</code> 时将提交 ID 交给管理员排查。</dd></div>
            </dl>
          </section>
        </div>
      </div>
    </main>
  );
}
