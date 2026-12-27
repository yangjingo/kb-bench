from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer,
                        LargeBinary, String, Text, UniqueConstraint, func, literal_column)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AdminAccount(Base):
    __tablename__ = "admin_accounts"
    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(64))
    password_salt: Mapped[str] = mapped_column(String(32))
    password_hash: Mapped[str] = mapped_column(String(64))
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    username: Mapped[str] = mapped_column(ForeignKey("admin_accounts.username", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VerifyLMSettings(Base):
    __tablename__ = "verify_lm_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    base_url: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(256))
    auth_scheme: Mapped[str] = mapped_column(String(32))
    api_key: Mapped[str] = mapped_column(Text)


class ManagedEvaluationToken(Base):
    __tablename__ = "managed_evaluation_tokens"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    tenant: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(100))
    scopes: Mapped[list[str]] = mapped_column(JSON)
    issued_by: Mapped[str] = mapped_column(ForeignKey("admin_accounts.username"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SubmissionTokenUsage(Base):
    __tablename__ = "submission_token_usage"
    token_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    used: Mapped[int] = mapped_column(Integer)
    __table_args__ = (CheckConstraint("used BETWEEN 0 AND 10", name="ck_submission_token_usage_limit"),)


class MlflowRunClaim(Base):
    """跨进程选举：谁负责远端创建 MLflow Run，避免写锁内做网络调用。"""

    __tablename__ = "mlflow_run_claims"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    claimed_at: Mapped[float] = mapped_column(Float)
    run_id: Mapped[str | None] = mapped_column(String(64))
    owner: Mapped[str | None] = mapped_column(String(64))
    pending_since: Mapped[float | None] = mapped_column(Float)


class Content(Base):
    """低频结构化内容（知识域/难度/题型/示例等），key-value JSON 存储。"""

    __tablename__ = "contents"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict | list] = mapped_column(JSON)


class Submission(Base):
    """榜单主表：一条 = 一个 Model × Harness 组合在一个评测集版本上的结果。"""

    __tablename__ = "submissions"
    id: Mapped[str] = mapped_column(String(140), primary_key=True)
    model: Mapped[str] = mapped_column(String(120))
    harness: Mapped[str] = mapped_column(String(120))
    type: Mapped[str] = mapped_column(String(20), default="real")  # baseline | mock | real
    evalset_version: Mapped[str] = mapped_column(String(40), default="demo950")
    config: Mapped[str] = mapped_column(String(200), default="")
    overall: Mapped[float] = mapped_column(Float, default=0.0)
    retrieval_hit: Mapped[float] = mapped_column(Float, default=0.0)
    by_difficulty: Mapped[dict] = mapped_column(JSON, default=dict)
    by_type: Mapped[dict] = mapped_column(JSON, default=dict)
    injection_rate: Mapped[float] = mapped_column(Float, default=0.0)
    refuse_rate: Mapped[float] = mapped_column(Float, default=0.0)
    avg_steps: Mapped[float] = mapped_column(Float, default=0.0)
    date: Mapped[str] = mapped_column(String(20), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(20), default="verified")  # verified | pending | rejected


class EvaluationPlan(Base):
    __tablename__ = "evaluation_plans"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSON)


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    track: Mapped[str] = mapped_column(String(60), index=True)
    version: Mapped[str] = mapped_column(String(60))
    tenant: Mapped[str] = mapped_column(String(128))
    visibility: Mapped[str] = mapped_column(String(12))
    source_revision: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(12), default="draft")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    manifest: Mapped[dict | None] = mapped_column(JSON)
    payload: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    profile_config: Mapped[dict] = mapped_column(JSON, default=dict)
    __mapper_args__ = {"version_id_col": revision}


class DatasetTask(Base):
    __tablename__ = "dataset_tasks"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("dataset_versions.id"), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)
    public: Mapped[dict] = mapped_column(JSON)
    golden: Mapped[dict] = mapped_column(JSON, deferred=True)
    rules: Mapped[dict] = mapped_column(JSON, deferred=True)


# SQLite matches expression indexes only when the JSON paths are SQL literals.
PUBLIC_TASK_STATUS = func.json_extract(DatasetTask.public, literal_column("'$.status'"))
PUBLIC_TASK_ID = func.json_extract(DatasetTask.public, literal_column("'$.id'"))
Index("ix_dataset_tasks_public_cursor", DatasetTask.dataset_id, PUBLIC_TASK_STATUS, PUBLIC_TASK_ID)


class EvaluationAuditEvent(Base):
    __tablename__ = "evaluation_audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    resource_id: Mapped[str] = mapped_column(String(140), index=True)
    tenant: Mapped[str] = mapped_column(String(128))
    actor: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(40))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    event_data: Mapped[dict] = mapped_column(JSON, default=dict)


class RegisteredAgentConfig(Base):
    __tablename__ = "agent_configs"
    id: Mapped[str] = mapped_column(String(68), primary_key=True)
    content: Mapped[dict] = mapped_column(JSON)


class EvidenceUpload(Base):
    __tablename__ = "evidence_uploads"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    capability: Mapped[str] = mapped_column(String(64))
    request_data: Mapped[dict] = mapped_column(JSON)
    archive: Mapped[bytes | None] = mapped_column(LargeBinary)
    assessment: Mapped[dict | None] = mapped_column(JSON)


