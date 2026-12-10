"""Managed evaluation lifecycle, private reports, and paired comparisons."""

from __future__ import annotations

from datetime import datetime, timezone
from math import ceil
import re
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from src.bench_cli.certified_runner import certified_binding
from src.bench_cli.transport import CliError
from src.kb_core.identity import digest
from src.kb_core.model_observation import redact_model_observation
from src.kb_core.tracing import redact_spans

from .datasets_api import audit, page
from .db import get_db
from .evaluation_admission import QUEUE_LIMIT_RESPONSE, lock_admission, require_queue_capacity
from .evaluation_api import (
    _identifier, _owned_plan, comparison_differences, expected_trials, latest_assessment, run_submission,
)
from .evaluation_auth import authenticate, fail, operation_id, owns, require
from .evaluation_pricing import attempt_costs
from .evaluation_queue import (
    CERTIFIED_JOBS, EXECUTION_JOBS, enqueue, execution_job_for, record_job_finished, submission_scoring_status,
)
from .models import (
    Assessment, AssessmentSet, Evaluation, EvaluationJob, EvaluationPlan, EvaluationSubmission, EvaluationTrial,
    RegisteredAgentConfig, TraceRef, TrialAttempt,
)


router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)
TERMINAL = frozenset({"completed", "failed", "cancelled"})
UNPAIRED_OUTCOMES = frozenset({"missing", "infra_error", "cancelled", "verifier_error"})


class RunRequest(BaseModel):
    plan_id: str = Field(min_length=1, max_length=64)


class ModelResolution(BaseModel):
    mode: Literal["floating", "fixed"]
    requested: str | None = None
    snapshot: str | None = None


class RegressionBaseline(BaseModel):
    evaluation_id: str
    assessment_set_id: str


class EvaluationView(BaseModel):
    evaluation_id: str
    plan_id: str
    agent_config_id: str
    expected_tasks: int
    expected_trials: int
    status: str
    model_resolution: ModelResolution | None = None
    regression_baseline: RegressionBaseline | None = None
    regression_max_drop_bps: int | None = None


class EvaluationCoverage(BaseModel):
    submitted: int
    expected: int
    rate: float


class EvidenceMetric(BaseModel):
    hits: int
    observed: int
    expected: int
    rate: float | None


class EvaluationSummary(BaseModel):
    model_config = ConfigDict(extra="allow")
    passed: int
    total: int
    overall: float
    coverage: EvaluationCoverage
    complete: bool
    citation: EvidenceMetric | None = None
    retrieval: EvidenceMetric | None = None


class FailedTrial(BaseModel):
    task_id: str
    repeat_index: int
    reason_code: str


class EvaluationResources(BaseModel):
    latency_ms: dict[str, int | None]
    tokens: dict[str, int | None]
    cost: dict
    attempts: int


class EvaluationReport(EvaluationView):
    visibility: Literal["public", "hidden"]
    scoring_status: str
    submission_id: str | None = None
    review_status: str | None = None
    reviewed_set_id: str | None = None
    review_revision: int | None = None
    assessment_set_id: str | None = None
    summary: EvaluationSummary | None = None
    resources: EvaluationResources | None = None
    failed_trials: list[FailedTrial] | None = None


class TrialView(BaseModel):
    trial_id: str
    task_id: str
    repeat_index: int
    status: str


class EvaluationTrials(BaseModel):
    items: list[TrialView]
    next_cursor: str | None


class TraceReference(BaseModel):
    trace_ref_id: str
    status: str
    mlflow_run_id: str | None
    mlflow_trace_id: str | None
    artifact_digest: str


class TraceSpan(BaseModel):
    kind: str
    duration_ms: int | None = None
    status: str | None = None


class AttemptObservation(BaseModel):
    invocation_id: str
    source: str
    requested_model: str | None
    response_model: str | None
    response_id: str | None
    started_at: str
    ended_at: str


