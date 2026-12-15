import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ClipboardCheck, Database, ExternalLink, Inbox, KeyRound, LockKeyhole, LogOut, RotateCw, Search, Settings, ShieldCheck } from "lucide-react";
import { Link } from "react-router-dom";
import {
  AdminApiError, adminApi, type DirectSubmission, type EvaluationToken, type ReviewSubmission,
} from "../api/auth";
import AdminDatasets from "../components/AdminDatasets";
import AdminVerifyLM from "../components/AdminVerifyLM";
import { useAuth } from "../components/AuthProvider";
import "./Admin.css";

const scopeChoices = [
  { id: "eval:run", label: "创建和运行评测", normal: true },
  { id: "eval:read", label: "读取评测结果", normal: true },
  { id: "submission:write", label: "提交评测证据", normal: true },
  { id: "dataset:read", label: "读取受限评测集" },
  { id: "trace:read", label: "读取执行追踪" },
  { id: "certified:run", label: "运行认证评测" },
  { id: "answers:read", label: "查看公开评测错题及标准答案" },
];

const formatDate = (value: string) => new Date(value).toLocaleString("zh-CN");
const errorText = (error: unknown) => error instanceof Error ? error.message : "请求未完成，请重试";
const judgeErrors: Record<string, string> = {
  request_failed: "调用在线裁判失败",
  invalid_response: "裁判返回的结果格式无效",
  uncertain: "裁判未能给出确定结论",
  invalid_configuration: "在线裁判配置缺失或无效",
  binding_mismatch: "当前裁判配置与评测计划不一致",
  attempt_limit: "已达到重试上限",
};
const adminViews = [
  { id: "pending", label: "待审核", icon: ClipboardCheck },
  { id: "datasets", label: "评测集", icon: Database },
  { id: "tokens", label: "评测令牌", icon: KeyRound },
  { id: "verify-lm", label: "Verify LM", icon: Settings },
  { id: "password", label: "修改密码", icon: LockKeyhole },
] as const;

function Login({ passwordChanged }: { passwordChanged: boolean }) {
  const { login } = useAuth();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setError("");
    setBusy(true);
    try {
      await login(String(form.get("username")).trim(), String(form.get("password")));
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="section admin admin-access">
      <div className="wrap">
        <div className="admin-surface admin-login">
          <span className="admin-mark"><ShieldCheck size={25} aria-hidden="true" /></span>
          <h1>管理员登录</h1>
          <p className="admin-muted">登录后可审核评测，管理数据集与令牌。</p>
          {passwordChanged && <p className="admin-notice" role="status">密码已更新，请用新密码登录。</p>}
          <form onSubmit={submit} className="admin-form">
            <label>用户名<input name="username" autoComplete="username" maxLength={64} required /></label>
            <label>密码<input name="password" type="password" autoComplete="current-password" maxLength={256} required /></label>
            {error && <p role="alert" className="admin-error">{error}</p>}
            <button className="btn btn-primary" disabled={busy} type="submit">{busy ? "正在登录" : "登录"}</button>
          </form>
        </div>
      </div>
    </main>
  );
}

