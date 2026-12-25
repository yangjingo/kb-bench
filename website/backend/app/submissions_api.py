"""Review revisions, immutable reassessments, and derived leaderboard groups."""

from __future__ import annotations

import json
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from sqlalchemy import JSON, case, func, select, update
from sqlalchemy.exc import IntegrityError

from src.kb_core.bundle import manifest_digest
from src.kb_core.identity import digest

from .api import _invalidate
from .dataset_service import audit, dataset_record, page
from .db import get_db
from .evaluation_admission import QUEUE_LIMIT_RESPONSE, lock_admission, require_queue_capacity
from .evaluation_service import (
    MAX_MANAGED_BUNDLE, BundleReference, verify_bundle, _frozen_bank, _identifier, comparison_conditions,
    attempt_observations, latest_assessment_id, load_artifact, require_active_plan, summarize_resources,
)
from .evaluation_auth import authenticate, fail, operation_id, require
from .evaluation_queue import SCORING_JOBS, active_scoring, enqueue, enqueue_publication, record_event
from .evaluation_tracing import schedule_review_feedback
from .evidence_store import EvidenceUnavailable, archived_bundle_duration_ms, complete_duration_ms
from .models import (
    Assessment, AssessmentSet, EvaluationJob, EvaluationPlan, EvaluationSubmission, Submission, SubmissionArtifact,
    SubmissionReview,
)


router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)


class ReviewRequest(BaseModel):
    decision: str = Field(pattern="^(verify|reject)$")
    reason: str = Field(min_length=1, max_length=4096)
    assessment_set_id: str = Field(min_length=1, max_length=64)
    review_revision: int = Field(ge=0)


class RescoreRequest(BaseModel):
    verifier_version: str = Field(min_length=1, max_length=64)


class BoardGroup(BaseModel):
    board_id: str
    dataset: str
    dataset_digest: str
    task_list_digest: str
    profile: str
    profile_version: str
    repeat_count: int
    repeat_seeds: list[int] = Field(default_factory=list)
    budget: dict | None
    environment_protocol: str | None
    verifier_digest: str | None
    rules_digest: str
    partition: str
    visibility: str


class BoardGroups(BaseModel):
    items: list[BoardGroup]
    next_cursor: str | None


class BoardScore(BaseModel):
    model_config = ConfigDict(extra="allow")
    total: int
    passed: int
    overall: float
    complete: bool


class BoardLatency(BaseModel):
    p50: int | None
    p95: int | None
    observed: int
    expected: int


class BoardCost(BaseModel):
    total_cost: float | None
    currency: str | None
    pricing_version: str | None
    source: str | None
    measurement_scope: str | None


class BoardEntry(BaseModel):
    rank: int
    submission_id: str
    evaluation_id: str | None
    agent_config_id: str
    assessment_set_id: str
    model: str
    harness: str
    score_source: str
    review_status: str
    summary: BoardScore
    total_duration_ms: int | None = None
    latency_ms: BoardLatency | None
    cost: BoardCost | None


class BoardEntries(BaseModel):
    items: list[BoardEntry]
    next_cursor: str | None
    currencies: list[str]


# Avoid decoding the entire question bank for every list row. Scoring still loads the full plan.
PLAN_METADATA = func.json_remove(EvaluationPlan.snapshot, "$.tasks", "$.task_coverage", type_=JSON)
# 榜单只需要下列身份字段；一次性取出数组，避免为每个候选加载整份计划（含 agent_config 之外的字段）。
PLAN_FIELDS = (
    "dataset", "dataset_digest", "task_list_digest", "profile", "profile_version", "repeat_count",
    "repeat_seeds", "budget", "environment_protocol", "verifier_digest", "visibility",
    "scoring_rules_digest", "agent_config_id", "agent_config", "pricing",
)
PLAN_PATHS = tuple("$." + name for name in PLAN_FIELDS)


def _plan_view(value):
    return dict(zip(PLAN_FIELDS, json.loads(value)))


def _board_visible(principal):
    submission = EvaluationSubmission
    visible = submission.review_status == "verified"
    if principal.auth_kind == "session":
        visible = visible | ((submission.tenant == principal.tenant) & (submission.review_status != "rejected"))
    return visible


def _board_selected():
    submission = EvaluationSubmission
    return func.coalesce(func.nullif(submission.reviewed_set_id, ""), latest_assessment_id(submission.id))