class TrialAttemptView(BaseModel):
    execution_attempt: int
    status: str
    reason_code: str | None = None
    metrics: dict[str, int] | None = None
    spans: list[TraceSpan] | None = None
    model_observation: AttemptObservation | None = None
    trace: TraceReference | None


class TrialTrace(BaseModel):
    evaluation_id: str
    trial_id: str
    task_id: str
    repeat_index: int
    attempts: list[TrialAttemptView]


class ComparisonSide(EvaluationResources):
    id: str
    assessment_set_id: str
    assessment_verifier_digest: str
    assessment_rules_digest: str
    passed: int
    total: int
    overall: float
    coverage: EvaluationCoverage


class PairedTrialChange(BaseModel):
    task_id: str
    repeat_index: int
    direction: Literal["wrong_to_correct", "correct_to_wrong"]


class ComparisonChanges(BaseModel):
    items: list[PairedTrialChange]
    next_cursor: str | None


class RegressionGate(BaseModel):
    status: Literal["passed", "failed", "unavailable"]
    max_drop_bps: int
    reason_code: str | None = None


class Comparison(BaseModel):
    base: ComparisonSide
    candidate: ComparisonSide
    comparable: bool
    cost_comparable: bool
    differences: list[str]
    common_tasks: int
    paired_samples: int
    paired_delta: float | None
    wrong_to_correct: int | None
    correct_to_wrong: int | None
    trial_changes: ComparisonChanges | None
    regression_gate: RegressionGate | None = None


def run_view(run, snapshot):
    return {
        "evaluation_id": run.id, "plan_id": run.plan_id, "agent_config_id": snapshot["agent_config_id"],
        "expected_tasks": snapshot["expected_tasks"], "expected_trials": snapshot["expected_trials"],
        "status": run.status, "model_resolution": snapshot.get("model_resolution", {
            "mode": "floating", "requested": snapshot["agent_config"]["model"]["snapshot"],
        }),
        "regression_baseline": snapshot.get("regression_baseline"),
        "regression_max_drop_bps": snapshot.get("regression_max_drop_bps"),
    }


def read_run(db, evaluation_id, principal, *, scope="eval:read", write=False):
    require(principal, scope)
    run = db.get(Evaluation, evaluation_id)
    if not run or not owns(principal, {"tenant": run.tenant, "actor": run.actor}) or write and run.actor != principal.actor:
        fail(404, "EVALUATION_NOT_FOUND", "未找到该评测")
    snapshot = db.get(EvaluationPlan, run.plan_id).snapshot
    if snapshot.get("visibility") == "hidden" and not principal.has("dataset:read"):
        fail(404, "EVALUATION_NOT_FOUND", "未找到该评测")
    return run, snapshot


@router.post("/evaluations", status_code=202, response_model=EvaluationView, responses=QUEUE_LIMIT_RESPONSE)
def create_evaluation(body: RunRequest, request: Request, response: Response, db=Depends(get_db),
                      principal=Depends(authenticate), idempotency_key: str | None = Header(None)):
    require(principal, "eval:run")
    limits = lock_admission(db, principal.tenant)
    key = f"{principal.identity}:{idempotency_key}" if idempotency_key else None
    evaluation_id = _identifier("eval", key)
    run = db.get(Evaluation, evaluation_id)
    if run and run.plan_id != body.plan_id:
        fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定其他评测计划")
    snapshot = _owned_plan(db, body.plan_id, principal, active=run is None, write=True)
    if snapshot.get("execution_mode") != "managed":
        fail(409, "MANAGED_PLAN_REQUIRED", "需要受控执行计划")
    hidden = snapshot["visibility"] == "hidden"
    if hidden:
        require(principal, "certified:run")
    if run is None:
        if hidden:
            try:
                _, binding = certified_binding(snapshot["agent_config"], principal.tenant)
            except CliError as error:
                fail(503, error.code, str(error))
            if binding != snapshot.get("certified_binding"):
                fail(409, "CERTIFIED_RUNTIME_CHANGED", "当前认证运行环境与冻结计划不符")
        require_queue_capacity(db, principal.tenant, limits)
        run = Evaluation(id=evaluation_id, plan_id=body.plan_id, tenant=principal.tenant, actor=principal.actor)
        try:
            db.add(run)
            db.flush()
            db.add_all([
                EvaluationTrial(id=_identifier("trial", digest([evaluation_id, task_id, repeat])),
                                evaluation_id=evaluation_id, task_id=task_id, repeat_index=repeat)
                for task_id, repeat in expected_trials(snapshot)
            ])
            enqueue(db, execution_job_for(snapshot), evaluation_id)
            audit(db, principal, evaluation_id, "evaluation.created", plan_id=body.plan_id)
            db.commit()
        except IntegrityError:
            db.rollback()
            run = db.get(Evaluation, evaluation_id)
            if run is None:
                raise
            if run.plan_id != body.plan_id:
                fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定其他评测计划")
    response.headers["Location"] = str(request.url_for("get_evaluation", evaluation_id=run.id))
    return run_view(run, snapshot)