function PasswordForm({ onError, onSuccess }: { onError: (error: unknown) => void; onSuccess: () => void }) {
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const current = String(form.get("current_password"));
    const next = String(form.get("new_password"));
    if (next !== form.get("confirm_password")) return onError(new Error("两次输入的新密码不一致"));
    onError(null);
    setBusy(true);
    try {
      await adminApi.changePassword(current, next);
      onSuccess();
    } catch (error) {
      onError(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="admin-surface admin-password" aria-labelledby="admin-password-title">
      <h2 id="admin-password-title">修改密码</h2>
      <p id="admin-password-help">修改后，此账号的所有会话将退出。</p>
      <form className="admin-form" onSubmit={submit}>
        <label>当前密码<input name="current_password" type="password" autoComplete="current-password" maxLength={256} required /></label>
        <label>新密码<input name="new_password" type="password" autoComplete="new-password" maxLength={256}
          aria-describedby="admin-password-help" required /></label>
        <label>确认新密码<input name="confirm_password" type="password" autoComplete="new-password" maxLength={256} required /></label>
        <button className="btn btn-primary" type="submit" disabled={busy}>{busy ? "正在保存" : "保存新密码"}</button>
      </form>
    </section>
  );
}

function TokenManager({ onError }: { onError: (error: unknown) => void }) {
  const [tokens, setTokens] = useState<EvaluationToken[] | null>(null);
  const [issued, setIssued] = useState<{ id: string; token: string }>();
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [status, setStatus] = useState("all");

  useEffect(() => {
    let active = true;
    setLoadFailed(false);
    adminApi.tokens().then(({ items }) => { if (active) setTokens(items); })
      .catch((error) => { if (active) { setLoadFailed(true); onError(error); } });
    return () => { active = false; };
  }, [refresh, onError]);

  async function issue(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const name = String(values.get("name")).trim();
    const scopes = values.getAll("scope").map(String);
    if (!name || !scopes.length) return onError(new Error("请填写令牌用途并选择至少一项权限。"));
    onError(null);
    setBusy(true);
    try {
      const { token, ...item } = await adminApi.issue({
        name, actor: String(values.get("actor")).trim(), expires_in_days: Number(values.get("expires")), scopes,
      });
      setIssued({ id: item.id, token });
      setCopied(false);
      setTokens((previous) => [item, ...(previous ?? [])]);
      setStatus("all");
      form.reset();
    } catch (error) {
      onError(error);
    } finally {
      setBusy(false);
    }
  }

  async function revoke(item: EvaluationToken) {
    if (!window.confirm(`撤销「${item.name}」？使用该令牌的请求将失去授权。`)) return;
    onError(null);
    setBusy(true);
    try {
      const updated = await adminApi.revoke(item.id);
      setTokens((previous) => previous?.map((row) => row.id === item.id ? updated : row) ?? []);
      if (issued?.id === item.id) setIssued(undefined);
    } catch (error) {
      onError(error);
    } finally {
      setBusy(false);
    }
  }

  const tokenStatus = (item: EvaluationToken) =>
    item.revoked_at ? "revoked" : Date.parse(item.expires_at) <= Date.now() ? "expired" : "active";
  const visibleTokens = tokens?.filter((item) => status === "all" || tokenStatus(item) === status);
  return (
    <section className="admin-panel" aria-labelledby="admin-tokens-title">
      <div className="admin-panel-head">
        <div><h2 id="admin-tokens-title">评测令牌</h2><p>为本租户的评测身份分配权限和有效期。每个提交令牌有 10 次提交额度。</p></div>
      </div>
      <div className="admin-layout">
      <section className="admin-surface">
        <h3>签发评测令牌</h3>
        <form className="admin-form" onSubmit={issue}>
          <label>令牌用途<input name="name" maxLength={100} required /></label>
          <label>评测身份<input name="actor" placeholder="runner-a" pattern="[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}" required /></label>
          <label>有效期（天）<input name="expires" type="number" min={1} max={365} defaultValue={30} required /></label>
          <fieldset>
            <legend>权限</legend>
            {scopeChoices.map((scope) => (
              <label className="admin-check" key={scope.id}>
                <input type="checkbox" name="scope" value={scope.id} defaultChecked={scope.normal} />{scope.label}
              </label>
            ))}
          </fieldset>
          <button className="btn btn-primary" type="submit" disabled={busy || tokens === null}>签发令牌</button>
        </form>
        {issued && (
          <div className="admin-secret" aria-live="polite">
            <p>令牌仅在签发时展示。复制后设为 <code>KB_API_TOKEN</code>。</p>
            <label>新令牌<input readOnly value={issued.token} onFocus={(event) => event.currentTarget.select()} /></label>
            <div className="admin-actions">
              <button className="btn btn-primary" type="button" onClick={() => {
                navigator.clipboard.writeText(issued.token).then(() => setCopied(true)).catch(onError);
              }}>{copied ? "已复制" : "复制令牌"}</button>
              <button className="btn btn-ghost" type="button" onClick={() => setIssued(undefined)}>隐藏令牌</button>
            </div>
          </div>
        )}
      </section>
      <section className="admin-surface admin-list-panel">
        <div className="admin-panel-head admin-list-head">
          <h3>已签发令牌</h3>
          {tokens?.length ? (
            <select className="admin-select" aria-label="令牌状态" value={status} onChange={(event) => setStatus(event.target.value)}>
              <option value="all">全部状态</option><option value="active">有效</option>
              <option value="expired">已过期</option><option value="revoked">已撤销</option>
            </select>
          ) : null}
        </div>
        {tokens === null && !loadFailed && <p className="admin-empty" role="status">正在加载令牌</p>}
        {loadFailed && <div className="admin-empty">
          <p>令牌加载失败。</p>
          <button className="btn btn-ghost" type="button" onClick={() => { onError(null); setRefresh((value) => value + 1); }}>重试</button>
        </div>}
        {tokens?.length === 0 && <p className="admin-empty">当前租户尚未签发令牌。</p>}
        {tokens?.length && !visibleTokens?.length ? <p className="admin-empty">没有符合筛选条件的令牌。</p> : null}
        {visibleTokens?.length ? <ul className="admin-list">
          {visibleTokens.map((item) => {
            const state = tokenStatus(item);
            return <li key={item.id} className="admin-list-row admin-token-row">
              <div className="admin-card-heading">
                <strong>{item.name}</strong>
                <span className={`pill ${state === "active" ? "ok" : "s"}`}>
                  {state === "revoked" ? "已撤销" : state === "expired" ? "已过期" : "有效"}
                </span>
              </div>
              <p>{item.actor} · {formatDate(item.expires_at)} 到期</p>
              {item.scopes.includes("submission:write") && item.submission_limit != null && (
                <p>已提交 {item.submissions_used} / {item.submission_limit} 次 · 剩余 {item.submissions_remaining} 次</p>
              )}
              <p className="admin-scope-list"><code>{item.scopes.join(" · ")}</code></p>
              {state === "active" && <button type="button" className="btn btn-ghost" disabled={busy}
                onClick={() => revoke(item)}>撤销令牌</button>}
            </li>;
          })}
        </ul> : null}
      </section>
      </div>
    </section>
  );
}

function PendingManager({ local, onError }: { local: boolean; onError: (error: unknown) => void }) {
  const [page, setPage] = useState<{ items: ReviewSubmission[]; next_cursor: string | null }>();
  const [direct, setDirect] = useState<DirectSubmission[]>([]);
  const [cursor, setCursor] = useState("");
  const [query, setQuery] = useState("");
  const [submissionId, setSubmissionId] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadFailed(false);
    adminApi.submissions(cursor, submissionId).then((data) => { if (active) setPage(data); })
      .catch((error) => { if (active) { setLoadFailed(true); onError(error); } })
      .finally(() => { if (active) setLoading(false); });
    if (local && !submissionId) adminApi.directPending().then(({ items }) => { if (active) setDirect(items); })
      .catch((error) => { if (active) onError(error); });
    return () => { active = false; };
  }, [cursor, submissionId, refresh, local, onError]);

  function search(value: string) {
    const id = value.trim();
    setQuery(id);
    setSubmissionId(id);
    setCursor("");
    setPage(undefined);
    setDirect([]);
    setNotice("");
    onError(null);
    setRefresh((current) => current + 1);
  }

  async function review(event: FormEvent<HTMLFormElement>, item: ReviewSubmission) {
    event.preventDefault();
    const button = (event.nativeEvent as SubmitEvent).submitter;
    const decision = button instanceof HTMLButtonElement && button.value === "reject" ? "reject" : "verify";
    const reason = String(new FormData(event.currentTarget).get("reason")).trim();
    if (!reason) return onError(new Error("请输入审核理由"));
    onError(null);
    setBusy(item.submission_id);
    setNotice("");
    try {
      await adminApi.review(item, decision, reason);
      setNotice(decision === "verify" ? "已通过审核" : "已驳回提交");
      setRefresh((current) => current + 1);
    } catch (error) {
      onError(error);
      if (error instanceof AdminApiError && error.status === 409) setRefresh((current) => current + 1);
    } finally {
      setBusy("");
    }
  }

  async function retryJudge(item: ReviewSubmission) {
    onError(null);
    setBusy(item.submission_id);
    setNotice("");
    try {
      await adminApi.retryJudge(item.submission_id, item.verifier_version);
      setNotice("已提交重新评分");
      setRefresh((current) => current + 1);
    } catch (error) {
      onError(error);
    } finally {
      setBusy("");
    }
  }

  async function reviewDirect(item: DirectSubmission, decision: "verify" | "reject") {
    if (!window.confirm(`确认${decision === "verify" ? "通过" : "驳回"} ${item.model} × ${item.harness}？`)) return;
    onError(null);
    setBusy(item.id);
    setNotice("");
    try {
      await adminApi.reviewDirect(item.id, decision);
      setNotice(decision === "verify" ? "已通过审核" : "已驳回提交");
      setRefresh((current) => current + 1);
    } catch (error) {
      onError(error);
    } finally {
      setBusy("");
    }
  }

  return (
    <section className="admin-panel" aria-labelledby="admin-pending-title" aria-busy={loading}>
      <div className="admin-panel-head">
        <div><h2 id="admin-pending-title">待审核提交</h2><p>核对评分和覆盖率，再决定是否发布到总榜。</p></div>
        <button type="button" className="btn btn-ghost" disabled={!!busy || loading} onClick={() => {
          onError(null); setRefresh((n) => n + 1);
        }}><RotateCw size={15} aria-hidden="true" />刷新</button>
      </div>
      <form className="admin-form admin-submission-search" aria-label="查找提交" onSubmit={(event) => {
        event.preventDefault();
        search(query);
      }}>
        <label>Submission ID<input name="submission_id" type="search" placeholder="粘贴完整的 sub_…"
          value={query} onChange={(event) => setQuery(event.target.value)} maxLength={64}
          autoComplete="off" spellCheck={false} /></label>
        <div className="admin-actions">
          <button className="btn btn-primary" type="submit" disabled={!!busy || !query.trim()}>
            <Search size={15} aria-hidden="true" />查找
          </button>
          {(query || submissionId) && <button className="btn btn-ghost" type="button" disabled={!!busy}
            onClick={() => search("")}>清除搜索</button>}
        </div>
      </form>
      {notice && <p className="admin-notice" role="status">{notice}</p>}
      {loading && !page && <p className="admin-surface admin-empty" role="status">正在读取提交</p>}
      {loadFailed && <p className="admin-surface admin-empty">提交加载失败，可以刷新后重试。</p>}
      {!loading && !loadFailed && page && !page.items.length && !direct.length && (
        <div className="admin-surface admin-empty">
          <Inbox size={23} aria-hidden="true" />
          <strong>{submissionId ? "未找到匹配的提交" : "暂无待审核提交"}</strong>
          <p>{submissionId ? "请核对完整的 Submission ID。" : "新提交会在这里显示评分进度和审核操作。"}</p>
        </div>
      )}
      <ul className="admin-list admin-pending-list">
        {page?.items.map((item) => {
          const pending = item.review_status === "pending";
          const verified = item.review_status === "verified";
          const judgeFailed = item.status === "manual_review" || item.status === "failed";
          const judgeRetrying = item.status === "retrying";
          const canDownload = item.artifact_available ?? Boolean(item.assessment_set_id && item.visibility === "public");
          const status = verified
            ? item.reviewed_set_id === item.assessment_set_id ? "已通过审核" : "旧评分已审核"
            : item.review_status === "rejected" ? "已驳回"
            : item.assessment_set_id ? "待审核"
            : item.status === "manual_review" ? "裁判待人工处理"
            : item.status === "retrying" ? "裁判等待重试"
            : item.status === "failed" ? "评分失败" : item.status === "scoring" ? "评分中" : "待评分";
          const tone = verified ? "ok" : pending && item.status !== "failed" ? "pending" : "s";
          return <li key={item.submission_id} className="admin-surface">
            <div className="admin-card-heading">
              <h3>{item.model} × {item.harness}</h3>
              <span className={`pill ${tone}`}>{status}</span>
            </div>
            <p className="admin-muted">{item.dataset} · <code>{item.submission_id}</code></p>
            {(judgeFailed || judgeRetrying) && <p className={judgeFailed ? "admin-error" : "admin-muted"}
              role={judgeFailed ? "alert" : "status"}>
              {item.submission_kind === "artifact" ? "产物判分失败，需人工核对。"
                : judgeFailed ? "在线判分失败，需人工核对。" : "在线判分失败，等待自动重试。"}
              {item.judge_error && <> {judgeErrors[item.judge_error] ?? "错误码"} <code>{item.judge_error}</code></>}
              {item.task_id && <> · 题目 {item.task_id}{item.repeat_index != null && <> · 第 {item.repeat_index} 次</>}</>}
            </p>}
            {item.summary && <dl className="admin-metrics">
              <div><dt>通过率</dt><dd>{item.summary.overall}%</dd></div>
              <div><dt>Trial 覆盖</dt><dd>{item.summary.coverage.submitted} <small>/ {item.summary.coverage.expected}</small></dd></div>
            </dl>}
            <div className="admin-actions">
              {item.status === "manual_review" && <button className="btn btn-ghost" type="button"
                disabled={!!busy || loading} onClick={() => retryJudge(item)}>整份重新评分</button>}
              {item.evaluation_id && <Link className="board-report-link"
                to={`/leaderboard?evaluation=${encodeURIComponent(item.evaluation_id)}#evaluation-report`}>评测报告</Link>}
              {canDownload && <a className="board-report-link"
                href={`/api/v2/submissions/${encodeURIComponent(item.submission_id)}/artifact`}>下载原始资产包</a>}
              {item.assessment_set_id && item.visibility === "public" && <a className="board-report-link"
                href={`/api/auth/mlflow?submission_id=${encodeURIComponent(item.submission_id)}`}
                target="_blank" rel="noreferrer">MLflow 评分</a>}
            </div>
            {pending && item.assessment_set_id && (
              <details className="admin-review">
              <summary>填写审核结论</summary>
              <form className="admin-form" onSubmit={(event) => review(event, item)}>
                <label>审核理由<textarea name="reason" maxLength={4096} rows={2} required /></label>
                <div className="admin-actions">
                  <button className="btn btn-primary" type="submit" value="verify" disabled={!!busy || loading}>通过审核</button>
                  <button className="btn btn-ghost" type="submit" value="reject" disabled={!!busy || loading}>驳回</button>
                </div>
              </form>
              </details>
            )}
          </li>;
        })}
        {direct.map((item) => (
          <li key={item.id} className="admin-surface">
            <div className="admin-card-heading"><h3>{item.model} × {item.harness}</h3><span className="pill s">指标提交</span></div>
            <p className="admin-muted">{item.evalset_version} · 通过率 {(item.overall * 100).toFixed(1)}% · <code>{item.id}</code></p>
            <div className="admin-actions">
              <button className="btn btn-primary" type="button" disabled={!!busy} onClick={() => reviewDirect(item, "verify")}>通过审核</button>
              <button className="btn btn-ghost" type="button" disabled={!!busy} onClick={() => reviewDirect(item, "reject")}>驳回</button>
            </div>
          </li>
        ))}
      </ul>
      {(cursor || page?.next_cursor) && <div className="admin-actions">
        <button type="button" className="btn btn-ghost" disabled={!cursor || !!busy} onClick={() => setCursor("")}>回到第一页</button>
        <button type="button" className="btn btn-ghost" disabled={!page?.next_cursor || !!busy}
          onClick={() => { if (page?.next_cursor) setCursor(page.next_cursor); }}>下一页</button>
      </div>}
    </section>
  );
}

