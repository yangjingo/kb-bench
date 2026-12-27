import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { EvaluationAuthError, getEvaluationReport, getEvaluationTrace, type EvaluationReport as Report, type EvaluationTrace } from "../api/evaluation";
import { useAuth } from "./AuthProvider";

type FailedTrial = NonNullable<Report["failed_trials"]>[number];
const displayCount = 20;
const statuses: Record<string, string> = { queued: "排队中", running: "执行中", cancel_requested: "正在取消",
  retrying: "等待重试", manual_review: "裁判待人工处理",
  completed: "已完成", failed: "失败", cancelled: "已取消", pending: "等待评分", scoring: "评分中",
  scored: "已评分", not_applicable: "无需评分", timeout: "超时", infra_error: "运行故障",
  invalid_output: "输出格式错误", budget_exceeded: "超出预算", trace_pending: "待导出",
  trace_failed: "导出失败，等待重试", exported: "已导出" };
const reasons: Record<string, string> = { WRONG_ANSWER: "答案不匹配", INVALID_FORMAT: "输出格式错误",
  MISSING: "缺少答卷", INFRA_ERROR: "运行故障", TIMEOUT: "超时", BUDGET_EXCEEDED: "超出预算",
  VERIFIER_ERROR: "评分器故障", CANCELLED: "已取消", INVALID_OUTPUT: "输出格式错误",
  RESPONSE_RECEIVED: "收到模型响应" };
const spans: Record<string, string> = { model_request: "模型请求", retrieval: "检索", skill_load: "技能加载", tool_call: "工具调用" };
const statusLabel = (value: string) => statuses[value] ?? value;

function EvidenceCount({ metric }: { metric: NonNullable<Report["summary"]>["citation"] }) {
  return metric?.rate == null ? <>未知</> : <>{metric.hits} / {metric.observed}<small>覆盖 {metric.observed} / {metric.expected}</small></>;
}

function ReportStats({ report }: { report: Report }) {
  const summary = report.summary;
  const model = report.model_resolution;
  const p95 = report.resources?.latency_ms.p95;
  return (
    <>
      <p><span className="pill s">评测 {statusLabel(report.status)}</span>{" "}
        <span className="pill s">{statusLabel(report.scoring_status)}</span>{" "}
        {model && <span className="evaluation-report-model">{model.snapshot ?? model.requested} · {model.mode === "fixed" ? "固定快照" : "滚动别名"}</span>}
      </p>
      <dl className="evaluation-report-stats">
        <div><dt>通过率</dt><dd>{summary ? <>{summary.overall.toFixed(1)}%<small>{summary.passed} / {summary.total} 个 Trial</small></> : "—"}</dd></div>
        <div><dt>答卷覆盖</dt><dd>{summary ? `${summary.coverage.submitted} / ${summary.coverage.expected}` : `计划 ${report.expected_trials} 个 Trial`}</dd></div>
        <div><dt>引用命中</dt><dd><EvidenceCount metric={summary?.citation} /></dd></div>
        <div><dt>p95 延迟</dt><dd>{p95 == null ? "—" : `${p95} ms`}</dd></div>
      </dl>
    </>
  );
}