def _assessment_rows(db, assessment):
    rows = db.scalars(select(Assessment).where(Assessment.assessment_set_id == assessment.id)
                      .order_by(Assessment.task_id, Assessment.repeat_index))
    return {(row.task_id, row.repeat_index): row.outcome for row in rows}


def attempt_observations(db, evaluation_ids):
    observations = {identifier: [] for identifier in evaluation_ids}
    if observations:
        statement = (select(EvaluationTrial.evaluation_id, TrialAttempt.detail).join(EvaluationTrial)
                     .where(EvaluationTrial.evaluation_id.in_(observations)))
        for identifier, detail in db.execute(statement):
            observations[identifier].append(detail.get("metrics", {}))
    return observations


def summarize_resources(observations, snapshot, passed):
    latency = sorted(row["latency_ms"] for row in observations if "latency_ms" in row)
    inputs = [row["input_tokens"] for row in observations if "input_tokens" in row]
    outputs = [row["output_tokens"] for row in observations if "output_tokens" in row]
    return {
        "latency_ms": {"p50": latency[ceil(len(latency) * 0.50) - 1] if latency else None,
                       "p95": latency[ceil(len(latency) * 0.95) - 1] if latency else None,
                       "observed": len(latency)},
        "tokens": {"input": sum(inputs) if inputs else None, "output": sum(outputs) if outputs else None,
                   "input_observations": len(inputs), "output_observations": len(outputs)},
        "cost": attempt_costs(snapshot.get("pricing"), observations, passed),
        "attempts": len(observations),
    }


def _resources(db, evaluation_id, snapshot, passed):
    return summarize_resources(attempt_observations(db, [evaluation_id])[evaluation_id], snapshot, passed)


def _comparison_side(identifier, assessment, resources):
    return {
        "id": identifier, "assessment_set_id": assessment.id,
        "assessment_verifier_digest": assessment.verifier_digest, "assessment_rules_digest": assessment.rules_digest,
        **{key: assessment.summary[key] for key in ("passed", "total", "overall", "coverage")}, **resources,
    }


def _comparison_changes(base, candidate, changes, cursor, limit):
    def cursor_for(key):
        return digest([base.id, candidate.id, *key])

    if cursor:
        offset = next((index + 1 for index, key in enumerate(changes) if cursor_for(key) == cursor), None)
        if offset is None:
            fail(409, "COMPARISON_CURSOR_STALE", "评分版本或对比范围已变更，请从第一页重新查询")
    else:
        offset = 0
    keys = list(changes)[offset:offset + limit]
    return {
        "items": [{"task_id": task, "repeat_index": repeat, "direction": changes[(task, repeat)]}
                  for task, repeat in keys],
        "next_cursor": cursor_for(keys[-1]) if offset + len(keys) < len(changes) else None,
    }