export default function Admin() {
  const { user, checking, logout, invalidate } = useAuth();
  const [view, setView] = useState<(typeof adminViews)[number]["id"]>("pending");
  const [error, setError] = useState("");
  const [passwordChanged, setPasswordChanged] = useState(false);

  const onError = useCallback((failure: unknown) => {
    if (failure instanceof AdminApiError && failure.status === 401) invalidate();
    setError(failure === null ? "" : errorText(failure));
  }, [invalidate]);
  useEffect(() => {
    setError("");
    if (user?.username) setPasswordChanged(false);
  }, [user?.username]);

  if (checking) return <main className="wrap section" role="status">正在确认登录状态</main>;
  if (!user) return <Login passwordChanged={passwordChanged} />;
  const local = user.tenant === "local";
  const activeView = view === "verify-lm" && !local ? "pending" : view;

  return (
    <main className="section admin">
      <div className="wrap">
        <header className="admin-heading">
          <div className="admin-identity">
            <span className="admin-mark"><ShieldCheck size={25} aria-hidden="true" /></span>
            <div><h1>管理后台</h1><p>{user.username} <span aria-hidden="true">/</span> 租户 {user.tenant}</p></div>
          </div>
          <button type="button" className="btn btn-ghost" onClick={() => logout().catch(onError)}>
            <LogOut size={15} aria-hidden="true" />退出登录
          </button>
        </header>
        <div className="admin-shell">
          <nav className="admin-navigation" aria-label="管理功能">
            {adminViews.filter(({ id }) => id !== "verify-lm" || local).map(({ id, icon: Icon, label }) => (
              <button type="button" key={id} aria-pressed={activeView === id} onClick={() => { setError(""); setView(id); }}>
                <Icon size={18} aria-hidden="true" />{label}
              </button>
            ))}
            <a href="/api/auth/mlflow" target="_blank" rel="noreferrer" title="在 MLflow 查看和对比评测">
              <ExternalLink size={18} aria-hidden="true" />MLflow
            </a>
          </nav>
          <div className="admin-content">
            {error && <p role="alert" className="admin-error">{error}</p>}
            {activeView === "tokens" && <TokenManager onError={onError} />}
            {activeView === "datasets" && <AdminDatasets key={user.tenant} canSync={local} onError={onError} />}
            {activeView === "pending" && <PendingManager local={local} onError={onError} />}
            {activeView === "verify-lm" && <AdminVerifyLM onError={onError} />}
            {activeView === "password" && <PasswordForm onError={onError} onSuccess={() => {
              setView("pending");
              setPasswordChanged(true);
              invalidate();
            }} />}
          </div>
        </div>
      </div>
    </main>
  );
}