function TraceAttempts({ trace }: { trace: EvaluationTrace }) {
  return (
    <div className="evaluation-report-trace" aria-live="polite">
      <h4>{trace.task_id} · 第 {trace.repeat_index} 轮</h4>
      {trace.attempts.length === 0 && <p role="status">尚无执行记录。</p>}
      <ol>
        {trace.attempts.map((attempt) => (
          <li key={attempt.execution_attempt}>
            <div><strong>第 {attempt.execution_attempt} 次执行</strong>{" · "}{statusLabel(attempt.status)}</div>
            {attempt.reason_code && <code>{reasons[attempt.reason_code] ?? attempt.reason_code}</code>}
            {attempt.spans?.length ? <ul>{attempt.spans.map((span, index) => (
              <li key={`${span.kind}-${index}`}>{spans[span.kind] ?? span.kind}
                {span.duration_ms != null && ` · ${span.duration_ms} ms`}</li>
            ))}</ul> : null}
            {attempt.model_observation?.response_model && <p>响应模型 <code>{attempt.model_observation.response_model}</code></p>}
            {attempt.trace && (
              <dl className="evaluation-report-refs">
                <dt>导出状态</dt><dd>{statusLabel(attempt.trace.status)}</dd>
                {attempt.trace.mlflow_run_id && <><dt>MLflow Run</dt><dd><code>{attempt.trace.mlflow_run_id}</code></dd></>}
                {attempt.trace.mlflow_trace_id && <><dt>MLflow Trace</dt><dd><code>{attempt.trace.mlflow_trace_id}</code></dd></>}
              </dl>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}

type Access = { evaluation: string; token: string; request: number };

export default function EvaluationReport({ initialEvaluation }: { initialEvaluation: string }) {
  const { user } = useAuth();
  const identity = JSON.stringify([user?.tenant, user?.username]);
  return <ReportForm key={identity} initialEvaluation={initialEvaluation} signedIn={!!user} />;
}

function ReportForm({ initialEvaluation, signedIn }: { initialEvaluation: string; signedIn: boolean }) {
  const section = useRef<HTMLElement>(null);
  const [access, setAccess] = useState<Access | Error>();

  useEffect(() => {
    section.current?.focus();
  }, [initialEvaluation]);

  function start(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const input = form.elements.namedItem("token") as HTMLInputElement;
    const evaluation = String(new FormData(form).get("evaluation") ?? "").trim();
    const token = input.value.trim();
    if (!evaluation || (!token && !signedIn)) return;
    input.value = "";
    // A new submission always owns fresh state, even for the same ID. Keep credentials out of keys.
    setAccess((prev) => ({ evaluation, token, request: prev && !(prev instanceof Error) ? prev.request + 1 : 1 }));
  }

  return (
    <section id="evaluation-report" ref={section} tabIndex={-1} className="card evaluation-form-card evaluation-report" aria-labelledby="evaluation-report-title">
      <h3 id="evaluation-report-title">受控评测报告</h3>
      <form onSubmit={start}>
        <label>Evaluation ID<input name="evaluation" defaultValue={initialEvaluation} placeholder="eval_…" required maxLength={64} /></label>
        <label>{signedIn ? "报告令牌（可选）" : "报告令牌"}<input name="token" type="password" autoComplete="off" required={!signedIn} /></label>
        <button className="btn btn-primary" type="submit">查看报告</button>
      </form>
      {access instanceof Error ? <p role="alert" className="comparison-error">{access.message}</p>
        : access && <ReportResult key={access.request} access={access} onFailure={setAccess} />}
    </section>
  );
}

function ReportResult({ access, onFailure }: { access: Access; onFailure: (error: Error) => void }) {
  const [report, setReport] = useState<Report>();
  const [target, setTarget] = useState<FailedTrial>();
  const [trace, setTrace] = useState<EvaluationTrace | Error>();
  const [limit, setLimit] = useState(displayCount);

  // Suspense may hide this route before unmount. Stop its requests as soon as it is hidden.
  useLayoutEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    function load() {
      getEvaluationReport(access.evaluation, access.token, controller.signal)
        .then((next) => {
          if (controller.signal.aborted) return;
          setReport(next);
          if (["queued", "running", "cancel_requested"].includes(next.status) || ["pending", "scoring", "retrying"].includes(next.scoring_status)) {
            timer = window.setTimeout(load, 2000);
          }
        })
        .catch((failure: Error) => { if (!controller.signal.aborted) onFailure(failure); });
    }
    load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [access, onFailure]);

  useLayoutEffect(() => {
    if (!target) return;
    const controller = new AbortController();
    getEvaluationTrace(access.evaluation, target.task_id, target.repeat_index, access.token, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setTrace(result); })
      .catch((failure: Error) => {
        if (controller.signal.aborted) return;
        if (failure instanceof EvaluationAuthError) onFailure(failure);
        else setTrace(failure);
      });
    return () => controller.abort();
  }, [access, target, onFailure]);

  if (!report) return <p role="status">正在读取评测报告</p>;
  const failed = report.visibility === "public" ? report.failed_trials ?? [] : [];
  return (
    <div className="evaluation-report-result">
      <ReportStats report={report} />
      {failed.length > 0 && (
        <>
          <h4>失败 Trial <span className="sys-sub">{failed.length} 条</span></h4>
          <ul className="evaluation-report-failures">
            {failed.slice(0, limit).map((trial) => (
              <li key={`${trial.task_id}:${trial.repeat_index}`}>
                <code>{trial.task_id}</code><span>第 {trial.repeat_index} 轮 · {reasons[trial.reason_code] ?? trial.reason_code}</span>
                <button type="button" className="chip" aria-label={`查看追踪 ${trial.task_id} 第 ${trial.repeat_index} 轮`}
                  onClick={() => { setTrace(undefined); setTarget({ ...trial }); }}>查看追踪</button>
              </li>
            ))}
          </ul>
          {failed.length > limit && <button type="button" className="chip" onClick={() => setLimit(limit + displayCount)}>显示更多</button>}
        </>
      )}
      {report.visibility === "public" && report.summary && !failed.length && <p>当前评分没有失败 Trial。</p>}
      {failed.length > 0 && target && (trace instanceof Error ? <p role="alert" className="comparison-error">{trace.message}</p>
        : trace ? <TraceAttempts trace={trace} /> : <p role="status">正在读取执行追踪</p>)}
    </div>
  );
}