def _regression_gate(plan, run, candidate, matches_baseline, comparable, count, net_change):
    if plan["profile"] != "regression":
        return None
    gate = {"max_drop_bps": plan.get("regression_max_drop_bps", 0)}
    if not matches_baseline:
        reason = "REGRESSION_BASELINE_MISMATCH" if plan.get("regression_baseline") else "REGRESSION_BASELINE_REQUIRED"
        return {**gate, "status": "unavailable", "reason_code": reason}
    if not comparable:
        return {**gate, "status": "unavailable", "reason_code": "INCOMPARABLE_EVALUATIONS"}
    if run.status != "completed" or not candidate.summary["complete"] or count != plan["expected_trials"]:
        return {**gate, "status": "unavailable", "reason_code": "REGRESSION_COVERAGE_INCOMPLETE"}
    passed = net_change * 10000 >= -gate["max_drop_bps"] * count
    return {**gate, "status": "passed" if passed else "failed", "reason_code": None if passed else "REGRESSION_GATE_FAILED"}


@router.get("/evaluations/compare", response_model=Comparison)
def compare_evaluations(candidate: str, response: Response, base: str | None = Query(None, min_length=1, max_length=64),
                        cursor: str = Query("", max_length=64),
                        limit: int = Query(50, ge=1, le=200), db=Depends(get_db), principal=Depends(authenticate)):
    right, candidate_plan = read_run(db, candidate, principal)
    pinned = candidate_plan.get("regression_baseline")
    if base is None:
        if not pinned:
            fail(409, "REGRESSION_BASELINE_REQUIRED", "请指定对比基线，或使用已固定基线的回归计划")
        base = pinned["evaluation_id"]
    left, base_plan = read_run(db, base, principal)
    response.headers["Cache-Control"] = "private, no-store"
    differences = comparison_differences(base_plan, candidate_plan)
    baseline_submission = run_submission(db, left.id)
    matches_baseline = pinned is not None and pinned["evaluation_id"] == base
    if matches_baseline:
        a = db.get(AssessmentSet, pinned["assessment_set_id"])
        if not a or not baseline_submission or a.submission_id != baseline_submission.id:
            fail(409, "REGRESSION_BASELINE_UNAVAILABLE", "回归计划固定的评分版本不可用")
    else:
        a = latest_assessment(db, baseline_submission)
    b = latest_assessment(db, run_submission(db, right.id))
    if a is None or b is None:
        fail(409, "ASSESSMENT_PENDING", "双方评测需要完成评分")
    if a.verifier_digest != b.verifier_digest:
        differences.append("assessment_verifier_digest")
    if a.rules_digest != b.rules_digest:
        differences.append("assessment_rules_digest")
    x, y = _assessment_rows(db, a), _assessment_rows(db, b)
    paired = [key for key in sorted(x.keys() & y.keys())
              if x[key]["terminal_status"] not in UNPAIRED_OUTCOMES
              and y[key]["terminal_status"] not in UNPAIRED_OUTCOMES]
    comparable = not differences and bool(paired)
    changes = {key: "wrong_to_correct" if y[key]["pass"] else "correct_to_wrong"
               for key in paired if x[key]["pass"] != y[key]["pass"]} if comparable else {}
    improved = sum(direction == "wrong_to_correct" for direction in changes.values()) if comparable else None
    regressed = len(changes) - improved if comparable else None
    net_change = improved - regressed if comparable else 0
    public_pair = base_plan["visibility"] == candidate_plan["visibility"] == "public"
    changed_trials = _comparison_changes(a, b, changes, cursor, limit) if comparable and public_pair else None
    if cursor and changed_trials is None:
        fail(409, "COMPARISON_CURSOR_STALE", "此对比的逐题分页已不可用")
    base_resources = _resources(db, left.id, base_plan, a.summary["passed"])
    candidate_resources = _resources(db, right.id, candidate_plan, b.summary["passed"])
    base_cost, candidate_cost = base_resources["cost"], candidate_resources["cost"]
    return {
        "base": _comparison_side(base, a, base_resources), "candidate": _comparison_side(candidate, b, candidate_resources),
        "comparable": comparable, "differences": differences, "common_tasks": len({task for task, _ in paired}),
        "paired_samples": len(paired) if comparable else 0,
        "cost_comparable": (comparable and base_cost["total_cost"] is not None
                            and candidate_cost["total_cost"] is not None
                            and base_cost["currency"] == candidate_cost["currency"]
                            and base_cost["measurement_scope"] == candidate_cost["measurement_scope"]),
        "paired_delta": net_change / len(paired) if comparable else None,
        "wrong_to_correct": improved, "correct_to_wrong": regressed, "trial_changes": changed_trials,
        "regression_gate": _regression_gate(candidate_plan, right, b, matches_baseline, comparable, len(paired), net_change),
    }


