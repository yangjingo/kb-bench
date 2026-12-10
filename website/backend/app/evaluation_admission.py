"""Transaction-scoped quotas for new execution and scoring jobs."""

from dataclasses import dataclass
import os
import sqlite3

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import OperationalError

from src.kb_core.identity import digest

from .evaluation_auth import fail
from .evaluation_queue import CERTIFIED_JOBS, EXECUTION_JOBS, SCORING_JOBS
from .models import Evaluation, EvaluationJob, EvaluationSubmission


QUEUE_LIMIT_RESPONSE = {
    429: {"description": "Tenant quota or evaluation queue capacity reached",
          "headers": {"Retry-After": {"schema": {"type": "integer", "minimum": 1}}}},
}
_EXECUTION = (*EXECUTION_JOBS, *CERTIFIED_JOBS)


@dataclass(frozen=True)
class QueueLimits:
    global_jobs: int | None
    tenant_jobs: int | None
    retry_after: int


def _positive_env(name, default=None):
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    try:
        limit = int(value)
        if 1 <= limit <= 2_147_483_647:
            return limit
    except ValueError:
        pass
    raise ValueError(f"{name} requires a positive integer up to 2147483647")


def queue_limits():
    return QueueLimits(_positive_env("KB_EVAL_QUEUE_LIMIT"), _positive_env("KB_EVAL_TENANT_QUEUE_LIMIT"),
                       _positive_env("KB_EVAL_RETRY_AFTER_S", 2))


def _busy(limits, code, message):
    fail(429, code, message, headers={"Retry-After": str(limits.retry_after)})


def lock_admission(db, tenant):
    """Start before reads so concurrent requests see a current queue count."""
    limits = queue_limits()
    if limits.global_jobs is None and limits.tenant_jobs is None:
        return None
    dialect = db.bind.dialect.name
    if dialect == "postgresql":
        scope = ["global"] if limits.global_jobs is not None else ["tenant", tenant]
        key = int.from_bytes(bytes.fromhex(digest(["evaluation-admission", scope])[:16]), "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    elif dialect == "sqlite":
        try:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as error:
            code = getattr(error.orig, "sqlite_errorcode", 0) & 0xff
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            _busy(limits, "EVALUATION_QUEUE_BUSY", "评测队列繁忙，请稍后重试")
    else:
        raise RuntimeError(f"Queue admission does not support {dialect}")
    return limits


def require_queue_capacity(db, tenant, limits):
    if limits is None:
        return
    owned = or_(Evaluation.tenant == tenant, EvaluationSubmission.tenant == tenant)
    count = (select(func.count(), func.count().filter(owned)).select_from(EvaluationJob)
             .outerjoin(Evaluation, and_(EvaluationJob.kind.in_(_EXECUTION), EvaluationJob.resource_id == Evaluation.id))
             .outerjoin(EvaluationSubmission, and_(EvaluationJob.kind.in_(SCORING_JOBS),
                                                   EvaluationJob.resource_id == EvaluationSubmission.id))
             .where(EvaluationJob.kind.in_((*_EXECUTION, *SCORING_JOBS)),
                    EvaluationJob.status.in_(("queued", "running"))))
    global_count, tenant_count = db.execute(count).one()
    if limits.tenant_jobs is not None and tenant_count >= limits.tenant_jobs:
        _busy(limits, "EVALUATION_TENANT_QUOTA", "该租户的待处理评测作业已达上限")
    if limits.global_jobs is not None and global_count >= limits.global_jobs:
        _busy(limits, "EVALUATION_QUEUE_FULL", "待处理评测作业已达上限")