class EvaluationSubmission(Base):
    __tablename__ = "evaluation_submissions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("evaluation_plans.id"), index=True)
    upload_id: Mapped[str | None] = mapped_column(ForeignKey("evidence_uploads.id"), unique=True)
    evaluation_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    tenant: Mapped[str] = mapped_column(String(128), index=True)
    actor: Mapped[str] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(20))
    trust_level: Mapped[str] = mapped_column(String(20))
    scoring_status: Mapped[str] = mapped_column(String(20), default="pending")
    review_status: Mapped[str] = mapped_column(String(20), default="pending")
    review_revision: Mapped[int] = mapped_column(Integer, default=0)
    reviewed_set_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SubmissionArtifact(Base):
    __tablename__ = "submission_artifacts"
    submission_id: Mapped[str] = mapped_column(ForeignKey("evaluation_submissions.id"), primary_key=True)
    tenant: Mapped[str] = mapped_column(String(128))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    manifest: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AssessmentSet(Base):
    __tablename__ = "assessment_sets"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    submission_id: Mapped[str] = mapped_column(ForeignKey("evaluation_submissions.id"), index=True)
    verifier_digest: Mapped[str] = mapped_column(String(64))
    rules_digest: Mapped[str] = mapped_column(String(64))
    summary: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Assessment(Base):
    __tablename__ = "assessments"
    assessment_set_id: Mapped[str] = mapped_column(ForeignKey("assessment_sets.id"), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    repeat_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    outcome: Mapped[dict] = mapped_column(JSON)


class Evaluation(Base):
    __tablename__ = "evaluations"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("evaluation_plans.id"), index=True)
    tenant: Mapped[str] = mapped_column(String(128))
    actor: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EvaluationRequestKey(Base):
    __tablename__ = "evaluation_request_keys"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_digest: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(64))


class EvaluationJob(Base):
    __tablename__ = "evaluation_jobs"
    id: Mapped[str] = mapped_column(String(68), primary_key=True)
    resource_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    fence: Mapped[int] = mapped_column(Integer, default=0)
    try_limit: Mapped[int] = mapped_column(Integer, default=3)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class JudgeAttempt(Base):
    __tablename__ = "judge_attempts"
    job_id: Mapped[str] = mapped_column(ForeignKey("evaluation_jobs.id"), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    repeat_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class EvaluationJobTiming(Base):
    __tablename__ = "evaluation_job_timings"
    job_id: Mapped[str] = mapped_column(ForeignKey("evaluation_jobs.id", ondelete="CASCADE"), primary_key=True)
    first_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EvaluationTrial(Base):
    __tablename__ = "evaluation_trials"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    evaluation_id: Mapped[str] = mapped_column(ForeignKey("evaluations.id"), index=True)
    task_id: Mapped[str] = mapped_column(String(128))
    repeat_index: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[dict | None] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("evaluation_id", "task_id", "repeat_index", name="uq_evaluation_trial"),)


class TrialAttempt(Base):
    __tablename__ = "trial_attempts"
    trial_id: Mapped[str] = mapped_column(ForeignKey("evaluation_trials.id"), primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(20))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TraceRef(Base):
    __tablename__ = "evaluation_trace_refs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    trial_id: Mapped[str] = mapped_column(ForeignKey("evaluation_trials.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20))
    export_status: Mapped[str] = mapped_column(String(20), default="trace_pending")
    artifact_digest: Mapped[str] = mapped_column(String(64))
    target_run: Mapped[str | None] = mapped_column(String(80))
    target_trace: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (UniqueConstraint("trial_id", "attempt", "source", name="uq_evaluation_trace"),)


class SubmissionReview(Base):
    __tablename__ = "evaluation_submission_reviews"
    submission_id: Mapped[str] = mapped_column(ForeignKey("evaluation_submissions.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    assessment_set_id: Mapped[str] = mapped_column(ForeignKey("assessment_sets.id"))
    actor: Mapped[str] = mapped_column(String(128))
    decision: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str] = mapped_column(Text)
    request_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Faq(Base):
    __tablename__ = "faqs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    sort: Mapped[int] = mapped_column(Integer, default=0)


class ChangelogEntry(Base):
    __tablename__ = "changelog_entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    date: Mapped[str] = mapped_column(String(20))
    tag: Mapped[str] = mapped_column(String(20), default="site")
    title: Mapped[str] = mapped_column(Text)
    items: Mapped[list] = mapped_column(JSON, default=list)


class Vote(Base):
    """体验场盲测投票：票数服务端累计（替代 localStorage）。"""

    __tablename__ = "votes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[str] = mapped_column(String(64), index=True)
    combo_a: Mapped[str] = mapped_column(String(120))
    combo_b: Mapped[str] = mapped_column(String(120))
    vote: Mapped[str] = mapped_column(String(10))  # a | b | tie | bad
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)


class Roster(Base):
    """待评测名单（预留槽位）。"""

    __tablename__ = "roster"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(40))  # 模型 | Harness
    status: Mapped[str] = mapped_column(String(20), default="预留")
    note: Mapped[str] = mapped_column(Text, default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