def _board_allowed(principal, snapshot, trust_level, review_status, reviewed_set_id, tenant, rules_digest,
                   verifier_digest, complete):
    hidden = snapshot.get("visibility", "public") == "hidden"
    if not hidden:
        return True
    return (trust_level == "certified" and review_status == "verified" and bool(reviewed_set_id)
            and tenant == principal.tenant and principal.has("dataset:read")
            and snapshot.get("profile") == "certified" and complete
            and rules_digest == snapshot.get("scoring_rules_digest")
            and verifier_digest == snapshot.get("verifier_digest"))


def _board_conditions(snapshot, trust_level, rules_digest):
    conditions = {"dataset": snapshot["dataset"], **comparison_conditions(snapshot),
                  "partition": trust_level, "rules_digest": rules_digest}
    if snapshot.get("visibility", "public") == "hidden" or snapshot.get("repeat_seeds"):
        conditions["repeat_seeds"] = snapshot.get("repeat_seeds", [])
    return conditions


def _submissions(principal, snapshot=EvaluationPlan.snapshot):
    query = (select(EvaluationSubmission, snapshot).join(EvaluationPlan)
             .where(EvaluationSubmission.tenant == principal.tenant))
    if not principal.has("submission:review"):
        query = query.where(EvaluationSubmission.actor == principal.actor)
    if not principal.has("dataset:read"):
        query = query.where(func.coalesce(EvaluationPlan.snapshot["visibility"].as_string(), "public") != "hidden")
    return query


def _submission(db, submission_id, principal, *, detail=False):
    query = _views(principal).add_columns(SubmissionArtifact.manifest) if detail else _submissions(principal)
    record = db.execute(query.where(EvaluationSubmission.id == submission_id)).first()
    if not record:
        fail(404, "SUBMISSION_NOT_FOUND", "未找到提交")
    return record


def _views(principal):
    submission = EvaluationSubmission
    error = (select(EvaluationJob.payload).where(EvaluationJob.resource_id == submission.id,
                                                 EvaluationJob.kind.in_(SCORING_JOBS))
             .order_by(EvaluationJob.created_at.desc()).limit(1).scalar_subquery())
    return (_submissions(principal, PLAN_METADATA).add_columns(
        AssessmentSet, SubmissionArtifact.submission_id,
        case((submission.scoring_status == "pending", active_scoring(submission.id))),
        case((submission.scoring_status.in_(("retrying", "manual_review", "failed")), error)),
    ).outerjoin(AssessmentSet, AssessmentSet.id == latest_assessment_id(submission.id))
     .outerjoin(SubmissionArtifact, (SubmissionArtifact.submission_id == submission.id)
                & (SubmissionArtifact.tenant == submission.tenant)))


def _view(row, latest, active, payload):
    details = {k: payload[k] for k in ("judge_error", "task_id", "repeat_index") if payload and k in payload}
    return {
        **details, "submission_id": row.id, "plan_id": row.plan_id, "evaluation_id": row.evaluation_id,
        "status": "scoring" if active else row.scoring_status, "score_source": row.trust_level, "source": row.source,
        "review_status": row.review_status, "review_revision": row.review_revision,
        "reviewed_set_id": row.reviewed_set_id, "assessment_set_id": latest.id if latest else None,
        "summary": latest.summary if latest else None,
    }


@router.get("/submissions")
def list_submissions(status: str = "pending", cursor: str = "", limit: int = Query(50, ge=1, le=200),
                     submission_id: str | None = Query(None, min_length=1, max_length=64),
                     db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "submission:review")
    can_download = principal.has("eval:read") and principal.has("trace:read")
    statement = _views(principal).where(EvaluationSubmission.id > cursor).order_by(EvaluationSubmission.id)
    if status != "all":
        statement = statement.where(EvaluationSubmission.review_status == status)
    if submission_id is not None:
        statement = statement.where(EvaluationSubmission.id == submission_id)
    items = [{**_view(row, latest, active, payload), "dataset": snapshot["dataset"], "visibility": snapshot.get("visibility", "public"),
              "model": snapshot["agent_config"]["model"]["name"],
              "harness": snapshot["agent_config"]["harness"]["name"],
              "verifier_version": snapshot.get("verifier_version"),
              "submission_kind": snapshot.get("submission_kind", "answer"),
              "artifact_available": can_download and artifact_id is not None
              and snapshot.get("visibility", "public") == "public"}
             for row, snapshot, latest, artifact_id, active, payload in db.execute(statement.limit(limit + 1))]
    return page(items, cursor, limit, lambda item: item["submission_id"])


