"""Transactional operation queue with compare-and-set leasing."""

import json
from datetime import datetime, timedelta, timezone
from time import time_ns

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from src.kb_core.identity import digest

from .models import Evaluation, EvaluationJob, EvaluationJobTiming, EvaluationPlan, EvidenceUpload, EvaluationSubmission, Submission


LEASE_SECONDS = 30
# The last kind in each tuple is only claimed to finish pre-upgrade jobs safely.
EXECUTION_JOBS = ("execute_bound", "execute", "execute_retrieval")
CERTIFIED_JOBS = ("execute_certified", "certified_retrieval")
SCORING_JOBS = ("score_artifact", "score", "score_retrieval")
EXPORT_JOBS = ("export", "feedback")
PUBLICATION_JOBS = ("score_export", "client_trace", "run_event")
CUTOVER_BLOCKERS = ("execution_queue", "certified_queue", "v1_pending_reviews")


def external_cutover_report(db):
    """只读迁移清单：分类计数，区分阻止切换与仅移交的记录。全程不写入。"""
    job_counts = db.execute(select(EvaluationJob.kind, EvaluationJob.status, func.count())
                            .group_by(EvaluationJob.kind, EvaluationJob.status)).all()

    def pending(kinds):
        return sum(number for kind, status, number in job_counts
                   if kind in kinds and status in ("queued", "running"))

    mode = func.json_extract(EvaluationPlan.snapshot, "$.execution_mode")
    expiry = func.json_extract(EvaluationPlan.snapshot, "$.expires_at")
    return {
        "execution_queue": pending(EXECUTION_JOBS),
        "certified_queue": pending(CERTIFIED_JOBS),
        "cancelling_runs": db.scalar(select(func.count()).select_from(Evaluation).where(
            Evaluation.status == "cancel_requested")) or 0,
        "v1_pending_reviews": db.scalar(select(func.count()).select_from(Submission).where(
            Submission.status == "pending",
            ~select(EvaluationSubmission.id).where(EvaluationSubmission.id == Submission.id).exists(),
        )) or 0,
        "v2_pending_reviews": db.scalar(select(func.count()).select_from(EvaluationSubmission).where(
            EvaluationSubmission.review_status == "pending")) or 0,
        "active_local_plans": db.scalar(select(func.count()).select_from(EvaluationPlan).where(
            mode != "external", expiry > datetime.now(timezone.utc).isoformat())) or 0,
        "unfinished_uploads": db.scalar(select(func.count()).select_from(EvidenceUpload).where(
            EvidenceUpload.archive.is_(None),
            ~select(EvaluationSubmission.id).where(EvaluationSubmission.upload_id == EvidenceUpload.id).exists(),
        )) or 0,
        "export_backlog": pending(EXPORT_JOBS + PUBLICATION_JOBS),
    }


def check_external_cutover(db):
    """Refuse to strand work whose handler is absent from the new container."""
    report = external_cutover_report(db)
    blockers = {name: report[name] for name in CUTOVER_BLOCKERS if report[name]}
    if blockers.get("execution_queue") or blockers.get("certified_queue"):
        print(json.dumps({"切换受阻": report}, ensure_ascii=False))
        raise RuntimeError("请先在旧版本完成或取消未结束的执行作业，再切换到 External。")
    if blockers.get("v1_pending_reviews"):
        print(json.dumps({"切换受阻": report}, ensure_ascii=False))
        raise RuntimeError("请先在旧版本处理 v1 待审直报，再切换到 External。")


def active_scoring(submission_id):
    return select(EvaluationJob.id).where(
        EvaluationJob.resource_id == submission_id, EvaluationJob.kind.in_(SCORING_JOBS),
        EvaluationJob.status == "running", EvaluationJob.lease_until > datetime.now(timezone.utc),
    ).exists()


def submission_scoring_status(db, submission):
    if submission.scoring_status == "pending" and db.scalar(select(active_scoring(submission.id))):
        return "scoring"
    return submission.scoring_status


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
    db.execute(insert(EvaluationJob).values(
        id=identifier, kind=kind, resource_id=submission_id, payload=payload,
        status="queued", fence=0, try_limit=3, created_at=datetime.now(timezone.utc),
    ).on_conflict_do_nothing(index_elements=["id"]))
    return identifier


def defer_publication(db, job, reason, *, now=None):
    """Retain a failed delivery for capped-backoff retry, without losing the score."""
    now = now or datetime.now(timezone.utc)
    delay = min(300, 2 ** min(job.fence, 8))
    return _update_owned(db, job, now, status="queued", lease_until=now + timedelta(seconds=delay),
                         payload={**job.payload, "export_status": "publication_failed", "last_error": reason})


def _claimable(now):
    return or_(and_(EvaluationJob.status == "queued",
                    or_(EvaluationJob.lease_until.is_(None), EvaluationJob.lease_until <= now)),
               and_(EvaluationJob.status == "running", EvaluationJob.lease_until <= now))


def claim(db, kinds, *, now=None, lease_seconds=LEASE_SECONDS):
    now = now or datetime.now(timezone.utc)
    statement = (
        select(EvaluationJob.id).where(EvaluationJob.kind.in_(kinds), _claimable(now))
        .order_by(EvaluationJob.created_at, EvaluationJob.id).limit(1)
    )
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


def _update_owned(db, job, now, **changes):
    # Check the fence and lease in the write itself, including terminal transitions.
    return db.scalar(
        update(EvaluationJob)
        .where(EvaluationJob.id == job.id, EvaluationJob.fence == job.fence,
               EvaluationJob.status == "running", EvaluationJob.lease_until > now)
        .values(**changes).execution_options(synchronize_session=False)
        .returning(EvaluationJob.id)
    ) is not None


def fenced(db, job, *, now=None):
    now = now or datetime.now(timezone.utc)
    return _update_owned(db, job, now, lease_until=now + timedelta(seconds=LEASE_SECONDS))


def finish(db, job, status="completed", *, now=None, payload=None):
    now = now or datetime.now(timezone.utc)
    changes = {"payload": payload} if payload is not None else {}
    if not _update_owned(db, job, now, status=status, lease_until=None, **changes):
        return False
    record_job_finished(db, job.id, now)
    return True


def record_job_finished(db, job_id, now):
    statement = insert(EvaluationJobTiming).values(job_id=job_id, finished_at=now)
    db.execute(statement.on_conflict_do_update(index_elements=["job_id"], set_={"finished_at": now}))
