"""Read scoped queue health without exposing jobs, tenants or trace contents."""

from datetime import datetime, timedelta, timezone
from math import ceil
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import and_, case, func, or_, select

from .db import get_db
from .evaluation_auth import authenticate, operation_id, require
from .evaluation_queue import CERTIFIED_JOBS, EXECUTION_JOBS, EXPORT_JOBS, PUBLICATION_JOBS, SCORING_JOBS
from .models import Evaluation, EvaluationJob, EvaluationJobTiming, EvaluationSubmission, EvaluationTrial, TraceRef


router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)
_CHANNELS = {
    "execution": EXECUTION_JOBS,
    "certified_execution": CERTIFIED_JOBS,
    "scoring": SCORING_JOBS,
    "trace_export": ("export",),
    "review_export": ("feedback",),
    "publication": PUBLICATION_JOBS,
}
_JOB_KINDS = tuple(kind for kinds in _CHANNELS.values() for kind in kinds)


class ChannelHealth(BaseModel):
    channel: str
    queued: int = 0
    running: int = 0
    expired_leases: int = 0
    reclaimed_active: int = 0
    delivery_failures_waiting: int = 0
    oldest_queued_seconds: float | None = None
    oldest_active_seconds: float | None = None
    first_claim_samples: int = 0
    first_claim_delay_p95_seconds: float | None = None
    completed_in_window: int = 0
    failed_in_window: int = 0
    cancelled_in_window: int = 0
    failure_rate: float | None = None
    terminal_jobs_without_timing: int = 0


class QueueHealth(BaseModel):
    measured_at: datetime
    window_seconds: int
    scope: Literal["tenant", "all"]
    channels: list[ChannelHealth]


def _tenant_jobs(tenant):
    execution = (select(Evaluation.id).where(Evaluation.id == EvaluationJob.resource_id, Evaluation.tenant == tenant)
                 .correlate(EvaluationJob).exists())
    scoring = (select(EvaluationSubmission.id)
               .where(EvaluationSubmission.id == EvaluationJob.resource_id, EvaluationSubmission.tenant == tenant)
               .correlate(EvaluationJob).exists())
    export = (select(TraceRef.id).join(EvaluationTrial).join(Evaluation)
              .where(TraceRef.id == EvaluationJob.resource_id, Evaluation.tenant == tenant)
              .correlate(EvaluationJob).exists())
    return or_(and_(EvaluationJob.kind.in_((*EXECUTION_JOBS, *CERTIFIED_JOBS)), execution),
               and_(EvaluationJob.kind.in_((*SCORING_JOBS, *PUBLICATION_JOBS)), scoring),
               and_(EvaluationJob.kind.in_(EXPORT_JOBS), export))


def _elapsed(start, end):
    if start is None:
        return None
    start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    return round(max(0.0, (end - start).total_seconds()), 3)


def queue_health(db, *, tenant, window_s, now):
    since = now - timedelta(seconds=window_s)
    job, timing = EvaluationJob, EvaluationJobTiming
    channel = case(*[(job.kind.in_(kinds), name) for name, kinds in _CHANNELS.items()]).label("channel")
    scope_filter = [job.kind.in_(_JOB_KINDS)]
    if tenant is not None:
        scope_filter.append(_tenant_jobs(tenant))
    queued, running = job.status == "queued", job.status == "running"
    active = or_(queued, running)
    finished_in_window = timing.finished_at.between(since, now)
    failed_delivery = or_(and_(job.kind == "export", TraceRef.export_status == "trace_failed"),
                          and_(job.kind == "feedback", job.payload["export_status"].as_string() == "feedback_failed"),
                          and_(job.kind.in_(PUBLICATION_JOBS),
                               job.payload["export_status"].as_string() == "publication_failed"))
    statement = (select(
        channel,
        func.count().filter(queued).label("queued"),
        func.count().filter(running).label("running"),
        func.count().filter(running, job.lease_until <= now).label("expired_leases"),
        func.count().filter(active, job.fence > 1).label("reclaimed_active"),
        func.count().filter(active, failed_delivery).label("delivery_failures_waiting"),
        func.min(job.created_at).filter(queued).label("oldest_queued_at"),
        func.min(job.created_at).filter(active).label("oldest_active_at"),
        func.count().filter(finished_in_window, job.status == "completed").label("completed_in_window"),
        func.count().filter(finished_in_window, job.status == "failed").label("failed_in_window"),
        func.count().filter(finished_in_window, job.status == "cancelled").label("cancelled_in_window"),
        func.count().filter(job.status.in_(("completed", "failed", "cancelled")), timing.finished_at.is_(None))
        .label("terminal_jobs_without_timing"),
    ).select_from(job).outerjoin(timing, timing.job_id == job.id)
        .outerjoin(TraceRef, and_(job.kind == "export", TraceRef.id == job.resource_id))
        .where(*scope_filter).group_by("channel"))
    groups = {}
    for row in db.execute(statement).mappings():
        values = dict(row)
        oldest_queued = _elapsed(values.pop("oldest_queued_at"), now)
        oldest_active = _elapsed(values.pop("oldest_active_at"), now)
        done = values["completed_in_window"] + values["failed_in_window"]
        group = ChannelHealth(**values, oldest_queued_seconds=oldest_queued, oldest_active_seconds=oldest_active,
                              failure_rate=values["failed_in_window"] / done if done else None)
        groups[group.channel] = group

    claims = {name: [] for name in _CHANNELS}
    statement = (select(channel, job.created_at, timing.first_claimed_at).select_from(job)
                 .join(timing, timing.job_id == job.id)
                 .where(*scope_filter, timing.first_claimed_at.between(since, now)))
    for name, created_at, first_claimed_at in db.execute(statement):
        claims[name].append(_elapsed(created_at, first_claimed_at))
    result = []
    for name, delays in claims.items():
        group = groups.get(name) or ChannelHealth(channel=name)
        if delays:
            delays.sort()
            group.first_claim_samples = len(delays)
            group.first_claim_delay_p95_seconds = delays[ceil(len(delays) * 0.95) - 1]
        result.append(group)
    return result


@router.get("/operations/queue", response_model=QueueHealth)
def read_queue_health(response: Response, scope: Literal["tenant", "all"] = "tenant",
                      window_s: int = Query(3600, ge=1, le=86400), db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "ops:read")
    if scope == "all":
        require(principal, "ops:read:all")
    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(timezone.utc)
    return QueueHealth(measured_at=now, window_seconds=window_s, scope=scope,
                       channels=queue_health(db, tenant=principal.tenant if scope == "tenant" else None,
                                             window_s=window_s, now=now))