@router.get("/submissions/{submission_id}")
def submission_status(submission_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "eval:read")
    row, snapshot, latest, _, active, payload, manifest = _submission(db, submission_id, principal, detail=True)
    context = {key: snapshot.get(key) for key in ("dataset", "dataset_digest", "profile", "agent_config_id")}
    return {**_view(row, latest, active, payload), **context, "content_digest": (manifest or {}).get("content_digest")}


@router.get("/submissions/{submission_id}/artifact", response_class=Response,
            responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}})
def download_submission_artifact(submission_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "eval:read")
    require(principal, "trace:read")
    row, snapshot = _submission(db, submission_id, principal)
    if snapshot.get("visibility") == "hidden" and not (
        principal.has("submission:review") and principal.has("evidence:hidden:read")
    ):
        fail(404, "ARTIFACT_NOT_FOUND", "未找到可访问的证据原件")
    artifact = db.get(SubmissionArtifact, row.id)
    if not artifact or artifact.tenant != row.tenant:
        fail(404, "ARTIFACT_NOT_FOUND", "未找到可访问的证据原件")
    return Response(load_artifact(artifact), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{row.id}.zip"',
        "Cache-Control": "private, no-store",
        "ETag": f'"{artifact.sha256}"',
    })


@router.get("/submissions/{submission_id}/assessments")
def assessments(submission_id: str, response: Response, assessment_set_id: str = "",
                failed_only: bool = False, show_answers: bool = False, db=Depends(get_db),
                principal=Depends(authenticate)):
    require(principal, "eval:read")
    row, snapshot = _submission(db, submission_id, principal)
    if show_answers:
        require(principal, "answers:read")
        if snapshot.get("visibility") != "public" or snapshot.get("submission_kind") == "artifact":
            fail(404, "ANSWERS_NOT_AVAILABLE", "该提交没有可公开核对的标准答案")
        if row.scoring_status != "scored" or not assessment_set_id:
            fail(409, "ASSESSMENT_NOT_READY", "评分完成后才可查询指定评分版本的错题答案")
        response.headers["Cache-Control"] = "private, no-store"
    if not assessment_set_id:
        rows = db.scalars(select(AssessmentSet).where(AssessmentSet.submission_id == row.id)
                          .order_by(AssessmentSet.created_at, AssessmentSet.id))
        return {"items": [{"assessment_set_id": item.id, "verifier_digest": item.verifier_digest,
                           "rules_digest": item.rules_digest, "summary": item.summary} for item in rows]}
    assessment = db.get(AssessmentSet, assessment_set_id)
    if not assessment or assessment.submission_id != row.id:
        fail(404, "ASSESSMENT_NOT_FOUND", "未找到评分集合")
    items = []
    if snapshot.get("visibility", "public") == "public":
        scores = db.scalars(select(Assessment).where(Assessment.assessment_set_id == assessment.id)
                            .order_by(Assessment.task_id, Assessment.repeat_index))
        items = [{"task_id": item.task_id, "repeat_index": item.repeat_index, **item.outcome} for item in scores
                 if not (failed_only or show_answers) or not item.outcome["pass"]]
    if not show_answers:
        for item in items:
            item.pop("reason", None)
    if show_answers and items:
        artifact = db.get(SubmissionArtifact, row.id)
        if not artifact or artifact.tenant != row.tenant:
            fail(404, "ARTIFACT_NOT_FOUND", "未找到该提交的封存答卷")
        reference = BundleReference(plan_id=row.plan_id, upload_id=row.upload_id or "",
                                    manifest_digest=manifest_digest(artifact.manifest))
        trials = verify_bundle(load_artifact(artifact), reference, snapshot, limit=MAX_MANAGED_BUNDLE).trials
        bank = _frozen_bank(db, snapshot)
        for item in items:
            task, golden, _ = bank[item["task_id"]]
            trial = trials.get((item["task_id"], item["repeat_index"]), {})
            output = trial.get("output") or {}
            answer_available = item.get("terminal_status") == "completed" and "answer" in output
            item.update(question=task["question"], options=task.get("options"), model_answer=output.get("answer"),
                        standard_answer=golden.get("answer") if answer_available else None)
    report = {"assessment_set_id": assessment.id, "summary": assessment.summary, "items": items}
    if show_answers:
        report["answers_included"] = True
    return report


def _review_result(event):
    return {
        "submission_id": event.submission_id, "review_revision": event.revision,
        "assessment_set_id": event.assessment_set_id, "decision": event.decision, "reason": event.reason,
        "review_status": "verified" if event.decision == "verify" else "rejected",
    }


