"""Transactional operation queue with compare-and-set leasing."""

from datetime import datetime, timedelta, timezone
from time import time_ns

from sqlalchemy import and_, or_, select, update

from src.kb_core.identity import digest

from .models import EvaluationJob, EvaluationJobTiming


LEASE_SECONDS = 30
RETRIEVAL_EXECUTION_JOB = "execute_retrieval"
RETRIEVAL_SCORE_JOB = "score_retrieval"
CERTIFIED_EXECUTION_JOB = "execute_certified"
CERTIFIED_RETRIEVAL_JOB = "certified_retrieval"
EXECUTION_JOBS = ("execute_bound", "execute", RETRIEVAL_EXECUTION_JOB)
CERTIFIED_JOBS = (CERTIFIED_EXECUTION_JOB, CERTIFIED_RETRIEVAL_JOB)
SCORING_JOBS = ("score_artifact", "score", RETRIEVAL_SCORE_JOB)
EXPORT_JOBS = ("export", "feedback")
PUBLICATION_JOBS = ("score_export", "client_trace", "run_event")


def execution_job_for(snapshot):
    retrieval = bool(snapshot.get("retrieval_binding"))
    if snapshot["visibility"] == "hidden":
        return CERTIFIED_RETRIEVAL_JOB if retrieval else CERTIFIED_EXECUTION_JOB
    return RETRIEVAL_EXECUTION_JOB if retrieval else EXECUTION_JOBS[0]


def scoring_job_for(snapshot):
    return RETRIEVAL_SCORE_JOB if snapshot.get("retrieval_binding") else SCORING_JOBS[0]


def submission_scoring_status(db, submission):
    if submission.scoring_status != "pending":
        return submission.scoring_status
    active = db.scalar(select(EvaluationJob.id).where(
        EvaluationJob.resource_id == submission.id, EvaluationJob.kind.in_(SCORING_JOBS),
        EvaluationJob.status == "running", EvaluationJob.lease_until > datetime.now(timezone.utc),
    ).limit(1))
    return "scoring" if active is not None else "pending"


def enqueue(db, kind, resource, *, key=None, payload=None):
    job = EvaluationJob(id=f"{kind}_{key or resource}", resource_id=resource, kind=kind, payload=payload or {})
    db.add(job)
    return job


def record_event(db, submission_id, stage, key, **fields):
    """Write only public metadata, atomically with the authoritative result."""
    return enqueue(db, "run_event", submission_id, key=digest([submission_id, stage, key])[:40],
                   payload={"stage": stage, "fields": fields, "timestamp_ns": time_ns()})


def enqueue_publication(db, kind, submission_id, assessment_id, *, revision=None):
    """Persist a publication in the authoritative transaction; tolerate startup backfill races."""
    key = assessment_id if kind == "score_export" else digest([submission_id, assessment_id, revision])[:32]
    identifier = f"{kind}_{key}"
    payload = {"assessment_set_id": assessment_id}
    if revision is not None:
        payload["review_revision"] = revision
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    db.execute(insert(EvaluationJob).values(
        id=identifier, kind=kind, resource_id=submission_id, payload=payload,
        status="queued", fence=0, try_limit=3, created_at=datetime.now(timezone.utc),
    ).on_conflict_do_nothing(index_elements=["id"]))
    return identifier


def defer_publication(db, job, reason, *, now=None):
    """Retain a failed delivery for capped-backoff retry, without losing the score."""
    now = now or datetime.now(timezone.utc)
    if not fenced(db, job, now=now):
        return False
    delay = min(300, 2 ** min(job.fence, 8))
    db.execute(update(EvaluationJob).where(EvaluationJob.id == job.id).values(
        lease_until=now + timedelta(seconds=delay),
        payload={**job.payload, "export_status": "publication_failed", "last_error": reason},
    ).execution_options(synchronize_session=False))
    return True


def _claimable(now):
    return or_(EvaluationJob.status == "queued",
               and_(EvaluationJob.status == "running", EvaluationJob.lease_until <= now))


def claim(db, kinds, *, now=None, lease_seconds=LEASE_SECONDS):
    now = now or datetime.now(timezone.utc)
    statement = (
        select(EvaluationJob.id).where(EvaluationJob.kind.in_(kinds), _claimable(now))
        .order_by(EvaluationJob.created_at, EvaluationJob.id).limit(1)
    )
    if db.bind.dialect.name == "postgresql":
        statement = statement.with_for_update(skip_locked=True)
    identifier = db.scalar(statement)
    if identifier is None:
        return None
    row = db.execute(
        update(EvaluationJob).where(EvaluationJob.id == identifier, _claimable(now))
        .values(status="running", fence=EvaluationJob.fence + 1, lease_until=now + timedelta(seconds=lease_seconds))
        .execution_options(synchronize_session=False)
        .returning(EvaluationJob.id, EvaluationJob.kind, EvaluationJob.resource_id, EvaluationJob.fence,
                   EvaluationJob.try_limit, EvaluationJob.payload)
    ).one_or_none()
    if row and row.fence == 1:
        db.add(EvaluationJobTiming(job_id=row.id, first_claimed_at=now))
    db.commit()
    return row


def fenced(db, job, *, now=None):
    now = now or datetime.now(timezone.utc)
    return db.execute(
        update(EvaluationJob)
        .where(EvaluationJob.id == job.id, EvaluationJob.fence == job.fence,
               EvaluationJob.status == "running", EvaluationJob.lease_until > now)
        .values(lease_until=now + timedelta(seconds=LEASE_SECONDS))
        .execution_options(synchronize_session=False)
        .returning(EvaluationJob.id)
    ).scalar_one_or_none() is not None


def finish(db, job, status="completed", *, now=None):
    now = now or datetime.now(timezone.utc)
    if not fenced(db, job, now=now):
        return False
    db.execute(update(EvaluationJob).where(EvaluationJob.id == job.id).values(status=status, lease_until=None)
               .execution_options(synchronize_session=False))
    record_job_finished(db, job.id, now)
    return True


def record_job_finished(db, job_id, now):
    timing = db.get(EvaluationJobTiming, job_id)
    if timing is None:
        db.add(EvaluationJobTiming(job_id=job_id, finished_at=now))
    else:
        timing.finished_at = now
