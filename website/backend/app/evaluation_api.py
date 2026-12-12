"""Frozen Demo950 plans, evidence validation, and score projection."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError

from src.kb_core.bundle import QUERY_FIELDS
from src.harness.certified_runner import certified_binding
from src.harness.subprocess_runner import binding_for
from src.kb_core.identity import agent_identity, digest, public_config
from src.kb_core.llm_judge import JUDGE_VERSION, JudgeConfig, JudgeUnavailable
from src.kb_core.verifier import RULE_DIGEST, RULE_VERSION
from src.kb_core.errors import BenchmarkError

from .dataset_service import (
    accepted_task_ids, bytes_digest as _digest, dataset_record, public_tasks,
)
from .db import get_db
from .evaluation_admission import QUEUE_LIMIT_RESPONSE, lock_admission, require_queue_capacity
from .evaluation_auth import authenticate, fail as _fail, operation_id, owns, require
from .evaluation_knowledge import retrieval_binding
from .evaluation_pricing import estimated_cost, plan_pricing
from .evaluation_queue import SCORING_JOBS, enqueue
from .models import (
    Evaluation, EvaluationPlan, EvaluationRequestKey, EvaluationSubmission, EvidenceUpload, RegisteredAgentConfig,
)
from .evaluation_service import (
    HASH, MAX_UPLOAD, BundleReference, _bundle_rows, _identifier, _owned_plan, _uploaded_archive, archive_submission,
    comparison_differences, latest_assessment, run_submission, score_submission,
)
from .submission_quota import consume_submission_slot

router = APIRouter(prefix="/api/v2", generate_unique_id_function=operation_id)


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1, max_length=120)
    provider: str = Field(min_length=1)
    snapshot: str = Field(min_length=1, max_length=120)


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(min_length=1, max_length=120)
    revision: str = Field(min_length=1, max_length=70)
    adapter: str = Field(min_length=1, max_length=70)


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["agent_config/v2"]
    model: ModelConfig
    harness: HarnessConfig


class PlanRequest(BaseModel):
    dataset: str
    profile: Literal["smoke", "capability", "regression", "full", "certified"]
    execution_mode: Literal["local", "managed", "external"]
    agent_config: AgentConfig
    filters: dict[str, str | list[str]] = Field(default_factory=dict, max_length=3)
    dry_run: bool = False
    baseline_evaluation_id: str | None = Field(default=None, min_length=1, max_length=64)
    repeat_count: int | None = Field(default=None, strict=True, ge=1, le=20)
    seed: int | None = Field(default=None, strict=True, ge=0, le=2**31 - 20)


class UploadRequest(BaseModel):
    plan_id: str
    manifest_digest: str = Field(pattern=HASH)
    size: int = Field(gt=0, le=MAX_UPLOAD)
    sha256: str = Field(pattern=HASH)
    content_type: Literal["application/zip"]


def _insert(db, model, row):
    saved = db.get(model, row.id)
    if saved is None:
        db.add(row)
        try:
            db.commit()
            return row
        except IntegrityError:
            db.rollback()
            saved = db.get(model, row.id)
            if saved is None:
                raise
    return saved


PLAN_TTL = timedelta(days=7)
PROFILE_VERSION = "knowledge/1"
SENSITIVE_CONFIG = {"api_key", "token", "password", "secret", "authorization", "cookie"}


def _freeze_regression_baseline(db, principal, identifier, snapshot):
    base = db.get(Evaluation, identifier)
    if not base or not owns(principal, {"tenant": base.tenant, "actor": base.actor}):
        _fail(404, "EVALUATION_NOT_FOUND", "未找到该评测")
    baseline_plan = db.get(EvaluationPlan, base.plan_id).snapshot
    if baseline_plan["visibility"] == "hidden" and not principal.has("dataset:read"):
        _fail(404, "EVALUATION_NOT_FOUND", "未找到该评测")
    submission = run_submission(db, base.id)
    score = latest_assessment(db, submission)
    if not score or base.status != "completed" or not score.summary["complete"]:
        _fail(409, "REGRESSION_BASELINE_INCOMPLETE", "回归基线需要已完成且覆盖完整的评分")
    if (comparison_differences(baseline_plan, snapshot) or score.verifier_digest != snapshot["verifier_digest"]
            or score.rules_digest != snapshot["scoring_rules_digest"]):
        _fail(409, "REGRESSION_BASELINE_INCOMPATIBLE", "基线与回归计划的任务、预算、环境或评分口径不同")
    return {"evaluation_id": base.id, "assessment_set_id": score.id}


def _validate_config(config):
    if isinstance(config, list):
        for value in config:
            _validate_config(value)
    if isinstance(config, dict):
        if any(key.casefold().replace("-", "_") in SENSITIVE_CONFIG for key in config):
            _fail(422, "CONFIG_CONTAINS_CREDENTIAL", "配置必须使用凭据引用")
        for value in config.values():
            _validate_config(value)


def _select_tasks(tasks, profile, filters, config):
    if profile == "smoke":
        return tasks[:config["smoke_count"]]
    if profile == "regression":
        by_id = {task["id"]: task for task in tasks}
        return [by_id[task_id] for task_id in config["regression_tasks"]]
    if profile == "capability":
        selections = {name: [value] if isinstance(value, str) else value for name, value in filters.items()}
        return [task for task in tasks if all(task.get(name) in values for name, values in selections.items())]
    return tasks


def _plan_view(snapshot):
    private = {"actor", "tenant", "task_coverage"}
    return {key: value for key, value in snapshot.items() if key not in private}


@router.post("/evaluations/plan")
def plan(body: PlanRequest, response: Response, db=Depends(get_db), principal=Depends(authenticate),
         idempotency_key: str | None = Header(None)):
    require(principal, "eval:run")
    if body.baseline_evaluation_id:
        if body.profile != "regression" or body.execution_mode != "managed":
            _fail(422, "INVALID_REGRESSION_BASELINE", "基线仅用于受控回归计划")
        require(principal, "eval:read")
    config = body.agent_config.model_dump()
    _validate_config(config)
    try:
        config_id = agent_identity(config)
        payload = body.model_dump(mode="json")
        for field in ("baseline_evaluation_id", "repeat_count", "seed"):
            if payload[field] is None:
                payload.pop(field)
        fingerprint = digest(payload)
    except (ValueError, UnicodeError, RecursionError):
        _fail(422, "INVALID_AGENT_CONFIG", "配置或过滤条件无法生成稳定标识")
    plan_id = _identifier("plan", f"{principal.identity}:{idempotency_key}" if idempotency_key else None)
    previous = None if body.dry_run else db.get(EvaluationPlan, plan_id)
    if previous:
        if previous.snapshot.get("visibility") == "hidden":
            require(principal, "dataset:read")
            require(principal, "certified:run")
            if os.environ.get("KB_DEPLOYMENT_MODE") == "single":
                _fail(503, "CERTIFIED_ISOLATION_REQUIRED", "默认单容器不接受认证计划")
        if previous.request_digest != fingerprint:
            _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定不同计划")
        response.status_code = 201
        return _plan_view(previous.snapshot)
    info, registered = dataset_record(db, body.dataset, principal)
    if info["status"] != "frozen":
        _fail(409, "DATASET_NOT_FROZEN", "新计划需要可用的冻结版本")
    hidden = info["visibility"] == "hidden"
    judge_mode = os.getenv("KB_JUDGE_MODE", "objective")
    if judge_mode == "online" and info["visibility"] != "public":
        _fail(403, "JUDGE_VISIBILITY_DENIED", "在线裁判仅支持公开题集")
    if hidden and os.environ.get("KB_DEPLOYMENT_MODE") == "single":
        require(principal, "certified:run")
        _fail(503, "CERTIFIED_ISOLATION_REQUIRED", "默认单容器仅支持公开受信评测；认证执行需要隔离部署")
    if hidden != (body.profile == "certified") or hidden and body.execution_mode != "managed":
        _fail(422, "INVALID_CERTIFIED_PLAN", "certified 只适用于受控执行的隐藏集")
    if hidden and (body.repeat_count is not None or body.seed is not None):
        _fail(422, "INVALID_CERTIFIED_PLAN", "certified 使用冻结配置中的重复次数和种子")
    if set(body.filters) - {"difficulty", "question_type", "domain"} or body.filters and body.profile != "capability":
        _fail(422, "INVALID_FILTER", "capability 可按难度、题型或领域过滤")
    runner_binding = None
    certification = None
    admission = None
    profile_config = registered.profile_config if registered else {"smoke_count": 5, "repeat": 1,
                                                                    "regression_tasks": []}
    profile_config_digest = registered.manifest.get("profile_config_digest") if registered else None
    if profile_config_digest and digest(profile_config) != profile_config_digest:
        _fail(409, "PROFILE_DIGEST_MISMATCH", "Profile 配置与冻结清单的摘要不符")
    if hidden:
        require(principal, "certified:run")
        try:
            _, certification = certified_binding(config, principal.tenant)
        except BenchmarkError as error:
            if not body.dry_run:
                _fail(422 if error.code == "CERTIFIED_CONFIG_NOT_APPROVED" else 503, error.code, str(error))
            admission = {"ready": False, "reason_code": error.code}
        scope = accepted_task_ids(db, body.dataset)
    else:
        if body.execution_mode in ("local", "managed"):
            runner_binding = _require_runner_config(config)
        selected = _select_tasks(public_tasks(db, body.dataset), body.profile, body.filters, profile_config)
        scope = [task["id"] for task in selected]
    if not scope:
        _fail(422, "NO_PLANNED_TASKS", "该 Profile 和过滤条件没有选中题目")
    try:
        knowledge_binding = retrieval_binding(config, info.get("knowledge_snapshot"), body.execution_mode)
    except BenchmarkError as error:
        _fail(422, error.code, str(error))
    repeats = body.repeat_count or (1 if body.profile == "smoke" else profile_config["repeat"])
    timeout = profile_config.get("trial_timeout_s", 150)
    if body.profile == "smoke":
        timeout = min(timeout, 60)
    seeds = profile_config.get("repeat_seeds", [])[:repeats]
    if body.seed is not None:
        if runner_binding is None:
            _fail(422, "RUNNER_SEED_NOT_SUPPORTED", "当前运行器不支持显式种子")
        seeds = list(range(body.seed, body.seed + repeats))
    elif body.repeat_count is not None and seeds and len(seeds) < repeats:
        _fail(422, "REPEAT_SEEDS_REQUIRED", "冻结种子数少于请求的重复次数，请显式指定 --seed")
    token_limit = profile_config.get("trial_token_limit")
    if not hidden and (seeds or token_limit) and body.execution_mode != "external" and not runner_binding:
        _fail(422, "RUNNER_BUDGET_NOT_SUPPORTED", "该运行器没有注册种子或 token 预算支持")
    expected = len(scope) * repeats
    attempt_limit = 2 if body.execution_mode == "managed" else 1
    pricing = plan_pricing(config["model"])
    estimate, estimate_reason = estimated_cost(pricing, token_limit, expected, attempt_limit)
    snapshot = {
        "dataset": body.dataset, "dataset_digest": info["dataset_digest"], "profile": body.profile,
        "profile_version": PROFILE_VERSION, "visibility": info["visibility"], "execution_mode": body.execution_mode,
        "agent_config_id": config_id, "agent_config": config, "expected_trials": expected,
        "expected_tasks": len(scope), "filters": body.filters, "repeat_count": repeats, "repeat_seeds": seeds,
        "timeout_s": timeout, "task_list_digest": digest(scope), "verifier_version": RULE_VERSION,
        "verifier_digest": RULE_DIGEST, "scoring_rules_digest": info.get("scoring_rules_digest"),
        "budget": {"concurrency": 1, "attempt_limit": attempt_limit, "timeout_s": timeout,
                   "estimated_cost": estimate, "estimate_reason": estimate_reason},
        "model_resolution": {"mode": "floating", "requested": config["model"]["snapshot"]},
        "environment_protocol": runner_binding["environment"] if runner_binding else (
            "pi-process/raw-task/1" if body.execution_mode in ("local", "managed") else "external"
        ),
        "expires_at": (datetime.now(timezone.utc) + PLAN_TTL).isoformat(),
        "task_coverage": scope, "tenant": principal.tenant, "actor": principal.actor,
    }
    if judge_mode == "online":
        try:
            binding = JudgeConfig.from_env().binding()
        except JudgeUnavailable:
            _fail(503, "JUDGE_NOT_CONFIGURED", "请检查在线裁判模型与网关配置")
        snapshot.update(judge=binding, verifier_version=JUDGE_VERSION, verifier_digest=digest(binding))
    elif judge_mode != "objective":
        _fail(503, "INVALID_JUDGE_MODE", "未知裁判模式")
    if pricing:
        snapshot["pricing"] = pricing
    if token_limit is not None:
        snapshot["budget"]["trial_token_limit"] = token_limit
    if runner_binding:
        snapshot["runner_binding"] = runner_binding
    if knowledge_binding:
        snapshot["retrieval_binding"] = knowledge_binding
    if body.profile == "regression":
        snapshot["regression_max_drop_bps"] = profile_config.get("regression_max_drop_bps", 0)
        if body.baseline_evaluation_id:
            snapshot["regression_baseline"] = _freeze_regression_baseline(db, principal, body.baseline_evaluation_id, snapshot)
    if hidden:
        snapshot["admission"] = admission or {"ready": True}
        snapshot["environment_protocol"] = certification and f"{certification['protocol']}:{certification['environment']}"
        if certification:
            snapshot["certified_binding"] = certification
            snapshot["model_resolution"] = {"mode": "fixed", "snapshot": certification["model_snapshot"]}
    if not hidden and body.execution_mode == "local":
        snapshot["tasks"] = selected
    elif not hidden and body.execution_mode == "external" and not body.dry_run:
        snapshot["tasks"] = [{key: value for key, value in task.items() if key in QUERY_FIELDS} for task in selected]
    if body.dry_run:
        return _plan_view(snapshot)
    _insert(db, RegisteredAgentConfig, RegisteredAgentConfig(id=config_id, content=public_config(config)))
    row = _insert(db, EvaluationPlan, EvaluationPlan(
        id=plan_id, request_digest=fingerprint, snapshot={**snapshot, "plan_id": plan_id},
    ))
    if row.request_digest != fingerprint:
        _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定不同计划")
    response.status_code = 201
    return _plan_view(row.snapshot)


def _require_runner_config(config):
    harness, model = config["harness"], config["model"]
    if harness["adapter"] == "subprocess":
        try:
            _, binding = binding_for(config)
        except BenchmarkError as error:
            _fail(422, error.code, str(error))
        return binding
    if harness["adapter"] != "pi-local" or harness["name"].casefold() != "pi":
        _fail(422, "UNKNOWN_RUNNER", "该运行器未在当前评测服务注册")
    if set(public_config(harness)) - {"name", "adapter", "revision"} or set(public_config(model)) - {
        "name", "provider", "snapshot",
    }:
        _fail(422, "UNSUPPORTED_RUNNER_CONFIG", "本机 Pi 配置超出了已注册适配器支持范围")


@router.post("/submission-uploads", status_code=201)
def allocate(body: UploadRequest, request: Request, db=Depends(get_db), principal=Depends(authenticate),
             idempotency_key: str | None = Header(None)):
    require(principal, "submission:write")
    snapshot = _owned_plan(db, body.plan_id, principal, active=True, write=True)
    if snapshot.get("execution_mode") == "managed":
        _fail(409, "INVALID_SUBMISSION_SOURCE", "受控执行只接受 Worker 产物")
    key = f"{principal.identity}:{idempotency_key}" if idempotency_key else None
    upload_id = _identifier("upload", key)
    request_data = {**body.model_dump(), "tenant": principal.tenant, "actor": principal.actor}
    row = _insert(db, EvidenceUpload, EvidenceUpload(
        id=upload_id, capability=secrets.token_urlsafe(24),
        request_data={**request_data, "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
    ))
    if any(row.request_data.get(name) != value for name, value in request_data.items()):
        _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定不同证据束")
    url = request.url_for("receive_evidence", upload_id=upload_id)
    return {"upload_id": upload_id, "upload_url": str(url), "headers": {"X-KB-Upload-Key": row.capability}}


@router.put("/submission-uploads/{upload_id}/content", status_code=204)
async def receive_evidence(upload_id: str, request: Request, x_kb_upload_key: str = Header(default=""),
                           db=Depends(get_db)):
    row = db.get(EvidenceUpload, upload_id)
    capability = x_kb_upload_key or request.query_params.get("key", "")
    if row is None or not secrets.compare_digest(capability.encode(), row.capability.encode()):
        _fail(404, "UPLOAD_NOT_FOUND", "未找到上传槽")
    expiry = row.request_data.get("expires_at")
    if expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
        _fail(409, "UPLOAD_EXPIRED", "上传槽已过期")
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > row.request_data["size"]:
            _fail(413, "BUNDLE_TOO_LARGE", "证据束超过已声明的文件大小")
    if len(payload) != row.request_data["size"] or _digest(payload) != row.request_data["sha256"]:
        _fail(409, "UPLOAD_DIGEST_MISMATCH", "上传证据束的大小或摘要不符")
    row = db.get(EvidenceUpload, upload_id, with_for_update=True, populate_existing=True)
    if row is None or expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
        _fail(409, "UPLOAD_EXPIRED", "上传槽已过期")
    if row.archive is None and not row.assessment:
        row.archive = bytes(payload)
        db.commit()
    return Response(status_code=204)


def _load_bundle(db, reference, principal, *, lock=False):
    snapshot = _owned_plan(db, reference.plan_id, principal, write=True)
    upload = db.get(EvidenceUpload, reference.upload_id, with_for_update=lock)
    if (upload is None or (upload.archive is None and not upload.assessment) or not owns(principal, upload.request_data)
            or upload.request_data.get("actor", "local") != principal.actor):
        _fail(404, "BUNDLE_NOT_FOUND", "评测计划或上传证据束不存在")
    if (reference.plan_id != upload.request_data["plan_id"]
            or reference.manifest_digest != upload.request_data["manifest_digest"]):
        _fail(409, "BUNDLE_REFERENCE_MISMATCH", "上传槽与评测计划或摘要不匹配")
    if not upload.assessment:
        expiry = upload.request_data.get("expires_at")
        if expiry and datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):
            _fail(409, "UPLOAD_EXPIRED", "上传槽已过期")
        _owned_plan(db, reference.plan_id, principal, active=True, write=True)
    return upload, snapshot


@router.post("/submissions/validate")
def validate(reference: BundleReference, db=Depends(get_db), principal=Depends(authenticate)):
    require(principal, "submission:write")
    upload, snapshot = _load_bundle(db, reference, principal)
    _, trials = _bundle_rows(_uploaded_archive(db, upload), reference, snapshot)
    return {"valid": True, "total": len(trials), "expected": snapshot["expected_trials"]}


@router.post("/submissions", status_code=202, responses={
    **QUEUE_LIMIT_RESPONSE, 403: {"description": "Submission permission denied or token quota exhausted"},
})
def submit(reference: BundleReference, request: Request, response: Response, db=Depends(get_db),
           principal=Depends(authenticate), idempotency_key: str | None = Header(None)):
    require(principal, "submission:write")
    inline = os.environ.get("KB_EVAL_INLINE_SCORING") == "1"
    limits = lock_admission(db, principal.tenant)
    upload, snapshot = _load_bundle(db, reference, principal, lock=True)
    submission_id = _identifier("sub", upload.id)
    request_key = None
    if idempotency_key:
        key_id = _identifier("req", f"{principal.identity}:submission:{idempotency_key}")
        request_key = EvaluationRequestKey(id=key_id, payload_digest=digest(reference.model_dump()),
                                           resource_id=submission_id)
        if _matches_existing_request(db, request_key):
            request_key = None
    response.headers["Location"] = str(request.base_url).rstrip("/") + f"/api/v2/submissions/{submission_id}"
    if upload.assessment:
        if request_key:
            _insert(db, EvaluationRequestKey, request_key)
            _matches_existing_request(db, request_key)
        return upload.assessment
    archive = _uploaded_archive(db, upload)
    manifest, _ = _bundle_rows(archive, reference, snapshot)
    require_queue_capacity(db, principal.tenant, limits)
    submission = EvaluationSubmission(id=submission_id, plan_id=reference.plan_id, upload_id=upload.id,
                                      tenant=principal.tenant, actor=principal.actor, source="artifact",
                                      trust_level="server_verified")
    db.add(submission)
    if request_key:
        db.add(request_key)
    try:
        db.flush()
        consume_submission_slot(db, principal.token_digest)
        archive_submission(db, submission, archive, manifest)
        db.flush()
        upload.archive = None
        if inline and "judge" not in snapshot:
            assessment = score_submission(db, submission)
        else:
            enqueue(db, SCORING_JOBS[0], submission.id)
            assessment = {"submission_id": submission_id, "plan_id": reference.plan_id, "status": "pending",
                          "review_status": "pending"}
        upload.assessment = assessment
        db.commit()
    except IntegrityError:
        db.rollback()
        if request_key:
            _matches_existing_request(db, request_key)
        previous = db.get(EvidenceUpload, reference.upload_id)
        if previous and previous.assessment:
            return previous.assessment
        raise
    return assessment


def _matches_existing_request(db, proposed):
    row = db.get(EvaluationRequestKey, proposed.id)
    if row and row.payload_digest != proposed.payload_digest:
        _fail(409, "IDEMPOTENCY_CONFLICT", "该幂等键已绑定其他提交")
    return row is not None