@router.post("/submissions/{submission_id}/review")
def review(submission_id: str, body: ReviewRequest, db=Depends(get_db),
           principal=Depends(authenticate), idempotency_key: str | None = Header(None)):
    require(principal, "submission:review")
    row, snapshot = _submission(db, submission_id, principal)
    if not body.reason.strip():
        fail(422, "REASON_REQUIRED", "审核需要有效理由")
    request_key = _identifier("req", f"{principal.identity}:review:{submission_id}:{idempotency_key}") if idempotency_key else None
    if request_key:
        prior = db.scalar(select(SubmissionReview).where(SubmissionReview.request_key == request_key))
        if prior:
            if (prior.revision - 1, prior.reason, prior.decision, prior.assessment_set_id) != (
                body.review_revision, body.reason, body.decision, body.assessment_set_id,
            ):
                fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定其他审核请求")
            return _review_result(prior)
    assessment = db.get(AssessmentSet, body.assessment_set_id)
    if not assessment or assessment.submission_id != row.id:
        fail(404, "ASSESSMENT_NOT_FOUND", "未找到评分集合")
    next_revision = body.review_revision + 1
    status = "verified" if body.decision == "verify" else "rejected"
    changed = db.execute(update(EvaluationSubmission).where(
        EvaluationSubmission.id == row.id, EvaluationSubmission.review_revision == body.review_revision,
    ).values(review_revision=next_revision, review_status=status, reviewed_set_id=assessment.id)
        .returning(EvaluationSubmission.id)).scalar_one_or_none()
    if not changed:
        fail(409, "REVIEW_REVISION_CONFLICT", "审核修订已更新")
    event = SubmissionReview(submission_id=row.id, revision=next_revision, assessment_set_id=assessment.id,
                             actor=principal.actor, decision=body.decision, reason=body.reason, request_key=request_key)
    db.add(event)
    schedule_review_feedback(db, row, assessment, next_revision, body.decision)
    if "judge" in snapshot and snapshot["visibility"] == "public":
        record_event(db, row.id, "review", next_revision, assessment_set_id=assessment.id,
                     review_revision=next_revision, decision=body.decision, reviewer_digest=digest(principal.identity))
    if (body.decision == "verify" and row.evaluation_id is None and row.trust_level == "server_verified"
            and snapshot["visibility"] == "public" and snapshot.get("submission_kind") != "artifact"):
        enqueue_publication(db, "client_trace", row.id, assessment.id, revision=next_revision)
    projected = db.get(Submission, row.id)
    if projected:
        projected.status, projected.verified = status, status == "verified"
        projected.overall = assessment.summary["overall"] / 100
    audit(db, principal, row.id, "submission.reviewed", revision=next_revision, assessment_set_id=assessment.id)
    db.commit()
    _invalidate()
    return _review_result(event)


@router.post("/submissions/{submission_id}/rescore", status_code=202, responses=QUEUE_LIMIT_RESPONSE)
def rescore(submission_id: str, body: RescoreRequest, db=Depends(get_db),
            principal=Depends(authenticate), idempotency_key: str | None = Header(None)):
    require(principal, "submission:review")
    limits = lock_admission(db)
    row, snapshot = _submission(db, submission_id, principal)
    require_active_plan(snapshot)
    if body.verifier_version != snapshot["verifier_version"]:
        fail(422, "VERIFIER_NOT_APPROVED", "该 Verifier 版本未注册")
    request_key = f"{principal.identity}:rescore:{row.id}:{idempotency_key}" if idempotency_key else None
    job_key = _identifier("rescore", request_key)
    kind = SCORING_JOBS[0]
    job_id = f"{kind}_{job_key}"
    job = db.get(EvaluationJob, job_id)
    if job is None and request_key is not None:
        job = db.get(EvaluationJob, f"{SCORING_JOBS[1]}_{job_key}")
    if job is None:
        recovering = row.scoring_status == "manual_review"
        if row.scoring_status != "scored" and not recovering:
            fail(409, "ASSESSMENT_PENDING", "需要已封存的作答和一次完整评分")
        require_queue_capacity(db, principal.tenant, limits)
        if recovering:
            changed = db.execute(update(EvaluationSubmission).where(
                EvaluationSubmission.id == row.id, EvaluationSubmission.scoring_status == "manual_review",
            ).values(scoring_status="pending"))
            if not changed.rowcount:
                fail(409, "ASSESSMENT_PENDING", "已有评分任务")
        operation = "retry" if recovering else "rescore"
        job = enqueue(db, kind, row.id, key=job_key, payload={"operation": operation, **body.model_dump()})
        audit(db, principal, row.id, "submission.rescore_requested", job_id=job_id)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            job = db.get(EvaluationJob, job_id)
            if job is None:
                raise
    return {"submission_id": row.id, "job_id": job.id, "status": job.status}