@router.get("/evaluations/{evaluation_id}", name="get_evaluation", response_model=EvaluationView)
def get_evaluation(evaluation_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    run, snapshot = read_run(db, evaluation_id, principal)
    return run_view(run, snapshot)


@router.post("/evaluations/{evaluation_id}/cancel", response_model=EvaluationView)
def cancel_evaluation(evaluation_id: str, response: Response, db=Depends(get_db), principal=Depends(authenticate)):
    run, snapshot = read_run(db, evaluation_id, principal, scope="eval:run", write=True)
    if run.status not in TERMINAL:
        # Acquire the queue row before the evaluation row, matching Worker lock order.
        execution = (EvaluationJob.resource_id == run.id, EvaluationJob.kind.in_((*EXECUTION_JOBS, *CERTIFIED_JOBS)))
        db.execute(update(EvaluationJob).where(*execution)
                   .values(fence=EvaluationJob.fence))
        db.refresh(run)
        if run.status == "queued":
            run.status = "cancelled"
            cancelled = db.scalars(update(EvaluationJob).where(*execution).values(status="cancelled", lease_until=None)
                                   .returning(EvaluationJob.id))
            now = datetime.now(timezone.utc)
            for job_id in cancelled:
                record_job_finished(db, job_id, now)
            response.status_code = 202
        elif run.status in {"running", "cancel_requested"}:
            run.status = "cancel_requested"
            response.status_code = 202
        if response.status_code == 202:
            audit(db, principal, run.id, "evaluation.cancel_requested")
        db.commit()
    return run_view(run, snapshot)


@router.get("/evaluations/{evaluation_id}/results", response_model=EvaluationReport, response_model_exclude_unset=True)
def evaluation_results(evaluation_id: str, response: Response, failed_only: bool = False, db=Depends(get_db),
                       principal=Depends(authenticate)):
    run, snapshot = read_run(db, evaluation_id, principal)
    response.headers["Cache-Control"] = "private, no-store"
    submission = run_submission(db, run.id)
    assessment = latest_assessment(db, submission)
    view = {**run_view(run, snapshot), "visibility": snapshot["visibility"]}
    if submission:
        view.update(submission_id=submission.id, review_status=submission.review_status,
                    reviewed_set_id=submission.reviewed_set_id, review_revision=submission.review_revision)
    if assessment is None:
        default_status = "not_applicable" if run.status == "cancelled" else "pending"
        scoring_status = submission_scoring_status(db, submission) if submission else default_status
        return {**view, "scoring_status": scoring_status}
    view.update(scoring_status="scored", assessment_set_id=assessment.id, summary=assessment.summary,
                resources=_resources(db, run.id, snapshot, assessment.summary["passed"]))
    if failed_only and snapshot["visibility"] == "public":
        view["failed_trials"] = [
            {"task_id": task, "repeat_index": repeat, "reason_code": outcome["reason_code"]}
            for (task, repeat), outcome in _assessment_rows(db, assessment).items() if not outcome["pass"]
        ]
    return view


@router.get("/evaluations/{evaluation_id}/trials", response_model=EvaluationTrials)
def evaluation_trials(evaluation_id: str, response: Response, task_id: str = "", repeat_index: int | None = None, cursor: str = "",
                      limit: int = Query(50, ge=1, le=200), db=Depends(get_db), principal=Depends(authenticate)):
    run, snapshot = read_run(db, evaluation_id, principal)
    response.headers["Cache-Control"] = "private, no-store"
    if snapshot["visibility"] == "hidden":
        return {"items": [], "next_cursor": None}
    statement = select(EvaluationTrial).where(EvaluationTrial.evaluation_id == run.id).order_by(EvaluationTrial.id)
    if task_id:
        statement = statement.where(EvaluationTrial.task_id == task_id)
    if repeat_index is not None:
        statement = statement.where(EvaluationTrial.repeat_index == repeat_index)
    items = [{"trial_id": row.id, "task_id": row.task_id, "repeat_index": row.repeat_index,
              "status": row.outcome["status"] if row.outcome else "queued"} for row in db.scalars(statement)]
    return page(items, cursor, limit, lambda item: item["trial_id"])


@router.get("/trials/{trial_id}/trace", response_model=TrialTrace, response_model_exclude_unset=True)
def trial_trace(trial_id: str, response: Response, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "trace:read")
    trial = db.get(EvaluationTrial, trial_id)
    if trial is None:
        fail(404, "TRIAL_NOT_FOUND", "未找到该 Trial")
    run, snapshot = read_run(db, trial.evaluation_id, principal)
    if snapshot["visibility"] == "hidden":
        fail(404, "TRIAL_NOT_FOUND", "未找到该 Trial")
    response.headers["Cache-Control"] = "private, no-store"
    attempts = db.scalars(select(TrialAttempt).where(TrialAttempt.trial_id == trial.id).order_by(TrialAttempt.attempt))
    exports = {ref.attempt: ref for ref in db.scalars(select(TraceRef).where(TraceRef.trial_id == trial.id))}
    return {
        "evaluation_id": run.id, "trial_id": trial.id, "task_id": trial.task_id, "repeat_index": trial.repeat_index,
        "attempts": [{"execution_attempt": attempt.attempt, "status": attempt.status,
                      **_trace_attempt_details(attempt.detail), "trace": _trace_view(exports.get(attempt.attempt))}
                     for attempt in attempts],
    }


def _trace_attempt_details(detail):
    reason = detail.get("reason_code")
    result = {"reason_code": reason} if isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", reason) else {}
    if isinstance(detail.get("metrics"), dict):
        result["metrics"] = {name: value for name, value in detail["metrics"].items()
                             if name in {"input_tokens", "output_tokens", "latency_ms"} and type(value) is int and value >= 0}
    if spans := redact_spans(detail.get("spans")):
        result["spans"] = spans
    if model_observation := redact_model_observation(detail.get("model_observation")):
        result["model_observation"] = model_observation
    return result


def _trace_view(ref):
    if not ref:
        return None
    return {"trace_ref_id": ref.id, "status": ref.export_status, "mlflow_run_id": ref.target_run,
            "mlflow_trace_id": ref.target_trace, "artifact_digest": ref.artifact_digest}


@router.get("/agent-configs/{config_id}")
def agent_config(config_id: str, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "eval:read")
    config = db.get(RegisteredAgentConfig, config_id)
    plans = db.scalars(select(EvaluationPlan.snapshot))
    if config is None or not any(plan.get("agent_config_id") == config_id and owns(principal, plan)
                                 and (plan.get("visibility") != "hidden" or principal.has("dataset:read"))
                                 for plan in plans):
        fail(404, "AGENT_CONFIG_NOT_FOUND", "未找到该配置")
    return {"agent_config_id": config_id, "agent_config": config.content}