def _board_groups(db, dataset, profile, principal):
    """榜单分组只做 SQL DISTINCT，不把每个候选的完整计划加载到内存。"""
    query = (select(
        func.json_extract(EvaluationPlan.snapshot, *PLAN_PATHS).label("plan"),
        EvaluationSubmission.trust_level, EvaluationSubmission.review_status,
        EvaluationSubmission.reviewed_set_id, EvaluationSubmission.tenant,
        AssessmentSet.rules_digest, AssessmentSet.verifier_digest,
        func.json_extract(AssessmentSet.summary, "$.complete").label("complete"),
    ).join_from(EvaluationSubmission, EvaluationPlan)
     .join(AssessmentSet, AssessmentSet.id == _board_selected())
     .where(EvaluationSubmission.scoring_status == "scored", _board_visible(principal)).distinct())
    for key, value in (("dataset", dataset), ("profile", profile)):
        if value:
            query = query.where(EvaluationPlan.snapshot[key].as_string() == value)
    boards = {}
    for plan, trust, review, reviewed, tenant, rules, verifier, complete in db.execute(query):
        snapshot = _plan_view(plan)
        if not _board_allowed(principal, snapshot, trust, review, reviewed, tenant, rules, verifier, bool(complete)):
            continue
        conditions = _board_conditions(snapshot, trust, rules)
        board = {"board_id": "board_" + digest(conditions)[:32], **conditions,
                 "visibility": snapshot["visibility"]}
        boards[board["board_id"]] = board
    return [boards[key] for key in sorted(boards)]


@router.get("/leaderboards", response_model=BoardGroups, response_model_exclude_unset=True)
def list_boards(response: Response, dataset: str = "", profile: str = "", cursor: str = "",
                 limit: int = Query(50, ge=1, le=200),
                 db=Depends(get_db), principal=Depends(authenticate)):
    response.headers["Cache-Control"] = "private, no-store"
    if dataset:
        dataset_record(db, dataset, principal)
    return page(_board_groups(db, dataset, profile, principal), cursor, limit, lambda item: item["board_id"])


@router.get("/leaderboards/{board_id}/entries", response_model=BoardEntries)
def board_entries(board_id: str, response: Response, cursor: str = "", limit: int = Query(50, ge=1, le=200),
                  verified_only: bool = False, max_p95_ms: int | None = Query(None, ge=0),
                  max_total_duration_ms: int | None = Query(None, ge=0),
                  cost_currency: str | None = Query(None, pattern=r"^[A-Z]{3}$"),
                  max_total_cost: FiniteFloat | None = Query(None, ge=0),
                  db=Depends(get_db), principal=Depends(authenticate)):
    response.headers["Cache-Control"] = "private, no-store"
    if max_total_cost is not None and cost_currency is None:
        fail(422, "CURRENCY_REQUIRED", "费用上限需要指定计价币种")
    latest, priority, board_ids = {}, {}, {}
    query = (select(
        func.json_extract(EvaluationPlan.snapshot, *PLAN_PATHS).label("plan"),
        EvaluationSubmission.id, EvaluationSubmission.evaluation_id, EvaluationSubmission.trust_level,
        EvaluationSubmission.review_status, EvaluationSubmission.reviewed_set_id, EvaluationSubmission.created_at,
        EvaluationSubmission.tenant, AssessmentSet.id.label("assessment_id"), AssessmentSet.rules_digest,
        AssessmentSet.verifier_digest, AssessmentSet.summary,
    ).join_from(EvaluationSubmission, EvaluationPlan)
     .join(AssessmentSet, AssessmentSet.id == _board_selected())
     .where(EvaluationSubmission.scoring_status == "scored", _board_visible(principal)))
    signature_fields = ("dataset", "dataset_digest", "task_list_digest", "profile", "profile_version",
                        "repeat_count", "repeat_seeds", "budget", "environment_protocol", "verifier_digest",
                        "visibility")
    for row in db.execute(query):
        snapshot = _plan_view(row.plan)
        if not _board_allowed(principal, snapshot, row.trust_level, row.review_status, row.reviewed_set_id,
                              row.tenant, row.rules_digest, row.verifier_digest, bool(row.summary.get("complete"))):
            continue
        # 相同榜单条件只计算一次 board_id；1000 个提交通常只对应少量分组。
        (dataset, dataset_digest, task_list_digest, profile, profile_version, repeat_count, repeat_seeds,
         budget, environment_protocol, verifier_digest, visibility) = (
            snapshot.get(field) for field in signature_fields)
        signature = (dataset, dataset_digest, task_list_digest, profile, profile_version, repeat_count,
                     tuple(repeat_seeds or ()), json.dumps(budget, sort_keys=True) if budget else None,
                     environment_protocol, verifier_digest, visibility, row.trust_level, row.rules_digest)
        matched = board_ids.get(signature)
        if matched is None:
            conditions = _board_conditions(snapshot, row.trust_level, row.rules_digest)
            matched = "board_" + digest(conditions)[:32] == board_id
            board_ids[signature] = matched
        if not matched:
            continue
        config = snapshot["agent_config_id"]
        key = (row.review_status == "verified", row.summary["complete"], row.created_at, row.id)
        if config not in latest or key > priority[config]:
            latest[config] = (row, snapshot)
            priority[config] = key
    if not latest:
        fail(404, "BOARD_NOT_FOUND", "未找到该榜单组")
    ranked = sorted(latest.items(), key=lambda item: (-item[1][0].summary["passed"], item[1][0].id))
    observations = attempt_observations(db, [row.evaluation_id for row, _ in latest.values() if row.evaluation_id])
    legacy_ids = [row.id for row, _ in latest.values()
                  if row.evaluation_id is None and "total_duration_ms" not in row.summary]
    archives = {}
    if legacy_ids:
        archives = {record.submission_id: record for record in db.execute(
            select(SubmissionArtifact.submission_id, SubmissionArtifact.tenant,
                   SubmissionArtifact.sha256, SubmissionArtifact.size)
            .where(SubmissionArtifact.submission_id.in_(legacy_ids))
        )}
    currencies = set()
    items, last_passed, rank = [], None, 0
    for index, (config_id, (row, snapshot)) in enumerate(ranked, 1):
        if row.summary["passed"] != last_passed:
            rank = index
            last_passed = row.summary["passed"]
        latency = cost = None
        duration = row.summary.get("total_duration_ms")
        if row.evaluation_id in observations:
            attempts = observations[row.evaluation_id]
            duration = complete_duration_ms((attempt.get("latency_ms") for attempt in attempts), row.summary["total"])
            resource = summarize_resources(attempts, snapshot, row.summary["passed"])
            latency = {**resource["latency_ms"], "expected": resource["attempts"]}
            cost = resource["cost"]
            if cost["total_cost"] is not None:
                currencies.add(cost["currency"])
        elif archive := archives.get(row.id):
            try:
                duration = archived_bundle_duration_ms(
                    archive.tenant, archive.sha256, archive.size, row.summary["total"],
                )
            except (EvidenceUnavailable, BadZipFile, KeyError, TypeError, ValueError, OSError):
                duration = None
        if verified_only and row.review_status != "verified":
            continue
        if max_p95_ms is not None and (latency is None or latency["p95"] is None
                                      or latency["observed"] < latency["expected"] or latency["p95"] > max_p95_ms):
            continue
        if max_total_duration_ms is not None and (duration is None or duration > max_total_duration_ms):
            continue
        if cost_currency is not None and (cost is None or cost["total_cost"] is None or cost["currency"] != cost_currency
                                          or max_total_cost is not None and cost["total_cost"] > max_total_cost):
            continue
        config = snapshot["agent_config"]
        items.append({
            "rank": rank, "submission_id": row.id, "agent_config_id": config_id, "assessment_set_id": row.assessment_id,
            "evaluation_id": row.evaluation_id, "model": config["model"]["name"], "harness": config["harness"]["name"],
            "score_source": row.trust_level, "review_status": row.review_status, "summary": row.summary,
            "total_duration_ms": duration, "latency_ms": latency, "cost": cost,
            "_cursor": f"{row.summary['total'] - row.summary['passed']:010d}_{row.id}",
        })
    result = page(items, cursor, limit, lambda item: item["_cursor"])
    for item in result["items"]:
        item.pop("_cursor")
    return {**result, "currencies": sorted(currencies)}
